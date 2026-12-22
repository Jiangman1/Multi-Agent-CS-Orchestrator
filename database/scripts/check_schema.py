"""只读核对数据库结构与本地模拟数据，不修改任何表。"""
from pathlib import Path
import json
import sqlite3
import sys

p=Path(__file__).resolve().parents[1]/'data'/'desk_demo.sqlite3'
db=sqlite3.connect(p.resolve().as_uri()+'?mode=ro',uri=True)

def check(sql,label='query',expect=None):
    row=db.execute(sql).fetchall()
    if expect is not None and len(row)!=expect: raise RuntimeError(f'{label}: {row[:4]}')
    return row

tables=[r[0] for r in check("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_migrations' ORDER BY name",'表数量')]
counts={t:db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in tables}
print(json.dumps({'tables':len(tables),'counts':counts,'task_status':dict(check('SELECT status,COUNT(*) FROM tasks GROUP BY status','status')),
'approval_status':dict(check('SELECT status,COUNT(*) FROM approvals GROUP BY status','approval')), 'conversation_mode':dict(check('SELECT mode,COUNT(*) FROM conversations GROUP BY mode','mode'))},ensure_ascii=False,indent=2))
assert db.execute('PRAGMA integrity_check').fetchall()[0][0]=='ok'
assert not check('PRAGMA foreign_key_check','fk')
# 不漏接的事件预览，也不将历史记录误当在线任务。
assert check("SELECT COUNT(*) FROM task_events WHERE task_id='t_10038'")[0][0]==1
assert check("SELECT COUNT(*) FROM task_events WHERE task_id='t_10040'")[0][0]==2
assert check("SELECT COUNT(*) FROM tasks WHERE status='awaiting_approval' AND approval_id IS NULL")[0][0]==0
assert check("SELECT COUNT(*) FROM approvals a JOIN tasks t USING(task_id) WHERE a.status='pending' AND t.status<>'awaiting_approval'")[0][0]==0
print('structure and fixture cross-check OK')
