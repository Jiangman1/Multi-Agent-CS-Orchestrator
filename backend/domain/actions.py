"""Query results have distinct semantics; timeout/unknown never authorizes a fresh write."""
from backend.domain.errors import DomainError
from backend.domain.ports import ActionPort


class UnavailableActionPort:
    async def submit(self, **kwargs): raise DomainError('ACTION_WRITE_DISABLED','外部动作写入未启用',503)
    async def lookup(self, **kwargs): raise DomainError('ACTION_WRITE_DISABLED','外部动作查询未启用',503)
    async def aclose(self): return None


class ProviderResult:
    @staticmethod
    def validate(reply, *, key: str, digest: str, send: bool):
        """Validate and normalize an actual adapter reply; never invent provider confirmation."""
        if not isinstance(reply,dict) or reply.get('status') not in ('accepted','declined','unknown'):
            raise DomainError('INVALID_PROVIDER_REPLY','外部服务返回状态无法确认',502)
        if reply.get('business_key') != key or reply.get('snapshot_hash') != digest:
            raise DomainError('ACTION_RECEIPT_CONFLICT','外部回执所用的业务键或冻结摘要不一致',409)
        if reply['status'] in ('accepted','declined'):
            ref=reply.get('external_request_id')
            if not isinstance(ref,str) or not ref: raise DomainError('INVALID_PROVIDER_REPLY','外部回执缺少请求凭据',502)
            return {'status':reply['status'],'business_key':key,'snapshot_hash':digest,'external_request_id':ref}
        return {'status':'unknown','business_key':key,'snapshot_hash':digest,'next_check_at':reply.get('next_check_at')}


class Reconciler:
    """Only uses the original business key; an unknown action is never submitted again."""
    def __init__(self, repository, actions: ActionPort):
        self.repo,self.actions=repository,actions
    async def lookup_action(self, action_id, worker, fence, handoff_version):
        intent=await self.repo.action_for_lookup(action_id)
        if intent is None: return False
        if 'ACTION_WRITE_DISABLED' in intent['last_error']:
            replacement=await self.repo.finish_command_and_requeue(intent['action_id'],worker,fence,'pending',intent['task_id'])
            return replacement
        try:
            reply=await self.actions.lookup(action_id=action_id,business_key=intent['business_key'],snapshot_hash=intent['snapshot_hash'])
            result=ProviderResult.validate(reply,key=intent['business_key'],digest=intent['snapshot_hash'],send=False)
        except (DomainError,Exception) as err:
            if isinstance(err,DomainError) and err.code=='ACTION_WRITE_DISABLED':
                return await self.repo.finish_command_and_requeue(intent['action_id'],worker,fence,'pending',intent['task_id'])
            if isinstance(err,DomainError) and err.code=='ACTION_RECEIPT_CONFLICT':
                raise
            if isinstance(err,DomainError) and err.code=='INVALID_PROVIDER_REPLY':
                raise DomainError('RECONCILE_UNAVAILABLE','无法确认外部结果，保持未决',503,True)
            raise
        if not await self.repo.own_command(intent['command_id'],worker,fence,intent['task_id']): return False
        await self.repo.record_action_result(action_id,result)
        await self.repo.finish_worker_command(intent['command_id'],worker,fence,'done')
        return True
