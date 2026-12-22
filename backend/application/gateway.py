"""Port-driven gateway and worker. Contains no FastAPI/sqlite-specific error mapping."""
from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

from backend.domain.errors import DomainError
from backend.domain.ports import Repository, OrchestratorPort, ActionPort, IdentityPort
from backend.domain.actions import Reconciler, ProviderResult


class Service:
    def __init__(self, repo: Repository, identity: IdentityPort):
        self.repo, self.identity=repo,identity

    async def create_chat(self, actor, body, key):
        return await self.repo.accept_task(actor,body,key)

    async def get_task(self, actor, task_id): return (await self.repo.get_task(actor,task_id))[0]

    async def task_stream(self, actor, task_id, after: int):
        events,more=await self.repo.read_events(actor,task_id,after)
        return events,more

    async def approvals(self, actor, *, status=None, cursor=None, limit=20):
        return await self.repo.approvals(actor,status=status,limit=limit,cursor=cursor)

    async def decide(self, actor, approval_id, body, key): return await self.repo.decide(actor,approval_id,body,key)
    async def withdraw(self, actor, approval_id, body, key): return await self.repo.withdraw(actor,approval_id,body,key)
    async def handoff(self, actor, conversation_id, body, key): return await self.repo.request_handoff(actor,conversation_id,body,key)
    async def routing(self, actor, conversation_id): return await self.repo.routing(actor,conversation_id)
    async def ticket(self, actor, ticket_id): return await self.repo.ticket(actor,ticket_id)
    async def claim(self, actor, ticket_id, body, key): return await self.repo.claim(actor,ticket_id,body,key)
    async def ready(self): return await self.repo.ready()


class Worker:
    """Single-duty command loop. It does not implement Graph state or refund domain logic itself."""
    def __init__(self, repository: Repository, orchestrator: OrchestratorPort, actions: ActionPort, *, lease_seconds: int=30):
        self.repository, self.orchestrator, self.actions = repository, orchestrator, actions
        self.worker_id,self.lease_seconds='worker-'+uuid4().hex,lease_seconds
        self.reconciler=Reconciler(repository,actions)

    async def process_one(self):
        cmd=await self.repository.claim_worker_command(self.worker_id,self.lease_seconds)
        if cmd is None: return False
        cid,fence=cmd['command_id'],cmd['fence']
        try:
            if cmd['kind']=='START':
                if not cmd['payload'].get('task',{}).get('task_id'):
                    await self.repository.finish_worker_command(cid,self.worker_id,fence,'quarantined')
                    return True
                res=dict(await self.orchestrator.run(cmd['payload']['task']))
                if res.get('resolution')=='partial' and res.get('status')=='completed': res={'status':'handed_off','resolution':'manual_handoff','answer':res.get('answer',''),'evidence':res.get('evidence',[])}
                if not await self.repository.renew_worker_command(cid,self.worker_id,fence,self.lease_seconds):
                    return True  # Abandon result; durable task still unconfirmed.
                await self.repository.advance_task(cmd,res)
                await self.repository.finish_worker_command(cid,self.worker_id,fence,'done')
            elif cmd['kind']=='ACTION_SEND':
                send=cmd['payload']['send']
                if 'action_id' not in send:
                    # No message transport is wired in this local build; fail visibly instead of pretending delivery.
                    await self.repository.finish_worker_command(cid,self.worker_id,fence,'quarantined')
                    return True
                if cmd['kind']=='ACTION_SEND':
                    intent=await self.repository.prepare_action(cmd,send,send.get('handoff_version',1))
                    if 'action_id' not in intent: raise DomainError('INVALID_COMMAND','动作键或摘要异常',409)
                    if not await self.repository.renew_worker_command(cid,self.worker_id,fence,self.lease_seconds): return True
                    submit={'status':'unknown','business_key':intent['business_key'],'snapshot_hash':intent['snapshot_hash']}
                    try: submit=await self.actions.submit(action_id=intent['action_id'],business_key=intent['business_key'],frozen_action=intent['frozen_action'],snapshot_hash=intent['snapshot_hash'])
                    except DomainError as e:
                        if e.code=='ACTION_WRITE_DISABLED':
                            await self.repository.finish_command_and_requeue(intent['action_id'],self.worker_id,fence,'pending',intent['task_id'])
                            return True
                        if e.code!='ACTION_TIMEOUT': raise
                        submit['reason']=e.code
                    except Exception:
                        submit['reason']='ACTION_TRANSPORT_UNKNOWN'  # Reconcile same key, never resend with fresh key.
                    if submit.get('status')=='unknown':
                        try:
                            reply=await self.actions.lookup(action_id=intent['action_id'],business_key=intent['business_key'],snapshot_hash=intent['snapshot_hash'])
                            submit=ProviderResult.validate(reply,key=intent['business_key'],digest=intent['snapshot_hash'],send=False)
                        except (DomainError,Exception):
                            submit={'status':'unknown','business_key':intent['business_key'],'snapshot_hash':intent['snapshot_hash']}
                    else:
                        submit=ProviderResult.validate(submit,key=intent['business_key'],digest=intent['snapshot_hash'],send=True)
                    if not await self.repository.own_command(cid,self.worker_id,fence,intent['task_id']): return True
                    await self.repository.record_action_result(intent['action_id'],submit)
                    await self.repository.finish_worker_command(cid,self.worker_id,fence,'done')
            elif cmd['kind']=='RESUME':
                ctx=cmd['payload']['resume']
                if ctx['approval_status'] not in ('approved','rejected','withdrawn','expired'):
                    await self.repository.finish_worker_command(cid,self.worker_id,fence,'quarantined')
                    return True
                # Policy expiry must be enforced before execution, while retaining the original approval decision.
                expiry_ok=await self.repository.decision_still_valid(ctx['approval_id'])
                if ctx['approval_status']=='approved' and not expiry_ok:
                    await self.repository.finish_worker_command(cid,self.worker_id,fence,'quarantined')
                    return True
                resume_ref=await self.orchestrator.resume(cmd['payload']['task'],ctx)
                if not await self.repository.renew_worker_command(cid,self.worker_id,fence,self.lease_seconds): return True
                await self.repository.consume_resume(cid,self.worker_id,fence,ctx['task_id'],ctx['graph_version'],resume_ref)
            elif cmd['kind']=='ACTION_SEND':
                send=cmd['payload']['send']
                if 'action_id' not in send:
                    reply=await self.actions.lookup(action_id=send['message_id'],business_key=send['message_id'],snapshot_hash=send['dedup_key'])
                    value=ProviderResult.validate(reply,key=send['message_id'],digest=send['dedup_key'],send=True)
                    if not await self.repository.own_command(cid,self.worker_id,fence,send['conversation_id']): return True
                    await self.repository.dispatch_message(send['message_id'])
                    await self.repository.finish_worker_command(cid,self.worker_id,fence,'done')
            else:
                await self.repository.finish_worker_command(cid,self.worker_id,fence,'quarantined')
        except (DomainError,Exception) as err:
            retryable=isinstance(err,DomainError) and err.retryable and err.code not in ('ACTION_WRITE_DISABLED','ACTION_TIMEOUT','RECOVER_TIMEOUT')
            try: await self.repository.finish_worker_command(cid,self.worker_id,fence,'pending' if retryable else 'quarantined')
            except DomainError: pass
            if not retryable: raise
            self.last_error_code=getattr(err,'code',type(err).__name__)
        return True

    async def tick(self):
        """Run one finite batch; max 16 commands so HTTP shutdown stays responsive."""
        finished=0
        for _ in range(16):
            if not await self.process_one(): break
            finished+=1
        return finished
