"""HTTP/SSE contract with bounded body size, validated response models and uniform errors."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import logging
import re
from typing import Callable, Awaitable

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.domain.errors import DomainError
from backend.domain.models import ChatInput, ClaimInput, DecisionInput, HandoffInput, WithdrawInput
from backend.domain.ports import IdentityPort, Repository
from backend.application.gateway import Service, Worker
from backend.application.backpressure import Admission

logger=logging.getLogger('desk.http')
MAX_BODY=64*1024
ID=re.compile(r'^[A-Za-z0-9_-]{1,160}$')

class Receipt(BaseModel):
    task_id: str
    conversation_id: str
    status: str = 'queued'
    trace_id: str

class FrozenAction(BaseModel):
    model_config=ConfigDict(extra='allow')
    amount_minor: int|None=None
    currency: str|None=None
    order_id: str
    action_type: str
    impact: str
    policy_version: str

class Evidence(BaseModel):
    model_config=ConfigDict(extra='allow')
    evidence_id: str
    doc_version: str
    chunk_id: str
    source: str

class Approval(BaseModel):
    model_config=ConfigDict(extra='allow')
    approval_id: str
    task_id: str
    status: str
    version: int
    action: FrozenAction
    risk_reason: str
    applicant_ref: str
    expires_at: str
    evidence: list[Evidence]
    snapshot_hash: str

class ApprovalPage(BaseModel):
    items: list[Approval]
    next_cursor: str | None

class Branch(BaseModel):
    step_id: str
    branch: str
    status: str

class Task(BaseModel):
    model_config=ConfigDict(extra='allow')
    task_id: str
    conversation_id: str
    status: str
    resolution: str | None
    last_event_id: int = Field(ge=0)
    evidence: list[dict]
    branches: list[Branch]

class Routing(BaseModel):
    conversation_id: str
    task_id: str
    mode: str
    version: int
    ticket_id: str | None
    trace_id: str

class Ticket(BaseModel):
    model_config=ConfigDict(extra='allow')
    ticket_id: str
    task_id: str
    status: str
    category: str


async def parse_body(request: Request, schema):
    if not request.headers.get('content-type','').split(';',1)[0].strip().lower()=='application/json':
        raise DomainError('UNSUPPORTED_MEDIA_TYPE','仅支持 application/json',415)
    size=0; chunks=[]
    async for chunk in request.stream():
        size+=len(chunk)
        if size>MAX_BODY: raise DomainError('PAYLOAD_TOO_LARGE','请求体超过 64 KiB',413)
        chunks.append(chunk)
    try: return schema.model_validate_json(b''.join(chunks))
    except ValueError as exc: raise DomainError('VALIDATION_ERROR','请求字段或类型不合法',422) from exc


def create_app(*, repo: Repository, identity: IdentityPort, worker: Worker|None=None, worker_interval: float=0.25,
               admission: Admission|None=None, clock: Callable[[], str]|None=None, local_origins=()):
    """Compose independent adapters. Real auth/OIDC implementation is always required at deployment."""
    service=Service(repo,identity)
    gate=admission or Admission(32)
    log=logging.getLogger('desk.request')

    @asynccontextmanager
    async def lifespan(app):
        app.state.poller=None
        app.state.stopping=asyncio.Event()
        app.state.running=True
        if worker:
            async def loop():
                while not app.state.stopping.is_set():
                    try:
                        count=await worker.tick()
                        if count==0: await asyncio.sleep(worker_interval)
                    except asyncio.CancelledError: raise
                    except Exception:
                        logger.exception('worker.poll.failed')
                        try: await asyncio.wait_for(app.state.stopping.wait(),timeout=0.5)
                        except TimeoutError: pass
            app.state.poller=asyncio.create_task(loop(),name='durable-worker')
        try: yield
        finally:
            app.state.running=False
            app.state.stopping.set()
            if app.state.poller:
                app.state.poller.cancel()
                await asyncio.gather(app.state.poller,return_exceptions=True)
            await repo.close()

    app=FastAPI(title='电商客服多 Agent 后端',version='1.0.0',docs_url='/docs',redoc_url=None,lifespan=lifespan,openapi_url='/openapi.json')
    app.state.service,app.state.worker,app.state.repo,app.state.identity=service,worker,repo,identity

    # Optional same-origin static hosting for the customer chat page (web/chat.html + web/src/*), so the
    # browser needs no CORS origin allowlist. Disabled if the web directory is absent (API-only deployment).
    from pathlib import Path
    from fastapi.responses import FileResponse
    web_root=(Path(__file__).resolve().parents[2]/'web')
    if web_root.is_dir():
        @app.get('/chat', include_in_schema=False)
        async def customer_chat_page():
            page=web_root/'chat.html'
            if not page.is_file(): raise DomainError('NOT_FOUND','客服页面不存在',404)
            return FileResponse(page, media_type='text/html; charset=utf-8', headers={'Cache-Control':'no-cache'})
        @app.get('/web/{rel_path:path}', include_in_schema=False)
        async def customer_chat_assets(rel_path: str):
            # Only expose the assets the chat page needs (src/ styles and scripts), never arbitrary paths.
            candidate=(web_root/rel_path).resolve()
            try: candidate.relative_to((web_root/'src').resolve())
            except ValueError: raise DomainError('NOT_FOUND','资源不存在',404)
            if not candidate.is_file() or candidate.suffix not in ('.css','.js'): raise DomainError('NOT_FOUND','资源不存在',404)
            return FileResponse(candidate, headers={'Cache-Control':'no-cache'})

    @app.middleware('http')
    async def headers(request: Request, next_call):
        if request.method=='OPTIONS' and request.headers.get('origin') in local_origins and request.url.path.startswith('/api/'):
            return JSONResponse(None,204,headers={'Access-Control-Allow-Origin':request.headers['origin'],'Access-Control-Allow-Headers':'Authorization, Content-Type, Idempotency-Key, Last-Event-ID, X-Trace-Id','Access-Control-Allow-Methods':'GET, POST, OPTIONS','Vary':'Origin','Access-Control-Max-Age':'600'})
        trace=request.headers.get('X-Trace-Id') or 'tr_'+__import__('uuid').uuid4().hex
        request.state.trace=trace if ID.fullmatch(trace) else 'tr_'+__import__('uuid').uuid4().hex
        request.state.request_key=request.headers.get('Idempotency-Key')
        if request.method in ('POST','PUT','PATCH','DELETE') and request.url.path.startswith('/api/'):
            origin=request.headers.get('origin')
            # Same-origin requests (e.g. the /chat page served by this app) are never cross-origin; only deny
            # foreign origins outside the configured allowlist.
            same_origin = origin is not None and origin == (str(request.base_url).rstrip('/'))
            if origin is not None and local_origins and not same_origin and origin not in local_origins: return JSONResponse({'code':'ORIGIN_DENIED','message':'不允许的跨域来源','retryable':False,'trace_id':request.state.trace},403)
        started=__import__('time').monotonic()
        response=await next_call(request)
        response.headers['X-Trace-Id']=request.state.trace
        response.headers['X-Content-Type-Options']='nosniff'
        if request.headers.get('origin') in local_origins:
            response.headers['Access-Control-Allow-Origin']=request.headers['origin']
            response.headers['Vary']='Origin'
        response.headers['Cache-Control']='no-store' if request.url.path.startswith('/api/') else 'no-cache'
        if request.state.request_key:
            response.headers['Idempotent-Replayed']='true' if getattr(request.state,'replayed',False) else 'false'
            if request.method=='POST' and request.url.path.startswith('/api/'):
                response.headers['Idempotency-Key']=request.state.request_key
        log.info(json.dumps({'path':request.url.path,'method':request.method,'status':response.status_code,
                             'trace':request.state.trace,'duration_ms':round((__import__('time').monotonic()-started)*1000,2)},separators=(',',':')))
        return response
    async def current(request: Request, authorization: str|None=Header(default=None)):
        if not authorization or not authorization.startswith('Bearer '):
            raise DomainError('UNAUTHENTICATED','缺少有效登录态',401)
        try: actor=await identity.authenticate(authorization[7:].strip())
        except Exception as e:
            if isinstance(e,DomainError): raise
            raise DomainError('UNAUTHENTICATED','登录态无效或已过期',401) from e
        request.state.actor=actor; return actor

    def require(*roles):
        async def guard(a=Depends(current)):
            if a.role not in roles: raise DomainError('FORBIDDEN','当前身份没有此操作权限',403)
            return a
        return guard

    async def gate_call(request, fn):
        if not await app.state.service.ready(): raise DomainError('STORAGE_UNAVAILABLE','业务数据库暂不可用',503,True)
        async with gate.slot():
            value=await fn()
            request.state.replayed=value.pop('_replayed',False) if isinstance(value,dict) else False
            return value

    @app.get('/health')
    async def health():
        try:
            ok=await asyncio.wait_for(app.state.service.ready(),timeout=1)
        except Exception: ok=False
        if not ok: return JSONResponse({'status':'not_ready'},503)
        if worker and (not app.state.poller or app.state.poller.done()):
            return JSONResponse({'status':'degraded'},200)
        return {'status':'ready'}

    @app.post('/api/chat',status_code=202,response_model=Receipt,response_model_exclude_none=True)
    async def chat(request: Request,a=Depends(current),key:str|None=Header(default=None,alias='Idempotency-Key')):
        if key is None: raise DomainError('VALIDATION_ERROR','缺少幂等键',422)
        if a.role!='customer': raise DomainError('FORBIDDEN','仅客户可创建任务',403)
        payload=await parse_body(request,ChatInput)
        result=await gate_call(request,lambda:app.state.service.create_chat(a,payload.model_dump(exclude_none=True),key))
        if request.state.request_key:
            # Double-read only inside same transaction would be stricter; replay receipt matches, never mutate.
            pass
        return result

    @app.get('/api/tasks/{task_id}',response_model=Task,response_model_exclude_none=True)
    async def task(task_id: str,request: Request,a=Depends(current)):
        if not ID.fullmatch(task_id): raise DomainError('NOT_FOUND','任务不存在或不在范围',404)
        return await gate_call(request,lambda:app.state.service.get_task(a,task_id))

    @app.get('/api/tasks/{task_id}/stream')
    async def stream(task_id: str,request: Request,last:str|None=Header(None,alias='Last-Event-ID'),a=Depends(current)):
        access=a; trace=request.state.trace
        if not ID.fullmatch(task_id): raise DomainError('NOT_FOUND','任务不存在或不在范围',404)
        if last is not None and not re.fullmatch(r'0|[1-9][0-9]*',last): raise DomainError('VALIDATION_ERROR','事件游标必须为非负十进制整数',422)
        cursor=int(last or 0)
        # Validate auth, ownership and cursor before sending an SSE success status.
        task=await gate_call(request,lambda:app.state.service.get_task(access,task_id))
        if cursor>task['last_event_id']: raise DomainError('CURSOR_AHEAD','事件游标超前，请获取任务快照',409)
        await gate_call(request,lambda:app.state.service.repo.read_events(access,task_id,min(cursor,task['last_event_id'])))
        async def framed(events,more):
            last_seen=cursor; idle=0
            while True:
                stop=False
                for ev in events:
                    if ev['id']<=last_seen: continue
                    if ev['id']!=last_seen+1:
                        return
                    last_seen=ev['id']
                    yield f"id: {last_seen}\nevent: {ev['event']}\ndata: {ev['data']}\n\n"
                    if ev['event'] in ('done','error'):
                        return
                if not getattr(app.state,'running',False): return
                if await request.is_disconnected(): return
                try:
                    events,more=await asyncio.wait_for(gate_call(request,lambda:app.state.service.task_stream(access,task_id,last_seen)),timeout=5)
                except (DomainError,TimeoutError,asyncio.CancelledError):
                    return
                except Exception:
                    logger.error(json.dumps({'event':'sse.stopped','trace':getattr(request.state,'trace','server')}))
                    return
                if more: idle=0; continue
                idle+=1
                if idle>=40: idle=0; yield ': heartbeat\n\n'
                try: await asyncio.wait_for(app.state.stopping.wait(),timeout=0.05)
                except TimeoutError: pass
                else: return
        return StreamingResponse(framed([],False),media_type='text/event-stream',headers={'X-Accel-Buffering':'no','Connection':'keep-alive'})

    @app.get('/api/approvals',response_model=ApprovalPage)
    async def approvals(request: Request,status:str|None=None,cursor:str|None=None,limit:int=Query(20,ge=1,le=100),a=Depends(require('agent','supervisor'))):
        return await gate_call(request,lambda:app.state.service.approvals(a,status=status,cursor=cursor,limit=limit))

    @app.get('/api/approvals/{approval_id}',response_model=Approval,response_model_exclude_none=True)
    async def approval(request: Request,approval_id:str,a=Depends(current)):
        if not ID.fullmatch(approval_id): raise DomainError('NOT_FOUND','审批单不可见',404)
        return await gate_call(request,lambda:app.state.service.repo.approval(a,approval_id))

    @app.post('/api/approvals/{approval_id}/decision',response_model=Approval,response_model_exclude_none=True)
    async def decision(request: Request,approval_id:str,a=Depends(require('supervisor')),key:str|None=Header(default=None,alias='Idempotency-Key')):
        if key is None: raise DomainError('VALIDATION_ERROR','缺少幂等键',422)
        if not ID.fullmatch(approval_id): raise DomainError('NOT_FOUND','审批单不可见',404)
        payload=await parse_body(request,DecisionInput)
        return await gate_call(request,lambda:app.state.service.decide(a,approval_id,payload.model_dump(exclude_unset=True),key))

    @app.post('/api/approvals/{approval_id}/withdraw',response_model=Approval,response_model_exclude_none=True)
    async def withdraw(request: Request,approval_id:str,a=Depends(require('customer')),key:str|None=Header(default=None,alias='Idempotency-Key')):
        if key is None: raise DomainError('VALIDATION_ERROR','缺少幂等键',422)
        if not ID.fullmatch(approval_id): raise DomainError('NOT_FOUND','审批单不可见',404)
        payload=await parse_body(request,WithdrawInput)
        return await gate_call(request,lambda:app.state.service.withdraw(a,approval_id,{'version':payload.version,'reason':payload.reason},key))

    @app.post('/api/conversations/{conversation_id}/handoff',response_model=Routing)
    async def handoff(request: Request,conversation_id:str,a=Depends(require('agent','supervisor')),key:str|None=Header(default=None,alias='Idempotency-Key')):
        if key is None: raise DomainError('VALIDATION_ERROR','缺少幂等键',422)
        if not ID.fullmatch(conversation_id): raise DomainError('NOT_FOUND','会话不存在或不在范围',404)
        payload=await parse_body(request,HandoffInput)
        return await gate_call(request,lambda:app.state.service.handoff(a,conversation_id,payload.model_dump(),key))

    @app.get('/api/conversations/{conversation_id}/routing',response_model=Routing)
    async def routing(request: Request,conversation_id:str,a=Depends(current)):
        if not ID.fullmatch(conversation_id): raise DomainError('NOT_FOUND','会话不存在或不在范围',404)
        return await gate_call(request,lambda:app.state.service.routing(a,conversation_id))

    @app.get('/api/tickets/{ticket_id}',response_model=Ticket,response_model_exclude_none=True)
    async def ticket(request: Request,ticket_id:str,a=Depends(current)):
        if not ID.fullmatch(ticket_id): raise DomainError('NOT_FOUND','工单不存在或不在范围',404)
        return await gate_call(request,lambda:app.state.service.ticket(a,ticket_id))

    @app.post('/api/tickets/{ticket_id}/claim',response_model=Routing)
    async def claim(request: Request,ticket_id:str,a=Depends(require('agent')),key:str|None=Header(default=None,alias='Idempotency-Key')):
        if key is None: raise DomainError('VALIDATION_ERROR','缺少幂等键',422)
        if not ID.fullmatch(ticket_id): raise DomainError('NOT_FOUND','工单不存在或不在范围',404)
        payload=await parse_body(request,ClaimInput)
        return await gate_call(request,lambda:app.state.service.claim(a,ticket_id,{'version':payload.version},key))

    from database.store import DeskError
    from backend.infrastructure.sql_datastore import DomainError as SQLDomainError
    @app.exception_handler(SQLDomainError)
    async def sql_port_error(request,err):
        return await domain_error(request,DomainError(err.code,str(err),err.status,err.retryable))
    @app.exception_handler(DeskError)
    async def storage_error(request,err:DeskError):
        retry=err.code in ('STORAGE_UNAVAILABLE','LOCKED','BUSY') or 'locked' in str(err).lower() or 'busy' in str(err).lower()
        d=DomainError(err.code,str(err),503 if retry and err.status==409 else err.status,retry)
        return await domain_error(request,d)

    @app.exception_handler(DomainError)
    async def domain_error(request,err:DomainError):
        trace=getattr(request.state,'trace','server')
        response=JSONResponse(err.body(trace),status_code=err.status)
        if err.status==429: response.headers['Retry-After']='1'
        if err.status in (401,403) and request.url.path.startswith('/api/'):
            response.headers['WWW-Authenticate']='Bearer'
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request,err):
        return await domain_error(request,DomainError('VALIDATION_ERROR','请求字段不合法',422))
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request,err):
        codes={404:'NOT_FOUND',405:'METHOD_NOT_ALLOWED',413:'PAYLOAD_TOO_LARGE',415:'UNSUPPORTED_MEDIA_TYPE'}
        code=codes.get(err.status_code,'VALIDATION_ERROR')
        return await domain_error(request,DomainError(code,'请求不合法' if err.status_code<500 else '服务暂不可用',err.status_code))
    @app.exception_handler(Exception)
    async def unexpected(request,err):
        log.error(json.dumps({'event':'internal_error','trace':getattr(request.state,'trace','server'),'error_type':type(err).__name__}))
        return await domain_error(request,DomainError('INTERNAL_ERROR','服务内部错误',500))
    return app
