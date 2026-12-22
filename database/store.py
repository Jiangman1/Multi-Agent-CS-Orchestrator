"""Local transactional repositories and the storage boundary for future HTTP handlers.

PostgreSQL is the intended production authority (design §08). This implementation
uses SQLite explicitly so it can be exercised without installing a server. A real
sale/refund is never performed here. Outbox actions require an injected ActionPort.
"""
from __future__ import annotations

from contextlib import contextmanager, closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import sqlite3
import uuid

TERMINAL = {'completed', 'handed_off', 'failed'}
UTC = timezone.utc


def now(clock=None):
    return (clock() if clock else datetime.now(UTC)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def check_key(key):
    if not isinstance(key, str) or not 1 <= len(key) <= 128:
        raise DeskError('VALIDATION_ERROR', '缺少有效幂等键', 422)


def check_text(text, hi=500):
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= hi:
        raise DeskError('VALIDATION_ERROR', '文本为空或过长', 422)


class DeskError(Exception):
    def __init__(self, code, message, status=409, trace_id='db-local'):
        super().__init__(message)
        self.code, self.status, self.trace_id = code, status, trace_id

    def as_response(self):
        return {'code': self.code, 'message': str(self), 'retryable': False, 'trace_id': self.trace_id}


def actor(user, tenant, *, role='customer', department='服务中心', data_scope=()):
    """Return a trusted, server-side identity. Never derive this from request JSON."""
    return {'user_id': str(user), 'tenant_id': str(tenant), 'role': role,
            'department': str(department), 'data_scope': tuple(data_scope),
            'max_approval_minor': 50000 if role == 'supervisor' else 0}


def validate_action(action):
    if not isinstance(action, dict): raise DeskError('VALIDATION_ERROR', '无效动作', 422)
    if action.get('action_type') not in {'refund_application','compensation','reprice','cancel_order','key_field_change'} or not all(isinstance(action.get(k),str) and action[k].strip() for k in ('order_id','impact','policy_version')):
        raise DeskError('VALIDATION_ERROR', '动作必须含订单、影响、动作类别与政策版本', 422)
    has_amount, has_currency = 'amount_minor' in action, 'currency' in action
    if has_amount != has_currency: raise DeskError('VALIDATION_ERROR', '金额与币种须同时出现', 422)
    if has_amount and (type(action['amount_minor']) is not int or action['amount_minor'] < 0 or not isinstance(action['currency'], str) or not re.fullmatch(r'[A-Z]{3}', action['currency'])):
        raise DeskError('VALIDATION_ERROR', '金额为整数最小货币单位，币种为 ISO 三字母', 422)
    if action['action_type'] in {'refund_application','compensation','reprice'} and not has_amount:
        raise DeskError('VALIDATION_ERROR', '资金类动作缺少金额', 422)


class Store:
    """SQLite adapter for local integration. Amounts use integer minor units.
    PostgreSQL transactions need SELECT FOR UPDATE (or equivalent) and adversarial concurrency tests.
    """
    def __init__(self, path, clock=None):
        self.path = str(path) if str(path) != ':memory:' else 'file:desk-memory?mode=memory&cache=shared'
        self.uri = self.path.startswith('file:')
        self.actions = None
        self._open_conns = []
        self.clock = lambda: datetime.now(UTC) if clock is None else clock()
        self._keep = None
        if ':memory:' in self.path:
            self._keep = sqlite3.connect(self.path,uri=True)
        self.connect().close()

    def close_all(self):
        for db in list(self._open_conns):
            try: db.close()
            except sqlite3.Error: pass
        self._open_conns.clear()

    def __del__(self):
        self.close_all()

    def close(self):
        self.close_all()
        if self._keep:
            self._keep.close(); self._keep = None
        self.uri=False

    def connect(self):
        db = sqlite3.connect(self.path, uri=self.uri, timeout=15, isolation_level=None, cached_statements=0)
        self._open_conns.append(db)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA busy_timeout=15000')
        return db

    def migrate(self, target=None):
        directory = Path(__file__).parent / 'migrations'
        db = self.connect()
        try:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE IF NOT EXISTS _migrations(name TEXT PRIMARY KEY, checksum TEXT NOT NULL, applied_at TEXT NOT NULL)')
            for file in sorted(directory.glob('*.sql')):
                text = file.read_text(encoding='utf-8')
                rec = db.execute('SELECT checksum FROM _migrations WHERE name=?', (file.name,)).fetchone()
                if rec:
                    if rec[0] != digest(text):
                        raise RuntimeError(f'已应用迁移被修改: {file.name}，请新增迁移')
                    continue
                db.execute('BEGIN IMMEDIATE')
                try:
                    db.executescript('BEGIN IMMEDIATE;\n' + text + f"\nINSERT INTO _migrations VALUES('{file.name}','{digest(text)}','{now(self.clock)}');\nCOMMIT;")
                    # executescript may implicitly commit before a trailing COMMIT; each file also commits explicitly.
                except Exception:
                    if db.in_transaction: db.rollback()
                    raise
            return self
        finally:
            db.close()

    @contextmanager
    def tx(self, conn=None):
        if conn is not None:
            yield conn
            return
        db = self.connect()
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.execute('COMMIT')
        except BaseException as error:
            if db.in_transaction: db.execute('ROLLBACK')
            if isinstance(error, sqlite3.IntegrityError):
                raise DeskError('STATE_CONFLICT','违反业务唯一性或版本约束',409) from error
            raise
        finally:
            db.close()

    def rows(self, sql, params=()):
        db=self.connect()
        try: return [dict(r) for r in db.execute(sql, params)]
        finally: db.close()

    def first(self, sql, params=()):
        db=self.connect()
        try:
            r = db.execute(sql, params).fetchone()
            return dict(r) if r else None
        finally: db.close()

    def backup(self, target):
        source=self.connect(); copy=self.connect() if Path(target).exists() and str(target) == self.path else sqlite3.connect(target)
        try: source.backup(copy)
        finally:
            source.close()
            if copy is not self: copy.close()

    def audit(self, db, a, *, operation, resource, key, trace=None, result='ok'):
        db.execute('INSERT INTO audit_logs(tenant_id,actor_id,action,resource,request_id,trace_id,result,created_at) VALUES(?,?,?,?,?,?,?,?)', (a['tenant_id'],a['user_id'],operation,resource,key,trace or 'tr_'+uuid.uuid4().hex,result,now(self.clock)))

    def command(self, db, a, *, key, operation, resource, body, handler, status=200):
        check_key(key)
        scope = (a['tenant_id'],a['user_id'],operation,resource,key)
        row = db.execute('SELECT * FROM request_keys WHERE tenant_id=? AND actor_id=? AND operation=? AND resource_id=? AND key=?',scope).fetchone()
        if row:
            if row['request_hash'] != digest(body):
                raise DeskError('IDEMPOTENCY_CONFLICT','同一幂等键用于不同请求内容',409)
            return json.loads(row['response_json'])
        try:
            result = handler(db)
        except DeskError as error:
            if error.status >= 500 or status not in (200,202): raise
            self.audit(db,a,operation=operation,resource=resource,key=key,result=error.code)
            raise
        trace = result.get('trace_id','db-local')
        db.execute('INSERT INTO request_keys(tenant_id,actor_id,operation,resource_id,key,request_hash,response_status,response_json) VALUES(?,?,?,?,?,?,?,?)',(*scope,digest(body),status,json.dumps(result,ensure_ascii=False,separators=(',',':'))))
        self.audit(db,a,operation=operation,resource=resource,key=key,trace=trace)
        return result

    def run_command(self, a, *, key, operation, resource, body, handler, status=200):
        """One outermost transaction wraps the idempotency record, command and all side effects."""
        if status not in (200,202) or a['role'] not in ('customer','agent','supervisor'):
            raise DeskError('FORBIDDEN','操作不受支持',403)
        check_key(key)
        with self.tx() as db:
            row=db.execute('SELECT * FROM request_keys WHERE tenant_id=? AND actor_id=? AND operation=? AND resource_id=? AND key=?',(a['tenant_id'],a['user_id'],operation,resource,key)).fetchone()
            if row:
                if row['request_hash']!=digest(body): raise DeskError('IDEMPOTENCY_CONFLICT','同键异体',409)
                return json.loads(row['response_json'])
            if operation=='approval.decide':
                if a['role']!='supervisor': raise DeskError('FORBIDDEN','缺少审批角色',403)
                approved=db.execute('SELECT applicant_id,action_snapshot,version FROM approvals WHERE tenant_id=? AND approval_id=?',(a['tenant_id'],resource)).fetchone()
                if approved and approved['applicant_id']==a['user_id']: raise DeskError('FORBIDDEN','不能自审',403)
                if approved and body.get('decision')=='approved' and json.loads(approved['action_snapshot']).get('amount_minor',0)>a['max_approval_minor']: raise DeskError('FORBIDDEN','超出审批额度',403)
                if approved and body.get('version')!=approved['version']: raise DeskError('VERSION_CONFLICT','审批版本已变化',409)
                if approved and db.execute('SELECT expires_at FROM approvals WHERE tenant_id=? AND approval_id=?',(a['tenant_id'],resource)).fetchone()['expires_at']<=now(self.clock): raise DeskError('APPROVAL_EXPIRED','审批已过期',410)
            elif operation=='approval.withdraw' and a['role']!='customer': raise DeskError('NOT_FOUND','审批不可见',404)
            try:
                result=handler(db)
            except DeskError as error:
                self.audit(db,a,operation=operation,resource=resource,key=key,result=error.code)
                raise
            db.execute('INSERT INTO request_keys(tenant_id,actor_id,operation,resource_id,key,request_hash,response_status,response_json) VALUES(?,?,?,?,?,?,?,?)',(a['tenant_id'],a['user_id'],operation,resource,key,digest(body),status,json.dumps(result,ensure_ascii=False,separators=(',',':'))))
            self.audit(db,a,operation=operation,resource=resource,key=key,trace=result.get('trace_id'))
            return result

    def enqueue(self, db, tenant, kind, dedup_key, aggregate_id, payload=None, *, ready_at=None):
        if isinstance(aggregate_id,dict) and payload is None:
            payload,aggregate_id=aggregate_id,dedup_key

        at = now(self.clock)
        row = db.execute('SELECT payload_json FROM outbox WHERE dedup_key=?',(dedup_key,)).fetchone()
        if row:
            if json.loads(row[0]) != payload: raise DeskError('OUTBOX_CONFLICT','相同命令标识具有不同载荷')
            return
        db.execute('INSERT INTO outbox VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',('cmd_'+uuid.uuid4().hex,tenant,kind,dedup_key,aggregate_id,json.dumps(payload),'pending',ready_at or at,None,None,0,0,at,at))

    @contextmanager
    def _owned_conversation(self, db, a, conversation_id):
        if a['role'] not in ('agent','supervisor'):
            raise DeskError('NOT_FOUND','会话不存在或无权访问',404)
        row = db.execute('SELECT * FROM conversations WHERE tenant_id=? AND conversation_id=?',(a['tenant_id'],conversation_id)).fetchone()
        if not row: raise DeskError('NOT_FOUND','会话不存在或无权访问',404)
        if a['role']=='agent' and row['mode'] in ('wait','human') and row['ticket_id']:
            t = db.execute('SELECT * FROM tickets WHERE tenant_id=? AND ticket_id=?',(a['tenant_id'],row['ticket_id'])).fetchone()
            if not t or (t['category'] not in a['data_scope'] and t['owner_id']!=a['user_id'] and '*' not in a['data_scope']):
                raise DeskError('NOT_FOUND','会话不存在或无权访问',404)
        yield row

    def _action_for_approval(self, db, tenant, approval_id):
        a = db.execute('SELECT task_id,snapshot_hash FROM approvals WHERE tenant_id=? AND approval_id=?',(tenant,approval_id)).fetchone()
        if a:
            db.execute('INSERT OR IGNORE INTO action_requests VALUES(?,?,?,?,?,?,?,?,?,?,?)',('act_'+approval_id,tenant,approval_id,a['task_id'],'approval:'+approval_id,a['snapshot_hash'],'prepared',None,None,now(self.clock),now(self.clock)))

    def _chat(self, db, a, conversation_id, task_id, version, expected):
        if not isinstance(version,int) or isinstance(version,bool) or version < 1:
            raise DeskError('VALIDATION_ERROR','版本必须为正整数',422)
        row = db.execute('SELECT * FROM conversations WHERE tenant_id=? AND conversation_id=?',(a['tenant_id'],conversation_id)).fetchone()
        if not row or row['task_id'] != task_id or (a['role']=='agent' and row['mode']!='ai' and not row['ticket_id']):
            raise DeskError('NOT_FOUND','任务或会话不在权限范围',404)
        if a['role']=='agent' and row['ticket_id']:
            t = db.execute('SELECT owner_id,category FROM tickets WHERE tenant_id=? AND ticket_id=?',(a['tenant_id'],row['ticket_id'])).fetchone()
            if not t or (t['owner_id'] != a['user_id'] and '*' not in a['data_scope']):
                raise DeskError('NOT_FOUND','任务或会话不在权限范围',404)
        return row

    def _cancel_action(self, db, a, c):
        return None

    def _task_progress(self, db, a, c, version, ticket=None):
        t=db.execute('SELECT * FROM tasks WHERE tenant_id=? AND task_id=?',(a['tenant_id'],c['task_id'])).fetchone()
        if t['status'] in TERMINAL:
            self.enqueue(db,a['tenant_id'],'CONFIRM_HANDOFF','HANDOFF:'+ticket,{'ticket_id':ticket,'task_id':c['task_id'],'version':version})
            return
        self.append_event(db,a,t['task_id'],'done',{'status':'handed_off','resolution':'manual_handoff'})
        self.enqueue(db,a['tenant_id'],'CONFIRM_HANDOFF','HANDOFF:'+ticket,{'ticket_id':ticket,'task_id':c['task_id'],'version':version})

    def append_event(self,db,a,task_id,event,payload):
        if event not in ('plan','agent_started','agent_done','approval_required','done','error'): raise DeskError('VALIDATION_ERROR','未知事件',422)
        t=db.execute('SELECT * FROM tasks WHERE tenant_id=? AND task_id=?',(a['tenant_id'],task_id)).fetchone()
        if not t: raise DeskError('NOT_FOUND','任务不存在',404)
        if t['status'] in TERMINAL: raise DeskError('STATE_CONFLICT','任务已结束',409)
        if event=='done' and payload.get('status') not in ('completed','handed_off'): raise DeskError('VALIDATION_ERROR','结束事件状态无效',422)
        if event=='error' and payload.get('status')!='failed': raise DeskError('VALIDATION_ERROR','错误事件状态无效',422)
        if payload.get('step_id') and payload.get('branch') not in ('order','logistics','knowledge','risk'): raise DeskError('VALIDATION_ERROR','未知分支',422)
        seq=t['last_seq']+1; at=now(self.clock)
        db.execute('INSERT INTO task_events VALUES(?,?,?,?,?,?,?)',(a['tenant_id'],task_id,seq,event,at,'worker',json.dumps(payload,ensure_ascii=False,separators=(',',':'))))
        status={'done':payload.get('status',t['status']),'error':'failed'}.get(event,t['status'])
        if event=='done' and status not in ('completed','handed_off'): raise DeskError('VALIDATION_ERROR','终态不合法',422)
        resolution=payload.get('resolution') if event=='done' else 'failed' if event=='error' else t['resolution']
        db.execute('UPDATE tasks SET last_seq=?,status=?,resolution=coalesce(?,resolution),updated_at=?,version=version+1 WHERE task_id=?',(seq,status,resolution,at,task_id))
        return seq

    def events(self,a,task_id,after=0):
        if type(after) is not int or after<0: raise DeskError('VALIDATION_ERROR','无效事件游标',422)
        t=self.first('SELECT * FROM tasks WHERE tenant_id=? AND task_id=?',(a['tenant_id'],task_id))
        if not t or (a['role']=='customer' and t['user_id']!=a['user_id']): raise DeskError('NOT_FOUND','任务不可见',404)
        if after>t['last_seq']: raise DeskError('CURSOR_AHEAD','游标超前',409)
        oldest=self.first('SELECT min(seq) AS seq FROM task_events WHERE task_id=?',(task_id,))['seq']
        if after and oldest is None or after and after < (oldest or 1)-1: raise DeskError('CURSOR_EXPIRED','游标已过期，请刷新快照',410)
        return self.rows('SELECT seq AS id,type AS event,payload_json AS data FROM task_events WHERE task_id=? AND seq>? ORDER BY seq',(task_id,after))

    def _approval_scope(self, db, a, approval_id, write=False):
        ap=db.execute('SELECT * FROM approvals WHERE tenant_id=? AND approval_id=?',(a['tenant_id'],approval_id)).fetchone()
        if not ap or a['role'] not in ('agent','supervisor','customer'): raise DeskError('NOT_FOUND','审批单不可见',404)
        if a['role']=='customer':
            if not write or ap['applicant_id']!=a['user_id']: raise DeskError('NOT_FOUND','审批单不可见',404)
        elif a['role']=='agent' and (ap['status']=='draft' or ap['applicant_id']!=a['user_id']): raise DeskError('NOT_FOUND','审批单不可见',404)
        return ap

    def approval_view(self,a,approval_id):
        with self.connect() as db:
            ap=self._approval_scope(db,a,approval_id)
            return self._approval_dto(db,ap)

    def _approval_dto(self,db,ap):
        return {'approval_id':ap['approval_id'],'task_id':ap['task_id'],'status':ap['status'],'version':ap['version'],'action':json.loads(ap['action_snapshot']),'risk_reason':ap['risk_reason'],'applicant_ref':ap['applicant_id'],'reviewer_ref':ap['reviewer_id'],'comment':ap['comment'],'decided_at':ap['decision_at'],'expires_at':ap['expires_at'],'snapshot_hash':ap['snapshot_hash'],'evidence':self.rows('SELECT evidence_id,doc_version,chunk_id,source,effective_at,expires_at FROM approval_evidence WHERE approval_id=? ORDER BY ordinal',(ap['approval_id'],))}

    def decide(self,a,approval_id,body,key):
        if not isinstance(body,dict) or set(body)-{'decision','version','comment'} or set(body)&{'decision','version'}!={'decision','version'}: raise DeskError('VALIDATION_ERROR','决定字段不合法',422)
        if body['decision'] not in ('approved','rejected') or type(body['version']) is not int or body['version']<1: raise DeskError('VALIDATION_ERROR','决定或版本无效',422)
        if body['decision']=='rejected' and not body.get('comment','').strip(): raise DeskError('VALIDATION_ERROR','拒绝必须填写理由',422)
        if 'comment' in body: check_text(body['comment'],500)
        if a['role']!='supervisor': raise DeskError('FORBIDDEN','缺少审批角色',403)
        def apply(db):
                ap=self._approval_scope(db,a,approval_id,write=True)
                if ap['status']=='draft': raise DeskError('NOT_FOUND','审批单尚未激活',404)
                action=json.loads(ap['action_snapshot'])
                if ap['applicant_id']==a['user_id']: raise DeskError('FORBIDDEN','不能自审',403)
                if action.get('amount_minor',0)>a['max_approval_minor']: raise DeskError('FORBIDDEN','超出审批额度',403)
                order=db.execute('SELECT * FROM local_orders WHERE tenant_id=? AND order_id=?',(a['tenant_id'],action['order_id'])).fetchone()
                if order and (a['department'] not in order['department_scope'].split(',') and '*' not in a['data_scope']): raise DeskError('FORBIDDEN','超出订单授权范围',403)
                if ap['status']!='pending': raise DeskError('STATE_CONFLICT','审批已处理',409)
                if body['version']!=ap['version']: raise DeskError('VERSION_CONFLICT','审批版本已变化',409)
                at=now(self.clock)
                if ap['expires_at']<=at: raise DeskError('APPROVAL_EXPIRED','审批已过期',410)
                if not db.execute('SELECT 1 FROM audit_logs WHERE tenant_id=? AND request_id=? AND result=?',(a['tenant_id'],key,'pending')).fetchone():
                    db.execute('INSERT INTO audit_logs(tenant_id,actor_id,action,resource,request_id,trace_id,result,created_at) VALUES(?,?,?,?,?,?,?,?)',(a['tenant_id'],a['user_id'],'approval.decide',approval_id,key,'tr_'+uuid.uuid4().hex,'pending',at))
                r=db.execute("UPDATE approvals SET reviewer_id=?,status=?,comment=?,decision_at=?,updated_at=?,version=version+1 WHERE tenant_id=? AND approval_id=? AND status='pending' AND version=? AND expires_at>?",(a['user_id'],body['decision'],body.get('comment','').strip(),at,at,a['tenant_id'],approval_id,ap['version'],at))
                if not r.rowcount: raise DeskError('VERSION_CONFLICT','审批已更新',409)
                ap=dict(ap,version=ap['version']+1,status=body['decision'],reviewer_id=a['user_id'],decision_at=at,comment=body.get('comment','').strip())
                if body['decision']=='approved': self._action_for_approval(db,a['tenant_id'],approval_id)
                else: db.execute("UPDATE tasks SET resolution=?,status='completed',updated_at=?,version=version+1 WHERE tenant_id=? AND task_id=? AND status='awaiting_approval'",('rejected' if body['decision']=='rejected' else 'withdrawn',at,a['tenant_id'],ap['task_id']))
                self.enqueue(db,a['tenant_id'],'RESUME','RESUME:'+approval_id,{'approval_id':approval_id,'decision':ap['status'],'version':ap['version'],'thread_id':db.execute('SELECT thread_id FROM tasks WHERE task_id=?',(ap['task_id'],)).fetchone()['thread_id']})
                return self._approval_dto(db,ap)
        return self.run_command(a,key=key,operation='approval.decide',resource=approval_id,body=body,handler=apply)

    def withdraw(self,a,approval_id,body,key):
        if not isinstance(body,dict) or set(body)!={'version','reason'} or type(body['version']) is not int or body['version']<1: raise DeskError('VALIDATION_ERROR','撤回入参无效',422)
        check_text(body['reason'],500)
        def apply(db):
                ap=self._approval_scope(db,a,approval_id,write=True)
                if ap['status']!='pending': raise DeskError('STATE_CONFLICT','不可撤回此审批',409)
                if body['version']!=ap['version']: raise DeskError('VERSION_CONFLICT','版本已更新',409)
                at=now(self.clock)
                if ap['expires_at']<=at: raise DeskError('APPROVAL_EXPIRED','审批已过期',410)
                db.execute("UPDATE approvals SET status='withdrawn',comment=?,decision_at=?,updated_at=?,version=version+1 WHERE tenant_id=? AND approval_id=?",(body['reason'].strip(),at,at,a['tenant_id'],approval_id))
                db.execute("UPDATE tasks SET resolution='withdrawn',status='completed',updated_at=?,version=version+1 WHERE tenant_id=? AND task_id=? AND status='awaiting_approval'",(at,a['tenant_id'],ap['task_id']))
                thread=db.execute('SELECT thread_id FROM tasks WHERE task_id=?',(ap['task_id'],)).fetchone()['thread_id']
                self.enqueue(db,a['tenant_id'],'RESUME','RESUME:'+approval_id,{'approval_id':approval_id,'decision':'withdrawn','version':ap['version']+1,'thread_id':thread})
                return self._approval_dto(db,db.execute('SELECT * FROM approvals WHERE approval_id=?',(approval_id,)).fetchone())
        return self.run_command(a,key=key,operation='approval.withdraw',resource=approval_id,body=body,handler=apply)

    def expire_approvals(self, now_value=None):
        """Do not delete pending rows; close with an audit and idempotent resume signal."""
        at=now_value or now(self.clock)
        with self.tx() as db:
            rows=db.execute("SELECT * FROM approvals WHERE status='pending' AND expires_at<=?",(at,)).fetchall()
            ids=[ap['approval_id'] for ap in rows]
            for ap in rows:
                db.execute("UPDATE approvals SET status='expired',decision_at=?,comment='审批期限届满',updated_at=?,version=version+1 WHERE tenant_id=? AND approval_id=? AND status='pending' AND expires_at<=?",(at,at,ap['tenant_id'],ap['approval_id'],at))
                db.execute("UPDATE tasks SET resolution='expired',status='completed',updated_at=?,version=version+1 WHERE tenant_id=? AND task_id=? AND status='awaiting_approval'",(at,ap['tenant_id'],ap['task_id']))
                thread=db.execute('SELECT thread_id FROM tasks WHERE task_id=?',(ap['task_id'],)).fetchone()['thread_id']
                self.enqueue(db,ap['tenant_id'],'RESUME','RESUME:'+ap['approval_id'],{'approval_id':ap['approval_id'],'decision':'expired','version':ap['version']+1,'thread_id':thread})
                self.audit(db,actor('system',ap['tenant_id'],role='supervisor'),operation='approval.expire',resource=ap['approval_id'],key='expiry:'+str(ap['version']+1),result='expired')
        return ids

    def lease_commands(self, worker, now_value=None, lease_seconds=30, limit=20):
        """At-most-once execution is the ActionPort's duty; this is an outbox lease, not a distributed lock."""
        if not isinstance(worker,str) or not worker: raise ValueError('worker required')
        at=now(self.clock); expiry=(self.clock() if now_value is None else datetime.fromisoformat(now_value.replace('Z','+00:00')))+timedelta(seconds=lease_seconds)
        until=expiry.strftime('%Y-%m-%dT%H:%M:%S.%fZ')
        with self.tx() as db:
            rows=db.execute("SELECT * FROM outbox WHERE (status='pending' AND available_at<=?) OR (status='leased' AND lease_until<=?) ORDER BY created_at LIMIT ?",(at,at,limit)).fetchall()
            for row in rows:
                db.execute("UPDATE outbox SET status='leased',lease_owner=?,lease_until=?,fence=fence+1,attempt=attempt+1,updated_at=? WHERE command_id=?",(worker,until,at,row['command_id']))
            return [dict(r) for r in db.execute("SELECT * FROM outbox WHERE lease_owner=? AND status='leased' AND lease_until=?",(worker,until))]

    def retire_lease_conversation(self,conversation_id):
        """Conversation state changes do not destroy the historical delivery lease."""
        return self.first('SELECT * FROM delivery_leases WHERE conversation_id=?',(conversation_id,))

    def cancel_pending_delivery(self, message_id, reason='ROUTING_CHANGED'):
        with self.tx() as db:
            m=db.execute('SELECT * FROM messages WHERE message_id=?',(message_id,)).fetchone()
            if not m or m['status']!='pending': return False
            c=db.execute('SELECT * FROM conversations WHERE conversation_id=?',(m['conversation_id'],)).fetchone()
            if m['sender_kind']!='ai' or m['generation']!=c['version'] or c['mode']!='ai':
                if not db.execute("UPDATE messages SET status='cancelled' WHERE message_id=? AND status='pending'",(message_id,)).rowcount: return False
                db.execute("UPDATE outbox SET status='done',lease_owner=NULL,lease_until=NULL,updated_at=? WHERE dedup_key=?",(now(self.clock),'DELIVER:'+message_id))
                return True
            return False

    def dispatch_delivery(self,command_id,worker,fence):
        """No vendor call: atomically finalize a fictional local message only if generation matches."""
        with self.tx() as db:
            command=db.execute("SELECT * FROM outbox WHERE command_id=? AND status='leased' AND lease_owner=? AND fence=?",(command_id,worker,fence)).fetchone()
            if not command: raise DeskError('LEASE_LOST','提示投递租约无效',409)
            data=json.loads(command['payload_json']); m=db.execute('SELECT * FROM messages WHERE message_id=?',(data['message_id'],)).fetchone()
            c=db.execute('SELECT * FROM conversations WHERE conversation_id=?',(m['conversation_id'],)).fetchone()
            if not m or m['status']!='pending' or (m['sender_kind']=='ai' and (m['generation']!=c['version'] or c['mode']!='ai')):
                db.execute("UPDATE outbox SET status='done',lease_owner=NULL,lease_until=NULL,updated_at=? WHERE command_id=?",(now(self.clock),command_id))
                return False
            db.execute("UPDATE messages SET status='sent',sent_at=? WHERE message_id=?",(now(self.clock),data['message_id']))
            db.execute("UPDATE outbox SET status='done',lease_owner=NULL,lease_until=NULL,updated_at=? WHERE command_id=?",(now(self.clock),command_id))
            return True

    def mark_command_quarantined(self, command_id, worker, fence, reason):
        with self.tx() as db:
            r=db.execute("UPDATE outbox SET status='quarantined',lease_owner=NULL,lease_until=NULL,updated_at=? WHERE command_id=? AND status='leased' AND lease_owner=? AND fence=?",(now(self.clock),command_id,worker,fence))
            if not r.rowcount: raise DeskError('LEASE_LOST','租约已失效',409)
            self.audit(db,actor(worker,'system',role='agent'),operation='command.quarantine',resource=command_id,key=f'{fence}',result=reason)

    def begin_action(self, action_id, worker, fence):
        """T5: durable intent BEFORE external IO. Never retries sending or unknown states."""
        with self.tx() as db:
            cmd=db.execute("SELECT * FROM outbox WHERE command_id=? AND status='leased' AND lease_owner=? AND fence=?",(action_id,worker,fence)).fetchone()
            if not cmd: raise DeskError('LEASE_LOST','发送租约无效',409,worker)
            if not self.actions: raise DeskError('ACTION_PORT_REQUIRED','未配置外部动作端口',503,worker)
            if cmd['kind']!='ACTION_SEND': raise DeskError('STATE_CONFLICT','该命令为工作流恢复，不是动作发送',409,worker)
            data=json.loads(cmd['payload_json']); act=db.execute('SELECT * FROM action_requests WHERE action_id=?',(data.get('action_id',''),)).fetchone()
            if not act: raise DeskError('NOT_FOUND','动作账不存在或不在范围',404,worker)
            if data.get('task_id') != act['task_id']: raise DeskError('LEASE_LOST','发送租约与动作不匹配',409,worker)
            ap=db.execute('SELECT * FROM approvals WHERE approval_id=?',(act['approval_id'],)).fetchone()
            if ap['status']!='approved' or ap['version']!=data['approval_version']: raise DeskError('AUTHORIZATION_STALE','审批失效或版本不匹配',409,worker)
            if ap['snapshot_hash']!=act['snapshot_hash'] or act['status'] not in ('prepared',): raise DeskError('STATE_CONFLICT','已发送、未知或终态不能再次扣款',409,worker)
            at=now(self.clock)
            if ap['expires_at']<=at: raise DeskError('APPROVAL_EXPIRED','审批已过期',409,worker)
            c=db.execute('SELECT * FROM conversations WHERE conversation_id=(SELECT conversation_id FROM tasks WHERE task_id=?)',(act['task_id'],)).fetchone()
            if c['version']!=data['handoff_version']: raise DeskError('AUTHORIZATION_STALE','转接期间授权已失效，请重新核实',409,worker)
            if self.actions is None: raise DeskError('ACTION_PORT_REQUIRED','未配置外部动作端口',503,worker)  # after lease validation, before durable intent
            if not db.execute("UPDATE action_requests SET status='sending',updated_at=? WHERE action_id=? AND status='prepared'",(at,action_id)).rowcount: raise DeskError('STATE_CONFLICT','已被其他 Worker 领取',409,worker)
            return {'action_id':action_id,'snapshot_hash':act['snapshot_hash'],'business_key':act['business_key'],'frozen_action':json.loads(ap['action_snapshot']),'worker':worker,'fence':fence}
        # The caller sends AFTER this transaction commits. On timeout call record_action_result(..., 'unknown').

    def enqueue_action_send(self, approval_id):
        """After policy/order/quota recheck, enqueue ONE contracted external send; no auto-redelivery on unknown."""
        with self.tx() as db:
            ap=db.execute('SELECT * FROM approvals WHERE approval_id=?',(approval_id,)).fetchone()
            if not ap or ap['status']!='approved': raise DeskError('STATE_CONFLICT','未批准的动作不得发送',409)
            act=db.execute('SELECT * FROM action_requests WHERE approval_id=?',(approval_id,)).fetchone()
            if not act or act['status']!='prepared' or act['snapshot_hash']!=ap['snapshot_hash']: raise DeskError('STATE_CONFLICT','动作账不可发送',409)
            task=db.execute('SELECT * FROM tasks WHERE task_id=?',(act['task_id'],)).fetchone()
            c=db.execute('SELECT * FROM conversations WHERE conversation_id=?',(task['conversation_id'],)).fetchone()
            payload={'action_id':act['action_id'],'task_id':act['task_id'],'approval_version':ap['version'],'handoff_version':c['version']}
            dedup='SEND:'+approval_id
            dup=db.execute('SELECT * FROM outbox WHERE dedup_key=?',(dedup,)).fetchone()
            if dup: return dup['command_id']
            at=now(self.clock); cid='cmd_'+uuid.uuid4().hex
            db.execute('INSERT INTO outbox VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(cid,ap['tenant_id'],'ACTION_SEND',dedup,payload['action_id'],json.dumps(payload),'pending',at,None,None,0,0,at,at))
            return cid

    def prepare_action(self, approval_id, payload, *, handoff_version):
        """Precheck current authorization once, then durably mark intent. Does not call provider."""
        with self.tx() as db:
            ap=db.execute('SELECT * FROM approvals WHERE approval_id=?',(approval_id,)).fetchone()
            act=db.execute('SELECT * FROM action_requests WHERE approval_id=?',(approval_id,)).fetchone()
            if not ap or not act or act['status']!='prepared' or ap['status']!='approved' or act['snapshot_hash']!=ap['snapshot_hash']:
                raise DeskError('STATE_CONFLICT','动作不处于可发送状态',409)
            t=db.execute('SELECT * FROM tasks WHERE task_id=?',(act['task_id'],)).fetchone()
            c=db.execute('SELECT * FROM conversations WHERE conversation_id=?',(t['conversation_id'],)).fetchone()
            if ap['expires_at']<=now(self.clock): raise DeskError('APPROVAL_EXPIRED','审批过期',409)
            if c['version']!=handoff_version: raise DeskError('AUTHORIZATION_STALE','授权上下文已变',409)
            if t['status']!='awaiting_approval': raise DeskError('STATE_CONFLICT','任务已越过审批点，先对账',409)
            action=json.loads(ap['action_snapshot']); order=db.execute('SELECT status,customer_id FROM local_orders WHERE tenant_id=? AND order_id=?',(ap['tenant_id'],action['order_id'])).fetchone()
            if order and order['customer_id']!=t['user_id']: raise DeskError('AUTHORIZATION_STALE','订单归属已变',409)
            if order and order['status']=='after_sale' and action['action_type']=='cancel_order': raise DeskError('AUTHORIZATION_STALE','订单状态已变化',409)
            if action['action_type']=='refund_application' and order and int(order['status']=='delivered')==0:
                raise DeskError('AUTHORIZATION_STALE','订单尚未达到可申请退款状态',409)
            if self.actions is None: raise DeskError('ACTION_PORT_REQUIRED','未配置外部动作端口',503)
            at=now(self.clock)
            if not db.execute("UPDATE action_requests SET status='sending',updated_at=? WHERE action_id=? AND status='prepared'",(at,act['action_id'])).rowcount:
                raise DeskError('STATE_CONFLICT','发送意图已被其他实例占用',409)
            db.execute('INSERT OR IGNORE INTO backend_jobs(command_id,payload_json,updated_at) SELECT command_id,?,? FROM outbox WHERE command_id=?',(json.dumps(payload),at,payload['command_id']))
            return {'action_id':act['action_id'],'business_key':act['business_key'],'frozen_action':action,'snapshot_hash':act['snapshot_hash']}

    def action_for_lookup(self, action_id):
        with closing(self.connect()) as db:
            act=db.execute("SELECT a.action_id,a.business_key,a.snapshot_hash,j.command_id,j.last_error FROM action_requests a JOIN outbox o ON o.dedup_key='SEND:'||a.approval_id LEFT JOIN backend_jobs j ON j.command_id=o.command_id WHERE a.action_id=? AND a.status='prepared'",(action_id,)).fetchone()
            return dict(act) if act else None

    def own_command(self, command_id, worker, fence, task_id):
        with closing(self.connect()) as db:
            row=db.execute("SELECT o.lease_owner,o.lease_until,o.fence,j.payload_json FROM outbox o JOIN backend_jobs j USING(command_id) WHERE o.command_id=? AND o.status='leased' AND o.kind='ACTION_SEND'",(command_id,)).fetchone()
            if not row or row['lease_owner']!=worker or row['fence']!=fence or row['lease_until']<=now(self.clock):
                raise DeskError('LEASE_LOST','对账发送租约已丢失',409)
            return json.loads(row['payload_json'])['task_id']==task_id

    def finish_command_and_requeue(self, command_id, worker, fence, status, task_id=None):
        with self.tx() as db:
            changed=db.execute("UPDATE outbox SET status=?,lease_owner=NULL,lease_until=NULL,updated_at=? WHERE command_id=? AND status='leased' AND lease_owner=? AND fence=?",(status,now(self.clock),command_id,worker,fence)).rowcount
            if changed!=1: raise DeskError('LEASE_LOST','对账租约已失效',409)
            return True

    def record_action_result(self, action_id, result):
        """Persist actual provider outcome; unknown is a durable state, never declined."""
        with self.tx() as db:
            act=db.execute('SELECT * FROM action_requests WHERE action_id=?',(action_id,)).fetchone()
            if not act or act['status'] not in ('sending','unknown'): raise DeskError('STATE_CONFLICT','仅可确认已发送或未决账',409)
            status=result.get('status'); key=result.get('business_key'); ref=result.get('external_request_id')
            if status=='unknown':
                if result.get('business_key')!=act['business_key'] or result.get('snapshot_hash')!=act['snapshot_hash']: raise DeskError('ACTION_IMMUTABLE','对账参数不可变',409)
                db.execute("UPDATE action_requests SET status='unknown',next_check_at=?,updated_at=? WHERE action_id=?",(result.get('next_check_at') or now(self.clock),now(self.clock),action_id))
                t=db.execute('SELECT status FROM tasks WHERE task_id=?',(act['task_id'],)).fetchone()
                if t['status'] not in TERMINAL:
                    db.execute("UPDATE tasks SET status='reconciling',resolution=NULL,version=version+1,updated_at=? WHERE task_id=?",(now(self.clock),act['task_id']))
                return {'status':status}
            if status not in ('accepted','declined') or key!=act['business_key'] or result.get('snapshot_hash')!=act['snapshot_hash'] or not isinstance(ref,str) or not ref:
                raise DeskError('ACTION_RECEIPT_CONFLICT','实际回执缺少键、摘要或外部编号',409)
            db.execute('INSERT INTO provider_receipts VALUES(?,?,?,?)',(act['tenant_id'],key,act['snapshot_hash'],ref))
            db.execute('UPDATE action_requests SET status=?,external_request_id=?,updated_at=? WHERE action_id=?',(status,ref,now(self.clock),action_id))
            t=db.execute('SELECT * FROM tasks WHERE task_id=?',(act['task_id'],)).fetchone()
            if t['status'] not in TERMINAL:
                outcome='application_accepted' if status=='accepted' else 'action_declined'
                self.append_event(db,actor('action-worker',act['tenant_id'],role='agent'),t['task_id'],'done',{'status':'completed','resolution':outcome})
            return {'status':status,'external_request_id':ref}

    def complete_command(self, command_id, worker, fence):
        db=self.connect()
        try:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute("UPDATE outbox SET status='done',lease_owner=NULL,lease_until=NULL,updated_at=? WHERE command_id=? AND status='leased' AND lease_owner=? AND fence=?",(now(self.clock),command_id,worker,fence)).rowcount:
                raise DeskError('LEASE_LOST','租约已过期或被其他 Worker 接管',409)
            db.execute('COMMIT')
        except BaseException:
            if db.in_transaction: db.execute('ROLLBACK')
            raise
        finally: db.close()

    def confirm_handoff_command(self, command_id, worker, fence):
        """Conversation handoff is authoritative and independent from an older graph terminal state."""
        with self.tx() as db:
            cmd=db.execute("SELECT * FROM outbox WHERE command_id=? AND kind='CONFIRM_HANDOFF' AND status='leased' AND lease_owner=? AND fence=?",(command_id,worker,fence)).fetchone()
            if not cmd: raise DeskError('LEASE_LOST','租约无效',409)
            data=json.loads(cmd['payload_json']); c=db.execute('SELECT * FROM conversations WHERE ticket_id=?',(data['ticket_id'],)).fetchone()
            t=db.execute('SELECT * FROM tasks WHERE task_id=?',(c['task_id'],)).fetchone()
            if c['mode'] not in ('wait','human','closed'): raise DeskError('STATE_CONFLICT','会话未处于人工流程',409)
            if c['mode']=='wait' and t['status'] in ('running','handed_off'):
                if t['status']=='running': self.append_event(db,actor(worker,c['tenant_id'],role='agent'),t['task_id'],'done',{'status':'handed_off','resolution':'manual_handoff'})
            db.execute("UPDATE outbox SET status='done',lease_owner=NULL,lease_until=NULL,updated_at=? WHERE command_id=? AND lease_owner=? AND fence=?",(now(self.clock),command_id,worker,fence))

    def append_message(self, a, conversation_id, text, sender_kind='staff'):
        check_text(text,4000)
        if sender_kind not in ('customer','staff','ai','system'): raise DeskError('VALIDATION_ERROR','无效发送者',422)
        with self.tx() as db:
            c=db.execute('SELECT * FROM conversations WHERE tenant_id=? AND conversation_id=?',(a['tenant_id'],conversation_id)).fetchone()
            if not c: raise DeskError('NOT_FOUND','会话不存在',404)
            if sender_kind=='customer' and (a['user_id']!=c['customer_id'] or a['role']!='customer'): raise DeskError('NOT_FOUND','会话不可见',404)
            if sender_kind=='staff' and c['mode']!='human': raise DeskError('STATE_CONFLICT','坐席尚未接管',409)
            if sender_kind=='staff':
                t=db.execute('SELECT owner_id FROM tickets WHERE ticket_id=?',(c['ticket_id'],)).fetchone()
                if a['role']!='agent' or not t or t['owner_id']!=a['user_id']: raise DeskError('FORBIDDEN','须接管后才能回复',403)
            lid=db.execute('SELECT fence FROM delivery_leases WHERE conversation_id=?',(conversation_id,)).fetchone()
            fence=lid['fence'] if lid else 0
            at=now(self.clock); id='m_'+uuid.uuid4().hex
            if sender_kind=='ai' and a['role'] not in ('agent','supervisor'): raise DeskError('FORBIDDEN','AI 仅可由受信服务发送',403)
            status='pending' if sender_kind in ('ai','staff') else 'sent'
            db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)',(id,a['tenant_id'],conversation_id,sender_kind,a['user_id'],text.strip(),status,c['version'] if sender_kind=='ai' else fence,at,at if status=='sent' else None))
            if sender_kind=='ai':
                # Only the current generation may dispatch. Rechecking under the transaction prevents stale sends.
                self.enqueue(db,a['tenant_id'],'ACTION_SEND','DELIVER:'+id,{'message_id':id,'conversation_id':conversation_id,'generation':c['version'],'fence':fence})
            else:
                self.enqueue(db,a['tenant_id'],'ACTION_SEND','DELIVER:'+id,{'message_id':id,'conversation_id':conversation_id,'fence':fence})
            return {'message_id':id,'status':status}
    def create_task(self, a, body, key):
        """Authenticated adapter for POST /api/chat; identity is supplied, never parsed from body."""
        if a['role'] != 'customer': raise DeskError('FORBIDDEN','仅客户可创建任务',403)
        if not isinstance(body,dict) or set(body)-{'message','conversation_id','parent_task_id'}: raise DeskError('VALIDATION_ERROR','任务字段不合法',422)
        check_text(body.get('message'), 4000)
        cid, pid = body.get('conversation_id'), body.get('parent_task_id')
        if pid is not None and not isinstance(pid,str): raise DeskError('VALIDATION_ERROR','父任务编号无效',422)
        if cid is not None and not isinstance(cid,str): raise DeskError('VALIDATION_ERROR','会话编号无效',422)
        requested = cid or 'new'
        normalized = {'message':body['message'],'conversation_id':cid,'parent_task_id':pid}
        def apply(db):
            actual = requested if cid else 'cv_'+uuid.uuid4().hex
            with self.tx(db):
                cp = db.execute('SELECT * FROM conversations WHERE tenant_id=? AND conversation_id=?',(a['tenant_id'],actual)).fetchone()
                if cp:
                    if cp['customer_id'] != a['user_id'] or cp['mode']=='closed': raise DeskError('STATE_CONFLICT','不能向此会话发起新任务',409)
                    if pid:
                        previous = db.execute('SELECT * FROM tasks WHERE tenant_id=? AND task_id=?',(a['tenant_id'],pid)).fetchone()
                        if not previous or previous['user_id']!=a['user_id'] or previous['conversation_id']!=requested or previous['status']!='completed' or previous['resolution']!='needs_info': raise DeskError('STATE_CONFLICT','父任务不适用',409)
                    if cp['mode']!='ai': raise DeskError('STATE_CONFLICT','请在原人工工单中处理续问',409)
                elif pid: raise DeskError('NOT_FOUND','父任务不可见',404)
                tid, thread = 't_'+uuid.uuid4().hex,'th_'+uuid.uuid4().hex
                trace = 'tr_'+uuid.uuid4().hex; at=now(self.clock)
                if not cp:
                    db.execute('INSERT INTO conversations(conversation_id,tenant_id,customer_id,task_id,mode,version,updated_at) VALUES(?,?,?,?,?,?,?)',(actual,a['tenant_id'],a['user_id'],tid,'ai',1,at))
                    sid='cv_'+uuid.uuid4().hex; sequence=0
                else:
                    old_task = db.execute('SELECT status,last_seq FROM tasks WHERE task_id=?',(cp['task_id'],)).fetchone()
                    if old_task['status'] not in TERMINAL: raise DeskError('STATE_CONFLICT','已有未结束任务',409)
                    if cp['mode']!='ai': raise DeskError('STATE_CONFLICT','请在原人工工单中处理续问',409)
                    sid='rv_'+uuid.uuid4().hex; sequence=old_task['last_seq']
                    db.execute('UPDATE conversations SET version=version+1,updated_at=? WHERE conversation_id=?',(at,actual))
                db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)',(sid,a['tenant_id'],actual,'customer',a['user_id'],body['message'],'sent',0,at,at))
                db.execute('INSERT INTO tasks(task_id,tenant_id,conversation_id,user_id,parent_task_id,thread_id,status,version,last_seq,graph_version,trace_id,intent,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(tid,a['tenant_id'],actual,a['user_id'],pid,thread,'queued',1,sequence,'cs-v1',trace,'pending',at,at))
                db.execute('INSERT INTO checkpoint_threads(thread_id,tenant_id,task_id,graph_version,updated_at) VALUES(?,?,?,?,?)',(thread,a['tenant_id'],tid,'cs-v1',at))
                self.enqueue(db,a['tenant_id'],'START','START:'+tid,{'task_id':tid,'thread_id':thread,'graph_version':'cs-v1','user_message_id':sid})
                db.execute("UPDATE tasks SET status='queued' WHERE task_id=?",(tid,))
                return {'task_id':tid,'conversation_id':actual,'status':'queued','trace_id':trace}
        return self.run_command(a,key=key,operation='chat.create',resource=requested,body=normalized,handler=apply,status=202)

    def handoff(self, a, conversation_id, body, key):
        if not isinstance(body,dict) or set(body)!={'task_id','version','reason'}: raise DeskError('VALIDATION_ERROR','转接字段不合法',422)
        check_text(body.get('task_id'),128)
        if body.get('reason') not in ('operator_requested','customer_requested','evidence_insufficient'): raise DeskError('VALIDATION_ERROR','转接原因不合法',422)
        def apply(db):
                c=self._chat(db,a,conversation_id,body['task_id'],body['version'],None)
                if c['mode'] != 'ai': raise DeskError('STATE_CONFLICT','会话已在人工流程或已结束',409)
                if c['version'] != body['version']: raise DeskError('VERSION_CONFLICT','版本已变化',409)
                at=now(self.clock); ticket=c['ticket_id']
                if not ticket:
                    ticket='tk_'+uuid.uuid4().hex
                    category=db.execute('SELECT intent FROM tasks WHERE task_id=?',(c['task_id'],)).fetchone()['intent'] or 'general'
                    db.execute('INSERT INTO tickets(ticket_id,tenant_id,conversation_id,task_id,category,status,version,reason,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(ticket,a['tenant_id'],c['conversation_id'],c['task_id'],category,'open',1,body['reason'],at,at))
                db.execute("UPDATE conversations SET mode='wait',ticket_id=?,version=version+1,updated_at=? WHERE tenant_id=? AND conversation_id=? AND version=? AND mode='ai'",(ticket,at,a['tenant_id'],conversation_id,body['version']))
                fence=db.execute('UPDATE delivery_leases SET fence=fence+1,updated_at=? WHERE conversation_id=?',(at,conversation_id)).rowcount
                if not fence: db.execute('INSERT INTO delivery_leases VALUES(?,?,?)',(conversation_id,1,at))
                db.execute("UPDATE messages SET status='cancelled' WHERE tenant_id=? AND conversation_id=? AND sender_kind='ai' AND status='pending'",(a['tenant_id'],conversation_id))
                act=db.execute('SELECT action_id,status FROM action_requests WHERE task_id=?',(c['task_id'],)).fetchone()
                if act and act['status'] in ('prepared','sending','unknown'): raise DeskError('STATE_CONFLICT','存在未决业务动作，先核实结果',409)
                self._task_progress(db,a,c,body['version']+1,ticket)
                self.enqueue(db,a['tenant_id'],'CONFIRM_HANDOFF','HANDOFF:'+ticket,{'ticket_id':ticket,'task_id':c['task_id'],'version':body['version']+1})
                return {'conversation_id':conversation_id,'task_id':c['task_id'],'mode':'wait','version':body['version']+1,'ticket_id':ticket,'trace_id':'tr_'+uuid.uuid4().hex}
        return self.run_command(a,key=key,operation='handoff.request',resource=conversation_id,body=body,handler=apply)

    def claim_ticket(self,a,ticket_id,body,key):
        if not isinstance(body,dict) or set(body)!={'version'} or type(body['version']) is not int: raise DeskError('VALIDATION_ERROR','须指定版本',422)
        def apply(db):
                t=db.execute('SELECT * FROM tickets WHERE tenant_id=? AND ticket_id=?',(a['tenant_id'],ticket_id)).fetchone()
                if a['role']!='agent' or not t or ('*' not in a['data_scope'] and t['category'] not in a['data_scope']): raise DeskError('NOT_FOUND','没有领取此工单的权限',404)
                if t['owner_id'] and t['owner_id']!=a['user_id']: raise DeskError('STATE_CONFLICT','已被其他坐席认领',409)
                if t['status']!='open': raise DeskError('STATE_CONFLICT','已被领取或已结案',409)
                c=self._chat(db,a,t['conversation_id'],t['task_id'],body['version'],None)
                if a['role']=='agent' and c['mode']!='wait': raise DeskError('STATE_CONFLICT','会话已不再等待接管',409)
                at=now(self.clock)
                if c['version']!=body['version']: raise DeskError('VERSION_CONFLICT','版本已变化',409)
                updated=db.execute("UPDATE tickets SET owner_id=?,status='in_progress',version=version+1,updated_at=? WHERE tenant_id=? AND ticket_id=? AND status='open'",(a['user_id'],at,a['tenant_id'],ticket_id)).rowcount
                if not updated: raise DeskError('STATE_CONFLICT','已被领取',409)
                changed=db.execute("UPDATE conversations SET mode='human',version=version+1,updated_at=? WHERE tenant_id=? AND conversation_id=? AND version=? AND mode='wait'",(at,a['tenant_id'],c['conversation_id'],body['version'])).rowcount
                if changed!=1: raise DeskError('STATE_CONFLICT','会话状态已变化，无法接管',409)
                return {'conversation_id':c['conversation_id'],'task_id':c['task_id'],'mode':'human','version':body['version']+1,'ticket_id':ticket_id,'trace_id':'tr_'+uuid.uuid4().hex}
        return self.run_command(a,key=key,operation='ticket.claim',resource=ticket_id,body=body,handler=apply)

    def routing(self,a,conversation_id):
        with self.connect() as db:
            row=db.execute('SELECT * FROM conversations WHERE tenant_id=? AND conversation_id=?',(a['tenant_id'],conversation_id)).fetchone()
            if not row: raise DeskError('NOT_FOUND','会话不存在或无权访问',404)
            if a['role']=='customer' and row['customer_id']!=a['user_id']: raise DeskError('NOT_FOUND','会话不存在或无权访问',404)
            if a['role']=='agent':
                if not row['ticket_id']: raise DeskError('NOT_FOUND','会话尚未转人工',404)
                t=db.execute('SELECT * FROM tickets WHERE tenant_id=? AND ticket_id=?',(a['tenant_id'],row['ticket_id'])).fetchone()
                if not t or (t['owner_id']!=a['user_id'] and not (t['owner_id'] is None and t['category'] in a['data_scope'])): raise DeskError('NOT_FOUND','会话不存在或无权访问',404)
            return {'conversation_id':row['conversation_id'],'task_id':row['task_id'],'mode':row['mode'],'version':row['version'],'ticket_id':row['ticket_id'],'trace_id':'db-local'}
