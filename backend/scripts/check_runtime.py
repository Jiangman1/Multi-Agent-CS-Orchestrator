"""真实 TCP 烟测：隔离库、后台工作流、SSE 和有序停机；不连接外部业务系统。"""
from __future__ import annotations

import asyncio
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
import secrets
import socket

import httpx
import uvicorn
from backend.application.gateway import Worker
from backend.infrastructure.identity import LocalBearerIdentity
from backend.infrastructure.identity import sign_local
from backend.infrastructure.sql_datastore import SqlRepository, RuleOrchestrator
from backend.transport.http import create_app

async def main():
    with TemporaryDirectory(prefix='desk-http-') as tmp:
        path=Path(tmp)/'live.sqlite3'; secret=secrets.token_urlsafe(40); tenant='local_'+secrets.token_hex(4)
        # Never inspect or modify connections made by callers or the demo database.
        gc.collect()
        preexisting={id(o) for o in gc.get_objects() if type(o) is __import__('sqlite3').Connection}
        repo=SqlRepository(path)
        owned=[]
        with repo.store.tx() as db: db.execute('INSERT INTO tenants VALUES(?,?)',(tenant,'本机测试租户'))
        worker=Worker(repo,RuleOrchestrator(),repo.actions)
        app=create_app(repo=repo,identity=LocalBearerIdentity(secret),worker=worker,worker_interval=.02)
        owned=[o for o in gc.get_objects() if type(o) is __import__('sqlite3').Connection and id(o) not in preexisting and str(getattr(o,'database',''))==str(Path(path).resolve())]
        # Do not rely on a browser-facing port; bind only loopback for this test.
        sock=socket.socket(); sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]; sock.close()
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='warning',access_log=False))
        run=asyncio.create_task(server.serve())
        try:
            async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}',timeout=4) as client:
                for _ in range(80):
                    if server.started: break
                    await asyncio.sleep(.05)
                assert server.started,'server did not start'
                health=await client.get('/health'); assert health.json()=={'status':'ready'},health.text
                token=sign_local({'tenant':tenant,'sub':'probe','role':'customer'},secret)
                h={'Authorization':'Bearer '+token,'Idempotency-Key':'probe-1'}
                req=await client.post('/api/chat',headers=h,json={'message':'你好，一般售后咨询'})
                assert req.status_code==202,req.text
                replay=await client.post('/api/chat',headers=h,json={'message':'你好，一般售后咨询'})
                assert replay.status_code==202 and replay.json()==req.json(), (replay.status_code,req.text,replay.text)
                tid=req.json()['task_id']
                for _ in range(60):
                    response=await client.get('/api/tasks/'+tid,headers=h)
                    task=response.json()
                    if task.get('status') in ('completed','handed_off','failed'): break
                    await asyncio.sleep(.05)
                assert task['status']=='completed' and task['resolution']=='answered',task
                stream=await client.get('/api/tasks/'+tid+'/stream',headers=h|{'Last-Event-ID':'0'})
                assert stream.status_code==200 and 'event: done' in stream.text,stream.text
                print('真实 TCP：进程内后台完工、重放一致、SSE done；开始有序停机',flush=True)
                await asyncio.sleep(.2)
            server.should_exit=True
            await asyncio.wait_for(run,timeout=6)
            # uvicorn closes its loop-owned transports after shutdown; sleep once more before the OS releases SQLite handles.
        finally:
            if not run.done():
                server.force_exit=True
                try: await asyncio.wait_for(run,timeout=2)
                except TimeoutError: pass
                raise RuntimeError('服务未及时退出')
            repo.close_sync()
            for conn in owned:
                try: conn.close()
                except __import__('sqlite3').Error: pass
            if owned: del conn
            del run,server,app,worker,repo,owned
            gc.collect()
    print('真实 TCP：服务已正常退出',flush=True)

if __name__=='__main__': asyncio.run(main())
