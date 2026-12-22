"""Run with python -m backend.main; use an external secret in deployed environments."""
from __future__ import annotations

from pathlib import Path
from backend.config import Settings
from backend.infrastructure.identity import LocalBearerIdentity
from backend.infrastructure.sql_datastore import SqlRepository, RuleOrchestrator, DisabledActionPort, build_default_orchestrator
from backend.application.gateway import Worker
from backend.transport.http import create_app

ROOT=Path(__file__).resolve().parents[1]

def build_app(settings: Settings|None=None, *, repo=None, worker=None, repository_factory=None):
    settings=settings or Settings.from_env()
    if not settings.worker and worker: raise ValueError('worker 关闭时不应注入 Worker')
    if repo is None:
        if settings.store!='sqlite':
            repo=repository_factory(settings.database_url) if repository_factory else None
            if repo is None: raise RuntimeError('PostgreSQL 端口尚未装配；不会退回 SQLite 或假装成功')
        else:
            selected=Path(__import__('os').getenv('DESK_DB',str(ROOT/'database'/'data'/'desk_demo.sqlite3')))
        actions=DisabledActionPort()
        repo=SqlRepository(selected,actions=actions,orchestrator=build_default_orchestrator(selected))
        worker=Worker(repo,repo.orchestrator,actions) if settings.worker else None
    else:
        if settings.worker:
            if worker is None: worker=Worker(repo,repo.orchestrator,repo.actions)
    return create_app(repo=repo,identity=LocalBearerIdentity(settings.secret),worker=worker,local_origins=settings.allowed_origins)

if __name__=='__main__':
    import uvicorn
    settings=Settings.from_env()
    print('DESK_MODE='+settings.mode+'; DESK_STORE='+settings.store+'; 外部动作写入关闭。')
    uvicorn.run(build_app(settings),host=settings.host,port=settings.port,access_log=False,server_header=False,log_level='info')
