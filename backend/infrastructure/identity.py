"""Local signed-token identity adapter. Production replaces this with its trusted OIDC/JWT verification."""
from datetime import datetime, timezone
import base64
import hmac
import hashlib
import json

from backend.domain.errors import DomainError
from backend.domain.models import Actor


def sign_local(claims: dict, secret: str, ttl_seconds: int=3600):
    if len(secret)<32: raise ValueError('本地令牌密钥至少 32 字符')
    now=int(datetime.now(timezone.utc).timestamp())
    payload={'sub':claims['sub'],'tenant':claims['tenant'],'role':claims['role'],
             'scope':list(claims.get('scope',[])),'department':claims.get('department','服务中心'),
             'iat':now,'exp':now+ttl_seconds,'jti':claims.get('jti','server-session')}
    if 'max_approval_minor' in claims: payload['max_approval_minor']=claims['max_approval_minor']
    body=base64.urlsafe_b64encode(json.dumps(payload,separators=(',',':'),ensure_ascii=False).encode()).rstrip(b'=').decode()
    key=secret.encode(); signature=base64.urlsafe_b64encode(hmac.digest(key,body.encode(),hashlib.sha256)).rstrip(b'=').decode()
    return f'{body}.{signature}'


class LocalBearerIdentity:
    def __init__(self, secret: str):
        if len(secret)<32: raise ValueError('本地令牌密钥至少 32 字符')
        self.secret=secret

    async def authenticate(self, token: str) -> Actor:
        try:
            body,signature=token.split('.')
            expected=base64.urlsafe_b64encode(hmac.digest(self.secret.encode(),body.encode(),hashlib.sha256)).rstrip(b'=').decode()
            if not hmac.compare_digest(signature,expected): raise ValueError()
            claims=json.loads(base64.urlsafe_b64decode(body+'='*((-len(body))%4)))
            if claims['exp']<=int(datetime.now(timezone.utc).timestamp()) or claims['role'] not in ('customer','agent','supervisor'):
                raise ValueError()
            scope=claims['scope']; department=claims['department']
            if not isinstance(scope,list) or not all(isinstance(x,str) and x for x in scope): raise ValueError()
            # Signed server policy; never accept credits or user-supplied role headers.
            return Actor(str(claims['sub']),str(claims['tenant']),claims['role'],tuple(scope),
                         int(claims.get('max_approval_minor',50000 if claims['role']=='supervisor' else 0)),department)
        except Exception as exc: raise DomainError('UNAUTHENTICATED','登录态无效或已过期',401) from exc
