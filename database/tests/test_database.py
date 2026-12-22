"""SQLite repository regression. Production PostgreSQL concurrency is not verified here."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3, tempfile, unittest
from database.store import Store, DeskError, actor
from database.local.transactions import LocalStore

UTC=timezone.utc
FIXED=datetime(2026,12,22,7,tzinfo=UTC)
def tzstr(dt): return dt.strftime('%Y-%m-%dT%H:%M:%S.000000Z')

class DatabaseCases(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='desk-db-'); self.clock_value=FIXED
        self.path=Path(self.tmp.name)/'test.db'
        self.s=LocalStore(self.path,clock=lambda:self.clock_value).migrate(); self.clock_value+=timedelta(seconds=1)
        self.alice=actor('alice','tenant_yc')
        self.agent=actor('li','tenant_yc',role='agent',data_scope=('*',))
        self.sup=actor('reviewerA','tenant_yc',role='supervisor',data_scope=('*',)); self.sup['max_approval_minor']=100000
        with self.s.tx() as db:
            db.execute("INSERT INTO tenants VALUES('tenant_yc','测试')")
            db.execute("INSERT INTO local_orders VALUES('O-1','tenant_yc','alice','delivered','899','CNY','*',1)")
            db.execute("INSERT INTO policy_documents VALUES('tenant_yc','D','v1','演示政策','published',?,NULL)",(tzstr(FIXED),))
            db.execute("INSERT INTO knowledge_chunks VALUES('tenant_yc','D','v1','c','来源','正文')")
        created=self.s.create_task(self.alice,{'message':'查询'},'new-1')
        self.created=created; self.cid=created['conversation_id']; self.tid=created['task_id']
        with self.s.tx() as db: db.execute("UPDATE outbox SET status='done' WHERE kind='START'")
        with self.s.tx() as db: db.execute("UPDATE checkpoint_threads SET checkpoint_ref='cp',interrupt_id='int' WHERE task_id=?",(self.tid,))
        self.action={'order_id':'O-1','action_type':'refund_application','amount_minor':89900,'currency':'CNY','impact':'测试退款','policy_version':'v1'}
        self.ap=self.s.open_approval(self.agent,self.tid,'s1',self.action,reason='退款需审核',expires_at='2026-12-23T07:00:00.000000Z',interrupt_id='int')

    def tearDown(self):
        self.s.close()
        for obj in __import__('gc').get_objects():
            if type(obj) is LocalStore and str(getattr(obj,'path',''))==str(self.path): obj.close()
        self.tmp.cleanup()
    def claim(self,worker,kind):
        return next(c for c in self.s.lease_commands(worker,now_value=tzstr(self.clock_value),limit=30) if c['kind']==kind)

    def test_migration_backup_and_fk(self):
        self.s.migrate()
        with self.s.tx() as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(len(db.execute('PRAGMA foreign_key_check').fetchall()),0)
        backup=Path(self.tmp.name)/'backup.db'
        self.s.backup(backup)
        copy=Store(backup); self.assertEqual(copy.approval_view(self.sup,self.ap['approval_id'])['task_id'],self.tid); copy.close_all()

    def test_idempotent_create_and_scope(self):
        with self.assertRaisesRegex(DeskError,'父任务|无权'): self.s.create_task(actor('intruder','tenant_yc'),{'message':'越权','parent_task_id':self.tid},'intruder')
        self.assertEqual(self.s.create_task(self.alice,{'message':'查询'},'new-1'),self.created)
        with self.assertRaisesRegex(DeskError,'已有未结束'): self.s.create_task(self.alice,{'message':'重复','conversation_id':self.cid},'new-key')
        with self.s.tx() as db: db.execute("UPDATE tasks SET status='completed',resolution='needs_info' WHERE task_id=?",(self.tid,)); db.execute("UPDATE conversations SET mode='closed' WHERE conversation_id=?",(self.cid,))
        with self.assertRaisesRegex(DeskError,'此会话'): self.s.create_task(self.alice,{'message':'重复','conversation_id':self.cid},'new-key')
        second=self.s.create_task(self.alice,{'message':'新会话'},'new-2'); self.assertEqual(self.s.create_task(self.alice,{'message':'新会话'},'new-2'),second)
        with self.assertRaises(DeskError) as ctx: self.s.create_task(self.alice,{'message':'变更'},'new-2')
        self.assertEqual(ctx.exception.code,'IDEMPOTENCY_CONFLICT')
        with self.assertRaisesRegex(DeskError,'不可见'): self.s.events(actor('intruder','tenant_yc'),second['task_id'])

    def test_approval_role_version_quota_and_expiry(self):
        aid=self.ap['approval_id']; ok={'decision':'approved','version':1,'comment':'核对'}
        def deny(user,body,key,msg,cli=None):
            with self.assertRaisesRegex(DeskError,msg): (cli or self.s).decide(user,aid,body,key)
        deny(self.alice,ok,'d0','缺少审批角色'); deny(self.sup,{'decision':'rejected','version':1,'comment':''},'d0','理由')
        deny(self.sup,dict(ok,version=0),'d0','版本无效'); deny(self.sup,dict(ok,version=99),'d0','版本已变化')
        with self.s.tx() as db: db.execute("UPDATE approvals SET applicant_id='reviewerA' WHERE approval_id=?",(aid,))
        deny(self.sup,ok,'d0','自审'); self.assertEqual(self.s.approval_view(self.sup,aid)['status'],'pending')
        with self.s.tx() as db: db.execute("UPDATE approvals SET applicant_id='li' WHERE approval_id=?",(aid,))
        with self.assertRaisesRegex(DeskError,'额度'):
            low=actor('logic_low','tenant_yc',role='supervisor')
            low['user_id']='real_low'; low['max_approval_minor']=1; self.s.decide(low,aid,ok,'d0')
        self.clock_value+=timedelta(days=2)
        deny(self.sup,ok,'d0','过期'); self.assertEqual(self.s.expire_approvals(),[aid]); self.assertEqual(self.s.expire_approvals(),[])
        self.assertEqual(self.s.approval_view(self.sup,aid)['status'],'expired'); self.assertIsNone(self.s.first('SELECT * FROM action_requests'))
        self.assertEqual(self.s.first('SELECT status FROM tasks WHERE task_id=?',(self.tid,))['status'],'completed')
        self.assertEqual(self.s.first("SELECT count(*) n FROM outbox WHERE kind='RESUME'")['n'],1)

    def test_decision_replay_and_lease_fencing(self):
        aid=self.ap['approval_id']; body={'decision':'approved','version':1,'comment':'核对'}; first=self.s.decide(self.sup,aid,body,'dec-1')
        self.assertEqual(first['version'],2); self.assertEqual(self.s.decide(self.sup,aid,body,'dec-1'),first)
        with self.assertRaisesRegex(DeskError,'同键异体'): self.s.decide(self.sup,aid,dict(body,version=9),'dec-1')
        self.assertEqual(self.s.first('SELECT status FROM tasks WHERE task_id=?',(self.tid,))['status'],'awaiting_approval')
        self.assertEqual(self.s.first('SELECT count(*) n FROM action_requests')['n'],1)
        with self.assertRaises(DeskError) as ctx: self.s.decide(self.sup,aid,dict(body,version=2,decision='rejected'),'dec-2')
        self.assertEqual(ctx.exception.code,'STATE_CONFLICT')
        self.clock_value+=timedelta(seconds=1)
        old=self.claim('w-old','RESUME')
        self.assertTrue(old['command_id'])
        self.assertTrue(self.s.lease_commands('w-new',now_value=tzstr(self.clock_value),limit=30) == [])
        self.clock_value+=timedelta(seconds=32)
        newer=self.claim('w-new','RESUME')
        self.assertEqual(newer['command_id'], old['command_id'])
        with self.assertRaises(DeskError): self.s.complete_command(old['command_id'],'w-old',old['fence'])
        self.s.complete_command(newer['command_id'],'w-new',newer['fence'])

    def test_timeout_same_key_and_receipt_once(self):
        aid=self.ap['approval_id']; self.s.decide(self.sup,aid,{'decision':'approved','version':1},'dec')
        act=self.s.first('SELECT * FROM action_requests')
        with self.assertRaisesRegex(DeskError,'租约无效'): self.s.begin_action(act['action_id'],'wrong',0)
        with self.assertRaisesRegex(DeskError,'租约无效'): self.s.begin_action(act['action_id'],'w',0)
        cmd=self.claim('w','RESUME'); self.assertEqual(cmd['kind'],'RESUME')
        # No direct port call from this worker; an approved action stays prepared until contracted sender is wired.
        self.assertIsNone(self.s.actions)
        cid=self.s.enqueue_action_send(aid); self.assertEqual(cid,self.s.enqueue_action_send(aid))
        sender=self.claim('w-send','ACTION_SEND')
        with self.assertRaisesRegex(DeskError,'未配置'):
            self.s.begin_action(sender['command_id'],'w-send',sender['fence'])
        self.assertEqual(self.s.first('SELECT status FROM action_requests')['status'],'prepared')
        with self.assertRaisesRegex(DeskError, '未配置'):
            self.s.begin_action(sender['command_id'],'w-send',sender['fence'])
        db=self.s.connect()
        try: self.assertEqual(db.execute("SELECT count(*) FROM action_requests WHERE tenant_id='tenant_yc' AND action_id=? AND status='prepared'",(act['action_id'],)).fetchone()[0],1)
        finally: db.close()
        send=None
        key='approval:'+aid
        with self.s.tx() as db: db.execute("UPDATE action_requests SET status='sending' WHERE action_id=?",(act['action_id'],))
        self.s.record_action_result(act['action_id'],{'status':'unknown','business_key':key,'snapshot_hash':act['snapshot_hash'],'next_check_at':'2026-12-22T08:00:00.000000Z'})
        self.assertEqual(self.s.first('SELECT status FROM tasks WHERE task_id=?',(self.tid,))['status'],'reconciling')
        self.s.complete_command(cmd['command_id'],'w',cmd['fence'])
        with self.assertRaisesRegex(DeskError,'未决'): self.s.handoff(self.agent,self.cid,{'task_id':self.tid,'version':1,'reason':'operator_requested'},'hold-move')
        receipt={'status':'accepted','business_key':key,'snapshot_hash':act['snapshot_hash'],'external_request_id':'FIXTURE_1'}
        self.s.record_action_result(act['action_id'],receipt)
        self.assertEqual(self.s.first('SELECT status FROM tasks WHERE task_id=?',(self.tid,))['status'],'completed')
        with self.assertRaisesRegex(DeskError,'仅可确认'): self.s.record_action_result(act['action_id'],receipt)
        self.assertEqual(self.s.first('SELECT count(*) n FROM provider_receipts')['n'],1)
        db=self.s.connect()
        try:
            db.execute('BEGIN')
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('INSERT INTO provider_receipts VALUES(?,?,?,?)',('tenant_yc',key,act['snapshot_hash'],'OTHER'))
        finally:
            if db.in_transaction: db.rollback()
            db.close()

    def test_handoff_claim_hidden_scope_and_events(self):
        with self.s.tx() as db: db.execute('DELETE FROM approvals WHERE approval_id=?',(self.ap['approval_id'],))
        x=self.s.handoff(self.agent,self.cid,{'task_id':self.tid,'version':1,'reason':'operator_requested'},'ho')
        self.assertEqual(self.s.handoff(self.agent,self.cid,{'task_id':self.tid,'version':1,'reason':'operator_requested'},'ho'),x)
        self.assertEqual(x['mode'],'wait'); self.assertEqual(self.s.routing(self.alice,self.cid)['mode'],'wait')
        with self.assertRaises(DeskError) as ctx: self.s.claim_ticket(actor('other','tenant_yc',role='agent',data_scope=()),x['ticket_id'],{'version':2},'c1')
        self.assertEqual(ctx.exception.status,404)
        with self.assertRaises(DeskError): self.s.claim_ticket(self.agent,x['ticket_id'],{'version':1},'c1')
        self.assertEqual(self.s.claim_ticket(self.agent,x['ticket_id'],{'version':2},'claim')['mode'],'human')
        self.assertEqual(self.s.claim_ticket(self.agent,x['ticket_id'],{'version':2},'claim')['mode'],'human')
        with self.assertRaises(DeskError): self.s.claim_ticket(self.agent,x['ticket_id'],{'version':3},'claim2')
        self.assertTrue(self.s.append_message(self.agent,self.cid,'已接管')['message_id'])
        with self.assertRaises(DeskError): self.s.routing(actor('other','tenant_yc',role='agent',data_scope=('*',)),self.cid)
        self.assertTrue(any(e['event']=='done' for e in self.s.events(self.alice,self.tid)))

    def test_audit_append_only(self):
        with self.s.tx() as db:
            with self.assertRaises(sqlite3.IntegrityError): db.execute('DELETE FROM audit_logs')
            with self.assertRaises(sqlite3.IntegrityError): db.execute("UPDATE audit_logs SET result='false'")
            with self.assertRaises(sqlite3.IntegrityError): db.execute("UPDATE tasks SET evidence_json='bad'")

if __name__=='__main__': unittest.main()
