"""Explicit modes. sqlite is local integration; postgresql refuses to start until its adapter is provided."""
from dataclasses import dataclass
from pathlib import Path
import os
import secrets

@dataclass(frozen=True)
class Settings:
    mode: str
    store: str
    database_url: str|None
    secret: str
    worker: bool
    host: str='127.0.0.1'
    port: int=8088
    allowed_origins: tuple[str,...]=('http://127.0.0.1:8088','http://localhost:8088')

    @classmethod
    def from_env(cls):
        mode=os.getenv('DESK_MODE','local')
        store=os.getenv('DESK_STORE','sqlite')
        url=os.getenv('DATABASE_URL')
        secret=os.getenv('DESK_TOKEN_SECRET') or secrets.token_urlsafe(48)
        if store not in ('sqlite','postgresql'): raise ValueError('DESK_STORE 必须为 sqlite 或 postgresql')
        if store=='sqlite' and mode not in ('local','test'): raise ValueError('SQLite 仅支持 local/test 模式')
        if not 32<=len(secret)<=256: raise ValueError('DESK_TOKEN_SECRET 须为 32–256 字符')
        origins=tuple(x.strip() for x in os.getenv('DESK_ALLOWED_ORIGINS','http://127.0.0.1:8088,http://localhost:8088').split(',') if x.strip())
        if any(not x.startswith(('http://','https://')) for x in origins): raise ValueError('DESK_ALLOWED_ORIGINS 须为完整来源')
        return cls(mode,store,url,secret,os.getenv('DESK_WORKER','on').lower() in ('on','true','1'),
                   os.getenv('DESK_HOST','127.0.0.1'),int(os.getenv('DESK_PORT','8088')),origins)
