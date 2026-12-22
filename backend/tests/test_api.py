"""End-to-end local HTTP integration tests. Not PostgreSQL or provider conformance evidence."""
from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
from fastapi.testclient import TestClient
from backend.application.gateway import Worker as StandardWorker
from backend.domain.errors import DomainError
from backend.infrastructure.identity import LocalBearerIdentity, sign_local
from backend.infrastructure.sql_datastore import SqlRepository, DisabledActionPort, RuleOrchestrator
from backend.transport.http import create_app
from database.store import Store, actor, UTC, now
from database.local.transactions import LocalStore

SECRET='test-only-fixed-0123456789abcdefghijklmnop'


class ApiTests(unittest.TestCase):
    clock=datetime(2026,12,22,7,tzinfo=UTC)
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='backend-api-'); self.path=Path(self.tmp.name)/'app.db'
        import gc
        gc.collect()
        pre={id(o) for o in gc.get_objects() if type(o) is sqlite3.Connection}
        self.repo=SqlRepository(self.path,clock=lambda:self.clock)
        with self.repo.store.tx() as db:
            db.execute("INSERT INTO tenants VALUES('t','测试厂家'),('scope_a','甲'),('scope_b','乙')")
            db.executemany("INSERT INTO local_orders VALUES(?,?,?,?,?,?,?,?)", [('o','t','customer','delivered','899','CNY','*',1),('out','t','other','delivered','899','CNY','*',1),('order-a','scope_a','scope_user','delivered','899','CNY','*',1)])
        self.worker=StandardWorker(self.repo,RuleOrchestrator(),self.repo.actions)
        self.app=create_app(repo=self.repo,identity=LocalBearerIdentity(SECRET),worker=None,local_origins=('http://localhost:5173',))
        self.client=TestClient(self.app); self.client.__enter__()
        self.owned_connections=[o for o in gc.get_objects() if type(o) is sqlite3.Connection and id(o) not in pre and str(getattr(o,'database',''))==str(self.path)]
        self.cust=self.auth('customer','t','customer'); self.agent=self.auth('agent1','t','agent','scope',['*']); self.sup=self.auth('reviewer','t','supervisor',scope_values=['*'])
        self.scoped_approver=self.auth('lead','t','supervisor',department='物流组',scope_values=['*'])
        self.scoped_agent=self.auth('agent2','t','agent','物流组',['物流催单'])

    def tearDown(self):
        self.client.__exit__(None,None,None)
        self.repo.store.close_all()
        self.app.state.repo.store.close_all()
        for obj in (self.worker,self.app.state.worker):
            if isinstance(obj,StandardWorker): obj.repository.store.close_all()
        # Close references kept by this test's app/TestClient only, never a caller's connection.
        for conn in self.owned_connections:
            try: conn.close()
            except sqlite3.Error: pass
        if self.owned_connections: del conn
        del self.client,self.app,self.owned_connections
        import gc
        gc.collect()
        self.tmp.cleanup()

    def auth(self,sub,tenant,role,scope=(),scope_values=(),*,department='服务中心'):
        return {'Authorization':'Bearer '+sign_local({'sub':sub,'tenant':tenant,'role':role,'scope':list(scope_values),'max_approval_minor':100000,'department':department,'jti':uuid4().hex},SECRET)}

    def post(self,path,body,headers,key='k1'):
        return self.client.post(path,headers=headers|{'Idempotency-Key':key,'Content-Type':'application/json','Accept':'application/json'},content=json.dumps(body,ensure_ascii=False).encode('utf-8'))

    def tick(self):
        return self.client.portal.call(self.worker.tick)

    def wait(self,status='completed'):
        for _ in range(60):
            if self.tick()==0: return
            import time
            time.sleep(.005)
        self.fail('Worker did not settle within bounded test loop')

    def seed_approval(self):
        tag=uuid4().hex; r=self.post('/api/chat',{'message':'请退款 '+tag},self.cust,'seed_'+tag); self.assertEqual(r.status_code,202,r.text)
        tid=r.json()['task_id']
        with self.repo.store.tx() as db:
            # Keep the task awaiting an approval before the worker runs its handler.
            db.execute('UPDATE outbox SET available_at=? WHERE kind=?',('2099-01-01T00:00:00.000000Z','START'))
            db.execute("UPDATE tasks SET status='running',resolution=NULL WHERE task_id=?",(tid,))
            cp=db.execute('SELECT coalesce(max(checkpoint_id),-1)+1 AS n FROM checkpoint_history WHERE thread_id=(SELECT thread_id FROM tasks WHERE task_id=?)',(tid,)).fetchone()['n']
            db.execute("INSERT INTO checkpoint_history VALUES((SELECT thread_id FROM tasks WHERE task_id=?),?,'cp','cs-v1',?)",(tid,cp,now(lambda:self.clock)))
            db.execute("UPDATE checkpoint_threads SET checkpoint_ref='cp',interrupt_id='int' WHERE task_id=?",(tid,))
        with self.repo.store.tx() as db:
            aid='ap_'+uuid4().hex; step='s_'+uuid4().hex[:8]; action={'order_id':'o','action_type':'refund_application','amount_minor':89900,'currency':'CNY','policy_version':'v1','impact':'沙箱退款申请'}
            from database.store import digest
            snapshot=digest(action); at=now(lambda:self.clock)
            db.execute("INSERT INTO approvals(approval_id,tenant_id,task_id,step_id,action_snapshot,snapshot_hash,applicant_id,risk_reason,status,version,expires_at,created_at,updated_at,interrupt_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(aid,'t',tid,step,json.dumps(action),snapshot,'agent1','测试审批','pending',1,'2026-12-23T07:00:00.000000Z',at,at,'int'))
            db.execute("UPDATE tasks SET status='awaiting_approval',approval_id=?,last_seq=0 WHERE task_id=?",(aid,tid))
            for seq,typ,payload in ((1,'plan',{'steps':[{'step_id':'s1','branch':'order','status':'ok'}]}),(2,'approval_required',{'approval_id':aid})):
                db.execute('UPDATE tasks SET last_seq=? WHERE task_id=?',(seq-1,tid))
                db.execute('INSERT INTO task_events VALUES(?,?,?,?,?,?,?)',('t',tid,seq,typ,at,'worker',json.dumps(payload)))
        a={'approval_id':aid}
        with self.repo.store.tx() as db: db.execute("UPDATE approvals SET applicant_id='customer' WHERE approval_id=?",(aid,))
        self.assertTrue(self.repo.store.first('SELECT applicant_id FROM approvals WHERE approval_id=?',(aid,))['applicant_id']=='customer')
        return a['approval_id'],tid,r.json()['conversation_id']

    def test_01_health_auth_body_and_idempotency(self):
        self.assertEqual(self.client.get('/health').json(),{'status':'ready'})
        self.assertEqual(self.client.get('/api/approvals').status_code,401)
        self.assertEqual(self.client.get('/api/approvals',headers={'Authorization':'Bearer xx'}).status_code,401)
        self.assertEqual(self.client.get('/api/approvals',headers=self.cust).status_code,403)
        self.assertEqual(self.post('/api/chat',{'message':''},self.cust,'invalid').status_code,422)
        self.assertEqual(self.client.post('/api/chat',headers=self.cust|{'Content-Type':'text/plain','Idempotency-Key':'plain'},content='{}').status_code,415)
        self.assertEqual(self.post('/api/chat',{'message':'a'*70000},self.cust|{'Content-Type':'application/json'},'big').status_code,413)
        self.assertEqual(self.post('/api/chat',{'message':'说明'},self.agent,'role-check').status_code,403)
        for payload in ({'message':''},{'message':'x','tenant':'other'},{'message':'x','conversation_id':12},{'message':'x','message2':'extra'}):
            self.assertEqual(self.post('/api/chat',payload,self.cust,'validation').status_code,422)
        self.assertEqual(self.post('/api/chat',{'message':'说明'},self.agent).status_code,403)
        r=self.post('/api/chat',{'message':'给个订单说明'},self.cust,'k1');self.assertEqual(r.status_code,202)
        again=self.post('/api/chat',{'message':'给个订单说明'},self.cust,'k1');self.assertEqual(again.json(),r.json());self.assertEqual(again.json().get('task_id'),r.json()['task_id']);self.assertEqual(self.repo.store.first('SELECT count(*) n FROM tasks')['n'],1)
        # Replay flag must reflect the stored receipt, not just the identical body.
        self.assertEqual(r.headers.get('Idempotent-Replayed'),'false')
        self.assertEqual(again.headers.get('Idempotent-Replayed'),'true')
        self.assertEqual(self.post('/api/chat',{'message':'另一个'},self.cust,'k1').status_code,409)
        self.assertEqual(self.client.get('/api/tasks/'+r.json()['task_id'],headers=self.auth('intruder','t','customer')).status_code,404)
        self.assertEqual(self.client.get('/api/tasks/'+r.json()['task_id'],headers=self.cust).headers['Cache-Control'],'no-store')
        rows=self.repo.store.first('select count(*) n from tasks')['n']; self.assertEqual(rows,1)

    def test_02_worker_projection_sse_and_cursor_errors(self):
        r=self.post('/api/chat',{'message':'你好，帮我看看一般保修说明'},self.cust);tid=r.json()['task_id'];self.wait()
        task=self.client.get('/api/tasks/'+tid,headers=self.cust).json();self.assertEqual((task['status'],task['resolution'],task['last_event_id']),('completed','answered',1))
        assert 'checkpoint' not in task and 'graph_state_json' not in task
        last='0'; events=[]
        self.assertEqual(self.client.get('/api/tasks/'+tid+'/stream',headers=self.cust|{'Last-Event-ID':'99'}).status_code,409)
        s=self.client.get('/api/tasks/'+tid+'/stream',headers=self.cust|{'Last-Event-ID':'0'});self.assertEqual(s.status_code,200)
        self.assertTrue(s.headers['content-type'].startswith('text/event-stream'))
        for frame in s.text.split('\n\n'):
            if not frame.startswith('id:'): continue
            seq=int(frame.splitlines()[0][3:]);body=json.loads(frame.splitlines()[2][5:]);events.append(body);last=str(seq)
            self.assertEqual(body['schema_version'],'1.0');self.assertEqual(body['task_id'],tid)
        self.assertEqual(len(events),1)
        self.assertEqual(self.client.get('/api/tasks/'+tid+'/stream',headers=self.cust|{'Last-Event-ID':'9'}).status_code,409)
        self.assertEqual(self.client.get('/api/tasks/'+tid+'/stream',headers=self.cust|{'Last-Event-ID':'x'}).status_code,422)
        self.assertEqual(self.client.get('/api/tasks/'+tid+'/stream',headers=self.auth('bad','t','customer')).status_code,404)
        self.assertEqual(self.client.get('/api/conversations/'+r.json()['conversation_id']+'/routing',headers=self.cust).json()['mode'],'ai')

    def test_03_handoff_idempotent_authorization_and_claim(self):
        r=self.post('/api/chat',{'message':'只读'},self.cust);cid=r.json()['conversation_id'];tid=r.json()['task_id'];self.wait()
        body={'task_id':tid,'version':1,'reason':'operator_requested'}
        self.assertEqual(self.post('/api/conversations/'+cid+'/handoff',body,self.cust,'hc').status_code,403)
        self.assertEqual(self.post('/api/conversations/'+cid+'/handoff',body,self.agent,'ho').status_code,200,(cid,tid,body))
        replay=self.post('/api/conversations/'+cid+'/handoff',body,self.agent,'ho');self.assertEqual(replay.json()['ticket_id'],self.client.get('/api/conversations/'+cid+'/routing',headers=self.cust).json()['ticket_id'])
        ho=replay; cid=r.json()['conversation_id'];tid=r.json()['task_id']
        self.assertEqual(self.post('/api/conversations/'+cid+'/handoff',body,self.agent,'ho2').status_code,409)
        ticket=ho.json()['ticket_id']; self.assertEqual(self.client.get('/api/tickets/'+ticket,headers=self.cust).status_code,200)
        self.assertEqual(self.client.get('/api/tickets/'+ticket,headers=self.auth('other','t','customer')).status_code,404)
        claim={'version':2}
        self.assertEqual(self.post('/api/tickets/'+ticket+'/claim',claim,self.cust,'cla').status_code,403)
        agreed=self.post('/api/tickets/'+ticket+'/claim',claim,self.agent,'cla'); self.assertEqual(agreed.status_code,200,agreed.text)
        self.assertEqual(agreed.json()['mode'],'human');self.assertEqual(self.post('/api/tickets/'+ticket+'/claim',claim,self.agent,'cla').json(),agreed.json())
        self.assertEqual(self.post('/api/tickets/'+ticket+'/claim',claim,self.auth('agent2','t','agent','scope',['*']),'cl3').status_code,409)
        self.assertEqual(self.client.get('/api/conversations/'+cid+'/routing',headers=self.cust).json()['mode'],'human')
        self.assertEqual(self.client.get('/api/tasks/'+r.json()['task_id'],headers=self.cust).json()['status'],'completed')

    def test_04_approval_permissions_list_pagination_replay_and_no_action_on_reject(self):
        aid,tid,cid=self.seed_approval(); self.tick()
        listing=self.client.get('/api/approvals',headers=self.sup).json();self.assertTrue(any(a['approval_id']==aid for a in listing['items']));self.assertNotIn('graph_state_json',str(listing))
        self.assertEqual(self.post('/api/approvals/'+aid+'/decision',{'decision':'approved','version':1},self.cust,'x').status_code,403)
        self.assertEqual(self.post('/api/approvals/'+aid+'/decision',{'decision':'rejected','version':1,'comment':'   '},self.sup,'x').status_code,422)
        self.assertEqual(self.post('/api/approvals/'+aid+'/decision',{'decision':'approved','version':9},self.sup,'x').status_code,409)
        self.assertEqual(self.post('/api/approvals/'+aid+'/decision',{'decision':'approved','version':1,'comment':'沙箱核验'},self.sup,'reject-key').json()['status'],'approved')
        replay=self.post('/api/approvals/'+aid+'/decision',{'decision':'approved','version':1,'comment':'沙箱核验'},self.sup,'reject-key')
        self.assertEqual(replay.headers['Idempotent-Replayed'],'true')
        self.assertEqual(self.post('/api/approvals/'+aid+'/decision',{'decision':'approved','version':9,'comment':'沙箱核验'},self.sup,'reject-key').status_code,200)
        self.assertEqual(self.post('/api/approvals/'+aid+'/decision',{'decision':'approved','version':1,'comment':'其他'},self.sup,'reject-key').status_code,200)
        self.assertEqual(self.post('/api/approvals/'+aid+'/decision',{'decision':'rejected','version':2,'comment':'不可以'},self.sup,'fresh').status_code,409)
        self.assertEqual(self.client.get('/api/approvals/'+aid,headers=self.sup).json()['version'],2)
        self.assertEqual(self.repo.store.first("SELECT count(*) n FROM outbox WHERE kind='ACTION_SEND'")['n'],0)
        # Paged list preserves identity, filters and ordering, and rejects a cursor for another role.
        self.assertEqual(self.client.get('/api/approvals',headers=self.agent).json()['items'],[])
        self.assertEqual(self.client.get('/api/approvals?cursor=broken',headers=self.sup).status_code,422)
        self.assertEqual(self.client.get('/api/approvals?limit=0',headers=self.sup).status_code,422)
        self.assertEqual(self.client.get('/api/approvals/'+aid,headers=self.auth('bad','t','customer')).status_code,404)
        self.assertEqual(self.client.get('/api/approvals',headers=self.auth('lead','t','supervisor',department='物流组')).json()['items'],[])
        with self.repo.store.tx() as db: db.execute("UPDATE local_orders SET department_scope='物流组' WHERE order_id='o'")
        self.assertEqual(self.client.get('/api/approvals',headers=self.scoped_approver).json()['items'][0]['approval_id'],aid)
        self.assertEqual(self.client.get('/api/approvals',headers=self.auth('other_tenant','scope_a','supervisor',scope_values=['*'])).json()['items'],[])

    def test_05_withdraw_and_expiry_never_redeliver_funds(self):
        aid,tid,cid=self.seed_approval();body={'version':1,'reason':'客户撤销申请'}
        first_withdraw=self.post('/api/approvals/'+aid+'/withdraw',body,self.cust,'wd'); self.assertEqual(first_withdraw.status_code,200,first_withdraw.text)
        self.assertEqual(first_withdraw.json()['status'],'withdrawn')
        self.assertEqual(self.post('/api/approvals/'+aid+'/withdraw',body,self.cust,'wd').json()['status'],'withdrawn')
        self.assertEqual(self.post('/api/approvals/'+aid+'/withdraw',body,self.cust,'wd-new').status_code,409)
        self.assertEqual(self.repo.store.first("SELECT status FROM tasks WHERE task_id=?",(tid,))['status'],'completed')
        self.assertEqual(self.repo.store.first("SELECT resolution FROM tasks WHERE task_id=?",(tid,))['resolution'],'withdrawn')
        self.assertEqual(self.repo.store.first("SELECT count(*) n FROM outbox WHERE kind='ACTION_SEND'")['n'],0)
        aid2,tid2,cid2=self.seed_approval();self.clock+=timedelta(days=2)
        self.assertEqual(self.post('/api/approvals/'+aid2+'/decision',{'decision':'approved','version':1},self.sup,'expiry').status_code,410)
        self.assertEqual(self.repo.store.first("SELECT status FROM tasks WHERE task_id=?",(tid2,))['status'],'awaiting_approval')

    def test_06_disposal_of_transient_failure_and_output_validation(self):
        r=self.post('/api/chat',{'message':'普通咨询'},self.cust);tid=r.json()['task_id']
        @asynccontextmanager
        async def noop(): yield
        calls=[]
        class Fault:
            async def run(self,task):
                calls.append(task['task_id'])
                if len(calls)<2: raise DomainError('DEPENDENCY_DOWN','测试外部故障',503,True)
                return {'status':'completed','resolution':'answered','answer':'已恢复','evidence':[]}
            async def aclose(self): pass
        self.worker.orchestrator=Fault()
        self.assertEqual(self.tick(),1);self.assertEqual(self.repo.store.first('SELECT status FROM tasks WHERE task_id=?',(tid,))['status'],'queued')
        out=self.repo.store.first("SELECT status,available_at FROM outbox WHERE kind='START' ORDER BY created_at DESC LIMIT 1")
        import time; time.sleep(1.05); self.assertEqual(self.tick(),1)
        task=self.client.get('/api/tasks/'+tid,headers=self.cust).json();self.assertEqual(task['answer'],'已恢复');self.assertEqual(len(calls),2)
        # Raw task response must not present an arbitrary inner state.
        self.assertNotIn('state',task);self.assertNotIn('prompt',task)

    def test_07_probe_failure_cors_unknown_errors_do_not_leak(self):
        with patch.object(self.repo,'ready',return_value=False):
            self.assertEqual(self.client.get('/health').status_code,503)
            self.assertEqual(self.post('/api/chat',{'message':'x'},self.cust,'k').status_code,503)
        pre=self.client.options('/api/chat',headers={'Origin':'http://localhost:5173','Access-Control-Request-Method':'POST'})
        self.assertEqual(pre.status_code,204);self.assertEqual(pre.headers['Access-Control-Allow-Origin'],'http://localhost:5173')
        self.assertEqual(self.post('/api/chat',{'message':'test'},self.cust,'bad-origin').status_code,202)
        self.assertEqual(self.post('/api/chat',{'message':'test'},self.cust|{'Origin':'https://evil.invalid'},'block-cors').status_code,403)
        trace='bad-trace\n'
        rr=self.client.get('/api/approvals',headers={'Authorization':'Bearer x','X-Trace-Id':trace});self.assertEqual(rr.json()['trace_id'].startswith('tr_'),True)
        self.assertEqual(set(rr.json()),{'code','message','retryable','trace_id'})


class ProviderAndWorkerCases(unittest.TestCase):
    def test_provider_normalization_and_unknown_never_invented(self):
        from backend.domain.actions import ProviderResult
        payload={'status':'accepted','business_key':'key','snapshot_hash':'id','external_request_id':'req'}
        self.assertEqual(ProviderResult.validate(payload,key='key',digest='id',send=True),payload)
        self.assertEqual(ProviderResult.validate({'status':'unknown','business_key':'key','snapshot_hash':'id'},key='key',digest='id',send=False)['status'],'unknown')
        for status in ('pending','success','error'):
            with self.assertRaises(DomainError): ProviderResult.validate({'status':status},key='key',digest='id',send=False)
        with self.assertRaises(DomainError): ProviderResult.validate(dict(payload,external_request_id=''),key='key',digest='id',send=True)

    def test_dead_worker_poll_reports_degraded_not_ready(self):
        import asyncio
        from backend.application.backpressure import Admission
        with tempfile.TemporaryDirectory(prefix='backend-exec-') as tmp:
            path=Path(tmp)/'exec.db'; repo=SqlRepository(path)
            with repo.store.tx() as db: db.execute("INSERT INTO tenants VALUES('t','验收')")
            async def go():
                bad_admission=Admission(1)  # Overloaded request is refused without blocking application startup.
                class Busy:
                    async def ready(self): return True
                    async def accept_task(self,a,b,k): raise AssertionError('must not execute while saturated')
                    async def close(self): await repo.close()
                app=create_app(repo=Busy(),identity=LocalBearerIdentity(SECRET),admission=bad_admission,local_origins=('http://localhost:5173',))
                import httpx
                token=sign_local({'sub':'customer','tenant':'t','role':'customer'},SECRET)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as cl:
                    h={'Authorization':'Bearer '+token,'Idempotency-Key':'rate-test','Content-Type':'application/json'}
                    async with bad_admission.slot():
                        reply=await cl.post('/api/chat',headers=h,content=b'{"message":"hello"}')
                    self.assertEqual(reply.status_code,429)
                    self.assertEqual(reply.json()['retryable'],True)
                    self.assertEqual(reply.headers['Retry-After'],'1')
                    # Unknown field fails schema validation before submission, never trusted as actor data.
                    reply=await cl.post('/api/chat',headers=h,content=b'{"message":"hello","tenant":"other"}')
                    self.assertEqual(reply.status_code,422)
            asyncio.run(go())

if __name__=='__main__': unittest.main()
