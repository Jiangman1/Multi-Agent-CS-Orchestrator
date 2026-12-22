"""本地演示库工具。默认只读校验，显式 --create 才创建新库：python -m database.scripts.init_demo [--create]"""
import argparse, json, sqlite3, sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
DEFAULT=ROOT/'data'/'desk_demo.sqlite3'
CORE=('tasks','conversations','tickets','approvals','policy_documents')


def verify(path):
    db=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)
    try:
        integrity=db.execute('PRAGMA integrity_check').fetchall()
        if integrity != [('ok',)]: raise ValueError(integrity)
        foreign=db.execute('PRAGMA foreign_key_check').fetchall()
        if foreign: raise ValueError(f'外键异常: {foreign[:10]}')
        counts={t:db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in CORE}
        expected={'tasks':222,'conversations':222,'tickets':65,'approvals':45,'policy_documents':2}
        if any(counts[k]!=v for k,v in expected.items()): raise ValueError(f'种子数量不一致: {counts}')
        print(json.dumps({'integrity':'ok','foreign_key_violations':0,'核心数据':counts},ensure_ascii=False,indent=2))
        return counts
    finally: db.close()


def create(path):
    if Path(path).exists(): raise SystemExit(f'数据库已存在，不覆盖: {path}')
    sys.path.insert(0,str(ROOT.parent))
    from database.store import Store
    from database.seed import populate
    Path(path).parent.mkdir(parents=True,exist_ok=True)
    store=Store(path).migrate()
    try:
        populate(store)
        db=store.connect()
        try:
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            db.execute('PRAGMA journal_mode=DELETE')
        finally: db.close()
        verify(path)
    except BaseException:
        # Only the newly requested target and its SQLite sidecars, never an existing library.
        for f in [Path(path),*(Path(str(path)+ext) for ext in ('-wal','-shm'))]:
            if f.is_file(): f.unlink()
        raise


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--create',action='store_true',help='在新库上迁移与填充，不覆盖已有库')
    p.add_argument('--path',type=Path,default=DEFAULT)
    ns=p.parse_args()
    if ns.create:
        if ns.path.resolve()==DEFAULT.resolve() and (ROOT.parent/'output').is_dir(): raise SystemExit('不要覆盖样例；请使用默认库或显式指定新路径')
        create(ns.path)
    elif ns.path.is_file(): verify(ns.path)
    else: p.print_help()
