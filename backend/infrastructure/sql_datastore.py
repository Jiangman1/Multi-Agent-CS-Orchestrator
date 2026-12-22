"""SQLite adapter and durable external-command executor; DB-bound I/O stays off HTTP event loops."""
from __future__ import annotations

import asyncio
from contextlib import closing
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sqlite3
import uuid

from database.store import Store, TERMINAL, DeskError, actor as store_actor
from backend.domain.errors import DomainError
from backend.domain.models import Actor, ChatInput, ClaimInput, DecisionInput, HandoffInput, WithdrawInput

UTC = timezone.utc

def stamp(dt=None): return (dt or datetime.now(UTC)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')

def encode(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'))

def error(exc: DomainError | sqlite3.Error):
    if isinstance(exc,DomainError): return exc
    if isinstance(exc,sqlite3.OperationalError) and ('locked' in str(exc).lower() or 'busy' in str(exc).lower()):
        return DomainError('STORAGE_BUSY','业务数据繁忙，请稍后重试',503,True)
    if isinstance(exc,sqlite3.Error): return DomainError('STORAGE_UNAVAILABLE','暂无法访问业务数据',503,True)
    raise exc


@dataclass(frozen=True, slots=True)
class RuleOrchestrator:
    """Safe read-only default. FAQ answers are illustrative and make no refund/ETA promise."""
    async def run(self, task):
        text=task.get('message') or ''
        read_only=any(x in text for x in ('退款','退货','物流','订单','保修'))
        if not read_only:
            answer='已收到您的消息。请在订单详情核对业务说明；如需进一步核查，可转接人工客服。'
            resolution='answered'
        elif any(x in text for x in ('退款','退货')):
            answer='退款申请提交后等待审核；是否通过及到账时间，以业务系统与支付渠道回执为准。'
            resolution='partial'
        else:
            answer='已收到您的光顾咨询。请核对商品详情与保修凭证；如需具体核实，请转人工客服。'
            resolution='answered'
        return {'status':'completed','resolution':resolution,'answer':answer,'evidence':[]}
    async def resume(self, task, decision): raise DomainError('ENGINE_NOT_CONFIGURED','未配置持久化图执行器',503)
    async def aclose(self): return None


from backend.domain.actions import UnavailableActionPort as DisabledActionPort


def build_default_orchestrator(path):
    """Compose the read-only Agent orchestrator with local SQLite read adapters.

    Fallback to RuleOrchestrator only when adapters cannot be built; the Agent layer never gets ActionPort.
    """
    from backend.domain.agents import AgentRegistry, OrderAgent, LogisticsAgent, KnowledgeAgent, RiskAgent
    from backend.domain.orchestrator import AgentOrchestrator
    from backend.infrastructure.agent_adapters import LocalReadAdapters, evaluate_risk_rules
    adapters=LocalReadAdapters(path)
    registry=AgentRegistry()
    registry.register(OrderAgent(adapters))
    registry.register(LogisticsAgent(adapters))
    registry.register(KnowledgeAgent(adapters))
    registry.register(RiskAgent(evaluate_risk_rules))
    return AgentOrchestrator(registry)


class SqlRepository:
    def __init__(self, path, clock=None, *, actions=None, orchestrator=None):
        self.path=Path(path).resolve()
        self.store=Store(self.path,clock=clock)
        self.actions=actions or DisabledActionPort()
        self.orchestrator=orchestrator if orchestrator is not None else build_default_orchestrator(self.path)
        self._initialize()

    def _schema(self):
        with closing(self.store.connect()) as db:
            return db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='approvals'").fetchone()

    def _initialize(self):
        self.store.migrate()
        # Persists only generic job envelopes, no raw prompt, credentials or provider address.
        db=self.store.connect()
        try:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE IF NOT EXISTS backend_backup_ver (version INTEGER NOT NULL)')
            if not db.execute('SELECT 1 FROM backend_backup_ver').fetchone(): db.execute('INSERT INTO backend_backup_ver VALUES(1)')
            db.execute("CREATE TABLE IF NOT EXISTS backend_jobs (command_id TEXT PRIMARY KEY REFERENCES outbox(command_id), payload_json TEXT NOT NULL CHECK(json_valid(payload_json)), last_error TEXT, updated_at TEXT NOT NULL)")
        finally: db.close()

    async def _io(self, fn):
        try: return await asyncio.to_thread(fn)
        except (DomainError,sqlite3.Error) as exc: raise error(exc) from exc

    @staticmethod
    def _actor(a: Actor):
        return store_actor(a.user_id,a.tenant_id,role=a.role,department=a.department,data_scope=a.data_scope) | {'max_approval_minor':a.max_approval_minor}

    async def ready(self):
        def ping():
            db=self.store.connect()
            try:
                return db.execute('SELECT 1').fetchone()[0]==1 and db.execute('SELECT count(*) FROM _migrations').fetchone()[0]>0
            finally: db.close()
        try: return await self._io(ping)
        except (DomainError, sqlite3.Error): return False

    def _accept_task(self,a,body,key):
        with closing(self.store.connect()) as db:
            if not db.execute('SELECT 1 FROM tenants WHERE tenant_id=?',(a.tenant_id,)).fetchone():
                raise DomainError('UNAUTHENTICATED','登录态中的租户未授权',401)
        return self.store.create_task(self._actor(a),body,key)

    @staticmethod
    def _canonical_body(operation, body):
        # Mirror database.store.Store.create_task: chat.create hashes a normalized body, not the raw wire body.
        if operation=='chat.create' and isinstance(body,dict):
            return {'message':body.get('message'),'conversation_id':body.get('conversation_id'),'parent_task_id':body.get('parent_task_id')}
        return body

    def _replayed(self,a,operation,resource,body,key):
        with self.store.connect() as db:
            from database.store import digest
            row=db.execute('SELECT request_hash,response_json FROM request_keys WHERE tenant_id=? AND actor_id=? AND operation=? AND resource_id=? AND key=?',(a.tenant_id,a.user_id,operation,resource,key)).fetchone()
            if not row: return False,None
            return row['request_hash']==digest(self._canonical_body(operation,body)), json.loads(row['response_json'])

    async def accept_task(self, a: Actor, body: dict, key: str):
        resource=body.get('conversation_id') or 'new'
        normalized=self._canonical_body('chat.create',body)
        # Replay detection must hash the same canonical body the store persisted, so hand the store the raw body
        # for its own validation while giving _command the canonical form for the hash comparison.
        result=await self._command('chat.create',a,resource,normalized,key,lambda:self._accept_task(a,body,key))
        return result

    def _task_scope(self, db, a, task_id):
        if a.role not in ('agent','supervisor','customer'): raise DomainError('FORBIDDEN','无任务读取权限',403)
        row=db.execute('SELECT * FROM tasks WHERE tenant_id=? AND task_id=?',(a.tenant_id,task_id)).fetchone()
        if not row: raise DomainError('NOT_FOUND','任务不存在或不在可见范围',404)
        if a.role=='customer':
            if row['user_id']!=a.user_id: raise DomainError('NOT_FOUND','任务不存在或不在可见范围',404)
        elif a.role=='agent' and '*' not in a.data_scope:
            conversation=db.execute('SELECT ticket_id FROM conversations WHERE tenant_id=? AND conversation_id=?',(a.tenant_id,row['conversation_id'])).fetchone()
            if not conversation or not conversation['ticket_id']: raise DomainError('NOT_FOUND','任务不存在或不在可见范围',404)
            ticket=db.execute('SELECT owner_id,category FROM tickets WHERE tenant_id=? AND ticket_id=?',(a.tenant_id,conversation['ticket_id'])).fetchone()
            if not ticket or not (ticket['owner_id']==a.user_id or (ticket['owner_id'] is None and ticket['category'] in a.data_scope)):
                raise DomainError('NOT_FOUND','任务不存在或不在可见范围',404)
        return row

    def _serialize_task(self, db, row):
        evidence=json.loads(row['evidence_json'] or '[]')
        result={'task_id':row['task_id'],'conversation_id':row['conversation_id'],'status':row['status'],
                'resolution':row['resolution'],'last_event_id':row['last_seq'],'evidence':evidence}
        for field in ('answer','approval_id','failure_code'):
            if row[field] is not None: result[field]=row[field]
        if row['status']=='awaiting_approval' and result.get('approval_id'): result['approval']=self._approval_dto(db,db.execute('SELECT * FROM approvals WHERE tenant_id=? AND approval_id=?',(row['tenant_id'],row['approval_id'])).fetchone())
        if row['status']=='handed_off':
            t=db.execute('SELECT ticket_id FROM conversations WHERE tenant_id=? AND conversation_id=?',(row['tenant_id'],row['conversation_id'])).fetchone()
            if t and t['ticket_id']: result['ticket_id']=t['ticket_id']
        latest_runs={}
        for r in db.execute('SELECT step_id,agent_name,status,plan_version,attempt FROM agent_runs WHERE tenant_id=? AND task_id=? ORDER BY plan_version DESC, attempt DESC',(row['tenant_id'],row['task_id'])):
            if r['step_id'] not in latest_runs and r['agent_name'] in ('order','logistics','knowledge','risk'):
                latest_runs[r['step_id']]={'step_id':r['step_id'],'branch':r['agent_name'],'status':r['status']}
        result['branches']=list(latest_runs.values())
        return result

    # Public-facing step status projection. Internal attempts/conflicts stay in agent_runs diagnostics.
    def _project_agent_events(self, db, a, tid, t, result):
        branches=result.get('branches') or []
        if not isinstance(branches,list) or not branches: return
        for item in branches:
            step_id=str(item.get('step_id') or '')
            branch=str(item.get('branch') or '')
            if not step_id or branch not in ('order','logistics','knowledge','risk'): continue
            status=str(item.get('status') or '')
            if status not in ('queued','running','ok','no_result','retryable_error','fatal_error','partial'): continue
            plan_version=int(item.get('plan_version') or 1)
            attempt=int(item.get('attempt') or 1)
            db.execute('INSERT OR IGNORE INTO agent_runs(run_id,tenant_id,task_id,plan_version,step_id,attempt,agent_name,status,error_code,latency_ms,result_digest) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                       ('run_'+uuid.uuid4().hex,t['tenant_id'],tid,plan_version,step_id,attempt,branch,status,item.get('error_code'),item.get('latency_ms'),item.get('result_digest')))
        if t['status'] in ('queued','running'):
            # Public plan event uses the OpenAPI StepView projection only (no internal graph state or prompts).
            steps=[{'step_id':str(i.get('step_id')),'branch':str(i.get('branch')),'status':str(i.get('status') or 'queued')} for i in branches if i.get('step_id') and i.get('branch') in ('order','logistics','knowledge','risk')]
            if steps: self.store.append_event(db,a,tid,'plan',{'steps':steps})
            for item in branches:
                if item.get('step_id') and item.get('branch') in ('order','logistics','knowledge','risk'):
                    self.store.append_event(db,a,tid,'agent_done',{'step_id':str(item['step_id']),'branch':item['branch'],'status':str(item.get('status') or 'ok'),'plan_version':int(item.get('plan_version') or 1),'attempt':int(item.get('attempt') or 1)})

    def _get_task(self, a, task_id):
        db=self.store.connect()
        try:
            result=self._serialize_task(db,self._task_scope(db,a,task_id))
            return result,result['last_event_id']
        finally: db.close()

    async def get_task(self, a, task_id): return await self._io(lambda:self._get_task(a,task_id))

    def _events(self, a, task_id, cursor):
        db=self.store.connect()
        try:
            row=self._task_scope(db,a,task_id)
            if cursor>row['last_seq']: raise DomainError('CURSOR_AHEAD','游标超前，请先读取快照',409)
            rows=db.execute('SELECT seq,type,payload_json,ts,stage FROM task_events WHERE tenant_id=? AND task_id=? AND seq>? ORDER BY seq LIMIT 200',(a.tenant_id,task_id,cursor)).fetchall()
            events=[]
            for item in rows:
                # SSE `data` is the full schema_version 1.0 TaskEvent.
                payload=json.loads(item['payload_json'])
                events.append({'id':item['seq'],'event':item['type'],'data':encode({'schema_version':'1.0','task_id':task_id,'seq':item['seq'],'ts':item['ts'],'stage':item['stage'],'payload':payload})})
            more=bool(rows and rows[-1]['seq']<row['last_seq'])
            return events,more
        finally: db.close()

    async def read_events(self, a, task_id, cursor): return await self._io(lambda:self._events(a,task_id,cursor))

    @staticmethod
    def _approval_dto(db, a):
        return {'approval_id':a['approval_id'],'task_id':a['task_id'],'status':a['status'],'version':a['version'],
                'action':json.loads(a['action_snapshot']),'risk_reason':a['risk_reason'],'applicant_ref':a['applicant_id'],
                'reviewer_ref':a['reviewer_id'],'comment':a['comment'],'decided_at':a['decision_at'],'expires_at':a['expires_at'],
                'snapshot_hash':a['snapshot_hash'],'evidence':[dict(r) for r in db.execute('SELECT evidence_id,doc_version,chunk_id,source,effective_at,expires_at FROM approval_evidence WHERE tenant_id=? AND approval_id=? ORDER BY ordinal',(a['tenant_id'],a['approval_id']))]}

    def _approval(self, a: Actor, approval_id):
        db=self.store.connect()
        try:
            ap=db.execute('SELECT * FROM approvals WHERE tenant_id=? AND approval_id=?',(a.tenant_id,approval_id)).fetchone()
            if not ap or ap['status']=='draft': raise DomainError('NOT_FOUND','审批单不可见',404)
            if a.role not in ('agent','supervisor','customer'): raise DomainError('NOT_FOUND','审批单不可见',404)
            if a.role=='customer' and ap['applicant_id']!=a.user_id: raise DomainError('NOT_FOUND','审批单不可见',404)
            if a.role=='agent' and ap['applicant_id']!=a.user_id: raise DomainError('NOT_FOUND','审批单不可见',404)
            if a.role=='supervisor':
                order_id=json.loads(ap['action_snapshot']).get('order_id')
                order=db.execute('SELECT customer_id,department_scope FROM local_orders WHERE tenant_id=? AND order_id=?',(a.tenant_id,order_id)).fetchone()
                if order and '*' not in a.data_scope and a.department not in order['department_scope'].split(','):
                    raise DomainError('FORBIDDEN','超出资源授权范围',403)
            return self._approval_dto(db,ap)
        finally: db.close()

    async def approval(self, a, approval_id): return await self._io(lambda:self._approval(a,approval_id))

    def _approvals(self, a: Actor, *, status, limit: int, cursor):
        if a.role not in ('agent','supervisor'): raise DomainError('FORBIDDEN','没有审批工作台权限',403)
        if status is not None and status not in ('pending','approved','rejected','expired','withdrawn'): raise DomainError('VALIDATION_ERROR','无效状态筛选',422)
        limit=max(1,min(100,int(limit)))
        db=self.store.connect()
        try:
            allowed=None
            if a.role=='supervisor' and '*' not in a.data_scope:
                allowed=[]
                for ap in db.execute("SELECT approval_id,action_snapshot FROM approvals WHERE tenant_id=? AND status<>'draft'",(a.tenant_id,)):
                    order_id=json.loads(ap['action_snapshot']).get('order_id')
                    row=db.execute('SELECT department_scope FROM local_orders WHERE tenant_id=? AND order_id=?',(a.tenant_id,order_id)).fetchone()
                    if row and a.department in row['department_scope'].split(','): allowed.append(ap['approval_id'])
            sql='SELECT * FROM approvals'
            args=[]
            if allowed is not None: sql+=' WHERE approval_id IN (SELECT value FROM json_each(?))'; args.append(encode(allowed))
            sql+=' ORDER BY created_at DESC, approval_id DESC'; rows=list(db.execute(sql,args).fetchall())
            if cursor:
                try: created,ident=self._decode_cursor(cursor,'approvals',a,status)
                except (ValueError,TypeError,KeyError): raise DomainError('VALIDATION_ERROR','无效游标',422)
            else: created=None
            selected=[]
            for raw in rows:
                row=raw
                if row['tenant_id']!=a.tenant_id or row['status']=='draft': continue
                if a.role=='agent' and row['applicant_id']!=a.user_id: continue
                if status and row['status']!=status: continue
                if cursor and not (row['created_at']<created or (row['created_at']==created and row['approval_id']<ident)): continue
                selected.append(row)
            visible=selected[:limit]
            result=[self._approval_dto(db,r) for r in visible]
            result_cursor=None
            if len(selected)>limit:
                try: result_cursor=self._encode_cursor('approvals',a,status,visible[-1])
                except (KeyError,ValueError,TypeError): raise DomainError('VALIDATION_ERROR','审批游标生成失败',422)
            return {'items':result,'next_cursor':result_cursor}
        finally: db.close()

    async def approvals(self, a: Actor, **kwargs): return await self._io(lambda:self._approvals(a,**kwargs))

    @staticmethod
    def _encode_cursor(kind, actor, status, row):
        import base64
        return base64.urlsafe_b64encode(encode({'v':1,'kind':kind,'tenant':actor.tenant_id,'actor':actor.user_id,'role':actor.role,'status':status,'ts':row['created_at'],'id':row['approval_id']}).encode()).decode().rstrip('=')

    @staticmethod
    def _decode_cursor(cursor, kind, actor, status):
        import base64
        raw=base64.urlsafe_b64decode(cursor+'='*((-len(cursor))%4))
        c=json.loads(raw)
        if c.get('v')!=1 or c.get('kind')!=kind or c.get('tenant')!=actor.tenant_id or c.get('actor')!=actor.user_id or c.get('role')!=actor.role or c.get('status')!=status:
            raise DomainError('VALIDATION_ERROR','游标与当前身份或筛选条件不匹配',422)
        return c['ts'],c['id']

    async def _command(self, operation, a, resource, body, key, call):
        def execute():
            matched,cached=self._replayed(a,operation,resource,body,key)
            if operation=='approval.decide' and isinstance(cached,dict):
                # Contract: authenticated same-key retry replays the first receipt regardless of mutable version.
                with closing(self.store.connect()) as db:
                    ap=db.execute('SELECT applicant_id FROM approvals WHERE tenant_id=? AND approval_id=?',(a.tenant_id,resource)).fetchone()
                if a.role!='supervisor' or (ap and ap['applicant_id']==a.user_id):
                    # Preserve authorization checks for already returned privileged receipts.
                    raise DomainError('FORBIDDEN','缺少审批权限或不能自审',403)
                return cached | {'_replayed':True}
            result=call()
            if not isinstance(result,dict): return result
            return {**result,'_replayed':matched}
        return await self._io(execute)

    async def decide(self, a: Actor, approval_id: str, body: dict, key: str):
        return await self._command('approval.decide',a,approval_id,body,key,lambda:self.store.decide(self._actor(a),approval_id,body,key))

    async def withdraw(self, a: Actor, approval_id: str, body: dict, key: str):
        return await self._command('approval.withdraw',a,approval_id,body,key,lambda:self.store.withdraw(self._actor(a),approval_id,body,key))

    async def request_handoff(self, a: Actor, conversation_id: str, body: dict, key: str):
        return await self._command('handoff.request',a,conversation_id,body,key,lambda:self.store.handoff(self._actor(a),conversation_id,body,key))

    async def routing(self, a: Actor, conversation_id: str):
        return await self._io(lambda:self.store.routing(self._actor(a),conversation_id))

    def _ticket(self, a: Actor, ticket_id: str):
        db=self.store.connect()
        try:
            t=db.execute('SELECT t.*,c.mode,c.customer_id,o.department_scope FROM tickets t JOIN conversations c USING(tenant_id,conversation_id) LEFT JOIN local_orders o ON o.tenant_id=t.tenant_id AND o.order_id=(SELECT action_snapshot->>\'$.order_id\' FROM approvals WHERE task_id=t.task_id ORDER BY created_at LIMIT 1) WHERE t.tenant_id=? AND t.ticket_id=?',(a.tenant_id,ticket_id)).fetchone()
            if not t: raise DomainError('NOT_FOUND','工单不可见',404)
            if a.role=='customer' and t['customer_id']!=a.user_id: raise DomainError('NOT_FOUND','工单不可见',404)
            if a.role=='agent' and t['owner_id']!=a.user_id and not (t['owner_id'] is None and ('*' in a.data_scope or t['category'] in a.data_scope)): raise DomainError('NOT_FOUND','工单不可见',404)
            if a.role=='agent' and t['owner_id'] is None and ('*' not in a.data_scope and t['category'] not in a.data_scope): raise DomainError('NOT_FOUND','工单不可见',404)
            if a.role=='supervisor' and t['department_scope'] and '*' not in a.data_scope and a.department not in t['department_scope'].split(','): raise DomainError('FORBIDDEN','超出工单范围',403)
            return {'ticket_id':t['ticket_id'],'task_id':t['task_id'],'status':t['status'],'category':t['category'],'owner_ref':t['owner_id'],'conversation_id':t['conversation_id']}
        finally: db.close()

    async def ticket(self, a: Actor, ticket_id: str): return await self._io(lambda:self._ticket(a,ticket_id))

    async def claim(self, a: Actor, ticket_id: str, body: dict, key: str):
        return await self._command('ticket.claim',a,ticket_id,body,key,lambda:self.store.claim_ticket(self._actor(a),ticket_id,body,key))

    # Worker envelope builds are deliberately separated from long external IO.
    def _claim_command(self, worker, lease_seconds):
        try:
            return self._claim_command_internal(worker,lease_seconds)
        except (DomainError,sqlite3.Error):
            return None

    def _claim_command_internal(self, worker, lease_seconds):
        db=self.store.connect()
        try:
            now_dt=datetime.now(UTC); now_s=stamp(now_dt)
            db.execute('BEGIN IMMEDIATE')
            # Only claim command kinds this worker executes; non-worker kinds (e.g. handoff notifications) must not block the queue head.
            row=db.execute("SELECT command_id,kind,fence,tenant_id FROM outbox WHERE ((status='pending' AND available_at<=?) OR (status='leased' AND lease_until<=?)) AND kind IN ('START','ACTION_SEND','RESUME') ORDER BY created_at,command_id LIMIT 1",(now_s,now_s)).fetchone()
            if not row:
                db.execute('COMMIT'); return None
            fence=row['fence']+1
            changed=db.execute("UPDATE outbox SET status='leased',lease_owner=?,lease_until=?,fence=?,attempt=attempt+1,updated_at=? WHERE command_id=? AND fence=? AND ((status='pending' AND available_at<=?) OR (status='leased' AND lease_until<=?))",(worker,stamp(now_dt+timedelta(seconds=lease_seconds)),fence,now_s,row['command_id'],row['fence'],now_s,now_s))
            if changed.rowcount!=1: db.execute('ROLLBACK'); return None
            payload=self._envelope(db,row)
            if payload is None:
                db.execute("UPDATE outbox SET status='quarantined',lease_owner=NULL,lease_until=NULL,updated_at=? WHERE command_id=? AND status='leased' AND fence=?",(now_s,row['command_id'],fence))
                db.execute('COMMIT'); return None
            db.execute('INSERT OR IGNORE INTO backend_jobs(command_id,payload_json,updated_at) VALUES(?,?,?)',(row['command_id'],encode(payload),now_s))
            db.execute('COMMIT')
            return dict(row,kind=row['kind'],fence=fence,lease_owner=worker,payload=payload)
        except BaseException:
            if db.in_transaction: db.execute('ROLLBACK')
            raise
        finally: db.close()

    def _envelope(self,db,row):
        old_job=db.execute('SELECT payload_json FROM backend_jobs WHERE command_id=?',(row['command_id'],)).fetchone()
        if old_job: return json.loads(old_job['payload_json'])
        if row['kind']=='START':
            raw=db.execute('SELECT payload_json FROM outbox WHERE command_id=?',(row['command_id'],)).fetchone()
            try: command_payload=json.loads(raw['payload_json'])
            except (KeyError,ValueError,TypeError): return None
            if not isinstance(command_payload,dict): return None
            t=db.execute("SELECT t.*,c.customer_id,c.mode,m.text AS message FROM tasks t JOIN conversations c USING(tenant_id,conversation_id) JOIN messages m ON m.tenant_id=t.tenant_id AND m.conversation_id=t.conversation_id WHERE t.tenant_id=? AND t.task_id=? AND m.message_id=? AND m.sender_kind='customer'",(row['tenant_id'],command_payload.get('task_id'),command_payload.get('user_message_id'))).fetchone() if isinstance(command_payload.get('task_id'),str) and isinstance(command_payload.get('user_message_id'),str) else None
            if not t or t['status'] not in ('queued','running'):
                return None
            return {'task':dict(t)}
        if row['kind']=='ACTION_SEND':
            from_outbox=json.loads(db.execute('SELECT payload_json FROM outbox WHERE command_id=?',(row['command_id'],)).fetchone()['payload_json'])
            from_outbox['dedup_key']=db.execute('SELECT dedup_key FROM outbox WHERE command_id=?',(row['command_id'],)).fetchone()['dedup_key']
            return {'send':from_outbox}
        if row['kind']=='RESUME':
            old=db.execute('SELECT payload_json FROM outbox WHERE command_id=?',(row['command_id'],)).fetchone()
            resume=json.loads(old['payload_json']) if old else None
            if not isinstance(resume,dict) or not isinstance(resume.get('approval_id'),str): return None
            act=db.execute("SELECT a.action_id,a.business_key,a.snapshot_hash,a.status AS action_status,ap.status AS approval_status,t.task_id,t.thread_id,t.graph_version,cp.interrupt_id FROM action_requests a JOIN approvals ap ON ap.approval_id=a.approval_id JOIN tasks t ON t.task_id=a.task_id JOIN checkpoint_threads cp ON cp.thread_id=t.thread_id WHERE a.approval_id=?",(resume['approval_id'],)).fetchone()
            if not act: return None
            return {'resume':dict(act,decision=resume.get('decision'),approval_id=resume['approval_id'])}
        raise DomainError('INVALID_COMMAND','未知命令',409)

    async def claim_worker_command(self, worker: str, lease_seconds: int): return await self._io(lambda:self._claim_command(worker,lease_seconds))

    def _renew_lease(self, command_id, worker, fence, lease_seconds):
        now_dt=datetime.now(UTC); now_s=stamp(now_dt)
        db=self.store.connect()
        try:
            changed=db.execute("UPDATE outbox SET lease_until=?,updated_at=?,attempt=attempt+1 WHERE command_id=? AND status='leased' AND lease_owner=? AND fence=? AND lease_until>?",(stamp(now_dt+timedelta(seconds=lease_seconds)),now_s,command_id,worker,fence,now_s))
            return changed.rowcount==1
        finally: db.close()

    async def renew_worker_command(self, command_id, worker, fence, lease_seconds): return await self._io(lambda:self._renew_lease(command_id,worker,fence,lease_seconds))

    def _prepare_action(self, command, payload, handoff_version):
        return self.store.prepare_action(command['payload']['action_id'],payload,handoff_version=handoff_version)

    def _finish_command(self, command_id, worker, fence, status):
        db=self.store.connect()
        try:
            db.execute('BEGIN IMMEDIATE')
            if status=='pending': db.execute("UPDATE outbox SET available_at=? WHERE command_id=?",(stamp(),command_id))
            retry_at=stamp(datetime.now(UTC)+timedelta(seconds=1)) if status=='pending' else None
            changed=db.execute("UPDATE outbox SET status=?,available_at=coalesce(?,available_at),lease_owner=NULL,lease_until=NULL,updated_at=? WHERE command_id=? AND status='leased' AND lease_owner=? AND fence=?",(status,retry_at,stamp(),command_id,worker,fence))
            if changed.rowcount!=1: raise DomainError('LEASE_LOST','任务租约已失效',409)
            db.execute('COMMIT')
        except BaseException:
            if db.in_transaction: db.execute('ROLLBACK')
            raise
        finally: db.close()

    async def finish_worker_command(self, command_id, worker, fence, status):
        if status not in ('done','quarantined','pending'): raise ValueError(status)
        return await self._io(lambda:self._finish_command(command_id,worker,fence,status))

    def _consume_resume(self, command_id, worker, fence, task_id, graph_version, checkpoint_ref):
        with self.store.tx() as db:
            current=db.execute("SELECT o.lease_owner,o.lease_until,o.fence,o.status,t.thread_id,t.graph_version,t.status AS task_status,cp.interrupt_id FROM outbox o JOIN backend_jobs j USING(command_id) JOIN tasks t ON t.task_id=? JOIN checkpoint_threads cp ON cp.thread_id=t.thread_id WHERE o.command_id=?",(task_id,command_id)).fetchone()
            if not current or current['status']!='leased' or current['lease_owner']!=worker or current['fence']!=fence or current['lease_until']<=stamp():
                raise DomainError('LEASE_LOST','恢复租约失效',409)
            if current['graph_version']!=graph_version or not current['interrupt_id']:
                raise DomainError('CHECKPOINT_MISMATCH','图版本或中断点不匹配',409)
            db.execute("UPDATE outbox SET status='done',lease_owner=NULL,lease_until=NULL,updated_at=? WHERE command_id=?",(stamp(),command_id))
            return current

    async def consume_resume(self,*args): return await self._io(lambda:self._consume_resume(*args))
    async def decision_still_valid(self,approval_id):
        with closing(self.store.connect()) as db:
            ap=db.execute('SELECT status,expires_at FROM approvals WHERE approval_id=?',(approval_id,)).fetchone()
            return bool(ap and ap['status']=='approved' and ap['expires_at']>stamp())
    async def dispatch_message(self,message_id): return await self._io(lambda:self.store.dispatch_delivery(message_id))

    def _advance_task(self, command, result):
        if not isinstance(result,dict) or result.get('status') not in ('completed','handed_off','failed','partial'):
            raise DomainError('INVALID_RESULT','工作流返回不符合编排端口契约',422)
        task=command.get('payload',{}).get('task',{}); tid=task.get('task_id')
        if not tid: raise DomainError('INVALID_COMMAND','任务标识缺失',409)
        db=self.store.connect()
        try:
            db.execute('BEGIN IMMEDIATE')
            t=db.execute('SELECT * FROM tasks WHERE task_id=?',(tid,)).fetchone()
            if not t: raise DomainError('NOT_FOUND','任务不存在',409)
            a=self._store_actor('worker',t['tenant_id'],role='agent',data_scope=('*',))
            # Guard updates with the original running/queued state, so stale results cannot regress terminal tasks.
            if t['status'] in ('queued','running'):
                self._project_agent_events(db,a,tid,t,result)
                status=result['status']; res=result.get('resolution')
                if status=='completed':
                    if res not in ('answered','partial','needs_info'): raise DomainError('INVALID_RESULT','只读工作流不能声明资金动作结果',422)
                    db.execute('UPDATE tasks SET answer=?,evidence_json=? WHERE task_id=?',(result.get('answer',''),encode(result.get('evidence',[])),tid))
                    self.store.append_event(db,a,tid,'done',{'status':'completed','resolution':res})
                elif status=='handed_off' or status=='partial' or res=='partial':
                    c=db.execute('SELECT * FROM conversations WHERE tenant_id=? AND conversation_id=?',(t['tenant_id'],t['conversation_id'])).fetchone()
                    ticket=c['ticket_id']
                    if c['mode']=='ai':
                        if not ticket:
                            ticket='tk_'+uuid.uuid4().hex
                            db.execute('INSERT INTO tickets(ticket_id,tenant_id,conversation_id,task_id,category,status,version,reason,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(ticket,t['tenant_id'],t['conversation_id'],tid,t['intent'] or 'general','open',1,'evidence_insufficient',stamp(),stamp()))
                        db.execute("UPDATE conversations SET mode='wait',ticket_id=?,version=version+1,updated_at=? WHERE conversation_id=? AND mode='ai'",(ticket,stamp(),c['conversation_id']))
                        db.execute("UPDATE messages SET status='cancelled' WHERE conversation_id=? AND sender_kind='ai' AND status='pending'",(c['conversation_id'],))
                    self.store.append_event(db,a,tid,'done',{'status':'handed_off','resolution':'manual_handoff'})
                    self.store.enqueue(db,t['tenant_id'],'CONFIRM_HANDOFF','HANDOFF:'+ticket,{'ticket_id':ticket,'task_id':tid,'version':t['version']+1})
                else:
                    self.store.append_event(db,a,tid,'error',{'status':'failed','code':'WORKFLOW_FAILED'})
            elif t['status']=='awaiting_approval' and result['status'] in ('handed_off','partial'):
                # 结果失败不会绕过未决审批；记录恢复失败并隔离任务。
                db.execute("UPDATE tasks SET failure_code='RECOVERY_FAILED',updated_at=? WHERE task_id=? AND status='awaiting_approval'",(stamp(),tid))
                self.store.audit(db,a,operation='workflow.isolate',resource=tid,key=command['command_id'],result='RECOVERY_FAILED')
            db.execute('COMMIT')
        except (DomainError,sqlite3.Error) as exc:
            if db.in_transaction: db.execute('ROLLBACK')
            if isinstance(exc,DomainError): raise DeskError(exc.code,str(exc),exc.status) from exc
            raise error(exc) from exc
        except BaseException:
            if db.in_transaction: db.execute('ROLLBACK')
            raise
        finally: db.close()

    async def advance_task(self, command, result):
        return await self._io(lambda:self._advance_task(command,result))

    async def expire_approvals(self): return await self._io(self.store.expire_approvals)

    def close_sync(self):
        # Release SQLite handles immediately; ports with network I/O close in async close().
        self.store.close_all()

    async def close(self):
        self.close_sync()
        for port in (self.actions,self.orchestrator):
            close=getattr(port,'aclose',None)
            if close: await close()

    @staticmethod
    def _store_actor(user,tenant,*,role,data_scope):
        return store_actor(user,tenant,role=role,data_scope=data_scope)
