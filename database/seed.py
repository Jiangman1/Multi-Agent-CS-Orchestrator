"""可重现的虚构数据集。不复制前端演示页，不生成真实证件、电话、地址或支付资料。

当前固定种子产生 222 任务、222 会话、65 工单、45 审批单、2 张示例知识文档。
另有 2 个测试租户（各 1 名用户）。不将这些业务记录或关联引用重复计数。
"""
from __future__ import annotations
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import random
import uuid
from faker import Faker
from database.store import Store, actor, digest, now, validate_action

FIXED = datetime(2026, 12, 22, 7, 0, tzinfo=timezone.utc)
MODE_TASKS = ['queued', 'running', 'awaiting_approval', 'reconciling', 'completed', 'handed_off', 'failed']
CATEGORIES = ['物流催单', '退货退款', '订单修改', '商品咨询', '发票申请', '售后咨询']


def iso(dt): return dt.strftime('%Y-%m-%dT%H:%M:%S.000000Z')


def populate(store: Store, count_tasks=220, seed=20261222, reset=False):
    if store.first('SELECT 1 FROM tenants'):
        raise RuntimeError('目标库已有数据；请使用新数据库，不为覆盖已有数据自动清库。')
    if not store.first("SELECT 1 FROM _migrations WHERE name='002_control.sql'"):
        raise RuntimeError('请先执行迁移')
    rng = random.Random(seed)
    fake = Faker('zh_CN'); Faker.seed(seed)
    tenants = [('tenant_yunqiao', '云桥电商（虚构）'), ('tenant_demo_a', '协作演示甲'), ('tenant_demo_b', '协作演示乙')]
    order_suffixes = ['1032856', '1032870', '1032904', '1032941', '1032977', '1033015', '1033042', '1033098']
    base = {}
    with store.tx() as db:
        db.executemany('INSERT INTO tenants VALUES(?,?)', tenants)
        docs = [('KB-01','v1.0','退换货与退款申请','published',iso(FIXED-timedelta(days=90)),None), ('KB-02','v1.0','物流与订单变更说明','published',iso(FIXED-timedelta(days=60)),None)]
        db.executemany('INSERT INTO policy_documents VALUES(?,?,?,?,?,?,?)', [('tenant_yunqiao',*v) for v in docs])
        db.executemany('INSERT INTO knowledge_chunks VALUES(?,?,?,?,?,?)', [('tenant_yunqiao','KB-01','v1.0','shipping-01','订单页-物流说明','承运方未更新轨迹时，可核查承运记录；预计送达时间以承运方实时信息为准。'),('tenant_yunqiao','KB-01','v1.0','refund-01','平台-售后说明','退款申请提交后等待审核，是否通过与实际到账以业务回执及支付渠道为准。'),('tenant_yunqiao','KB-02','v1.0','change-01','订单页-变更说明','订单修改需确认身份、支付状态和订单当前状态，不支持直接承诺可以发货前更改。')])
        db.execute("INSERT INTO policy_documents_acl_lock VALUES('tenant_yunqiao','KB-01','v1.0','allow')")
        db.execute("INSERT INTO policy_documents_acl_lock VALUES('tenant_yunqiao','KB-02','v1.0','allow')")
    # Use realistic text only, identifiers and relationships are generated deterministically.
    for n in range(count_tasks):
        with store.tx() as db:
            tenant = 'tenant_yunqiao'
            cnum = 10038 + n
            cid, tid, th, chat, ticket = f'cv_{cnum}', f't_{cnum}', f'th_{cnum}', f'c_{cnum}', f'tk_{cnum}'
            uid = f'u_{cnum}'
            task_mode = ('completed','handed_off','awaiting_approval','completed','reconciling','running','handed_off')[n%7]
            conv_mode = {'completed':'ai','awaiting_approval':'ai','reconciling':'ai','running':'ai','handed_off':'human'}[task_mode]
            # 29 historical finished conversations and 11 waiting handoffs belong to history, not current work.
            finished = n%7==5 and n%6==1
            if finished: conv_mode='closed'
            waiting = n%7==6 and n%4==2
            if waiting: conv_mode='wait'
            cat=CATEGORIES[n%len(CATEGORIES)]
            oid=f'O-{202612200000+n}'; user_name=fake.name()
            status=dict(zip(MODE_TASKS, ('answered' if n%5 else 'partial','manual_handoff',None,'needs_info','application_accepted' if n%2 else 'action_declined',None,'manual_handoff')))[task_mode]
            if task_mode=='completed' and n%7==0 and n%3==0: status='rejected'
            if task_mode=='failed': status='failed'
            created=FIXED-timedelta(minutes=(count_tasks-n)*7)
            final = task_mode in ('completed','handed_off','failed')
            updated=created+timedelta(minutes=2)
            trace = f'tr_demo_{cnum}'
            aid=f'ap_{cnum}' if task_mode in ('awaiting_approval','completed') and (task_mode=='awaiting_approval' or (n%7==0 and n%3==0 and n%5==0)) else None
            if task_mode=='reconciling' and n%3==0: aid=f'ap_{cnum}'
            action_id='act_'+aid if aid and task_mode in ('reconciling','completed') and (net_ok:=((n%7==0 and n%5!=0) or (task_mode=='reconciling' and n%3==0))) else None
            if task_mode!='handed_off' and status=='manual_handoff': status='answered'
            if task_mode=='handed_off': status='manual_handoff'
            if task_mode=='reconciling': status=None
            if task_mode=='awaiting_approval': aid=f'ap_{cnum}'
            # 将示例中的任务与接待状态对齐，保留不完整的未决任务供联调。
            if conv_mode in ('wait','human','closed'):
                if task_mode not in ('handed_off',): conv_mode='ai'; waiting=finished=False
            db.execute('INSERT INTO local_orders VALUES(?,?,?,?,?,?,?,?)',(oid,tenant,uid,['created','shipped','delivered','delivered','after_sale'][n%5],['299','599','899','1099'][n%4],'CNY','*',1))
            db.execute('INSERT INTO conversations(conversation_id,tenant_id,customer_id,channel,task_id,mode,version,ticket_id,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',(cid,tenant,uid,'app' if n%3==0 else 'web',tid,conv_mode,1,ticket if conv_mode!='ai' else None,iso(updated)))
            db.execute('INSERT INTO tasks(task_id,tenant_id,conversation_id,user_id,parent_task_id,thread_id,status,resolution,version,last_seq,graph_version,trace_id,intent,answer,evidence_json,failure_code,approval_id,action_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(tid,tenant,cid,uid,None,th,task_mode,status,2,0,'cs-v1',trace,cat,'演示历史记录，仅供联调，不代表真实业务。',json.dumps([{'evidence_id':'ev_'+str(cnum),'doc_version':'v1.0','chunk_id':'shipping-01','source':'演示-物流说明'}],ensure_ascii=False),'WORKER_UNAVAILABLE' if task_mode=='failed' else None,aid,action_id,iso(created),iso(updated)))
            db.execute('INSERT INTO checkpoint_threads(thread_id,tenant_id,task_id,graph_version,checkpoint_ref,interrupt_id,updated_at) VALUES(?,?,?,?,?,?,?)',(th,tenant,tid,'cs-v1','cp_'+th,('int_'+aid if aid and task_mode=='awaiting_approval' else None),iso(updated)))
            db.execute('INSERT INTO checkpoint_history VALUES(?,?,?,?,?)',(th,0,'cp_'+th,'cs-v1',iso(created)))
            db.execute('INSERT INTO delivery_leases VALUES(?,?,?)',(cid,1,iso(created)))
            msg_id='m_'+cid; msg=f'{user_name.split()[0]}，请问我的{cat}处理进度如何？'; msg2='【演示消息】这是一条历史模拟回复，不代表实际承诺。'
            db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)',(msg_id,tenant,cid,'customer',uid,msg,'sent',0,iso(created),iso(created)))
            if conv_mode=='ai':
                db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)',('m_ai_'+cid,tenant,cid,'ai','assistant',msg2,'sent',1,iso(created+timedelta(seconds=20)),iso(created+timedelta(seconds=20))))
            db.execute('INSERT INTO outbox VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',('cmd_'+cid,tenant,'START','HISTORY_CMD:'+tid,tid,json.dumps({'task_id':tid,'thread_id':th},ensure_ascii=False),'done',iso(created),None,None,1,1,iso(created),iso(created)))
            if task_mode in ('completed','handed_off'):
                ev=[('done',{'status':task_mode,'resolution':status})]
            elif task_mode=='failed':
                ev=[('error',{'status':'failed','code':'WORKER_UNAVAILABLE'})]
            else:
                ev=[('plan',{'steps':[{'step_id':'s1','branch':'order'}]})]
                if aid: ev.append(('approval_required',{'approval_id':aid}))
            for seq,(typ,payload) in enumerate(ev,1):
                db.execute('UPDATE tasks SET last_seq=? WHERE task_id=?',(seq-1,tid))
                ts=iso(created+timedelta(seconds=seq*4))
                db.execute('INSERT INTO task_events VALUES(?,?,?,?,?,?,?)',(tenant,tid,seq,typ,ts,'worker',json.dumps(payload,ensure_ascii=False)))
            db.execute('UPDATE tasks SET last_seq=? WHERE task_id=?',(len(ev),tid))
            db.execute('INSERT INTO agent_runs(run_id,tenant_id,task_id,plan_version,step_id,attempt,agent_name,status,error_code,latency_ms,result_digest) VALUES(?,?,?,?,?,?,?,?,?,?,?)',('run_'+cid,tenant,tid,1,'s1',1,'order','ok',None,190,'sha256-'+digest([tid,1,'s1','order'])))
            db.execute('INSERT INTO audit_logs(tenant_id,actor_id,action,resource,request_id,trace_id,result,created_at) VALUES(?,?,?,?,?,?,?,?)',(tenant,'system','seed.fixture','task',tid,trace,'ok',iso(created)))
            if conv_mode!='ai':
                db.execute('INSERT INTO tickets(ticket_id,tenant_id,conversation_id,task_id,category,status,owner_id,version,reason,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(ticket,tenant,cid,tid,cat,{'human':'in_progress','wait':'open','closed':'resolved'}[conv_mode],uid if conv_mode!='wait' else None,2,'operator_requested',iso(created),iso(updated)))
                if conv_mode in ('human','closed'):
                    db.execute('INSERT INTO conversation_notes VALUES(?,?,?,?,?)',(tenant,cid,uid,'历史坐席备注：已核对演示工单，未执行外部动作。',iso(updated)))
                db.execute('INSERT INTO outbox VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',('cmd_hf_'+cid,tenant,'CONFIRM_HANDOFF','HISTORY_HANDOFF:'+ticket,ticket,json.dumps({'ticket_id':ticket,'task_id':tid},ensure_ascii=False),'done',iso(created),None,None,1,0,iso(created),iso(created)))
            if aid:
                action={'order_id':oid,'action_type':'refund_application' if n%2==0 else 'key_field_change','impact':'演示订单：全额退款申请' if n%2==0 else '演示订单：修改收货信息','policy_version':'policy-v1'}
                if n%2==0: action.update(amount_minor=[29900,59900,89900,109900][n%4],currency='CNY')
                sha=digest(action)
                st='pending' if task_mode=='awaiting_approval' else ('rejected' if status=='rejected' else 'approved')
                expiration=updated+timedelta(days=1) if st=='pending' else updated
                db.execute('INSERT INTO approvals(approval_id,tenant_id,task_id,step_id,action_snapshot,snapshot_hash,applicant_id,reviewer_id,risk_reason,status,version,expires_at,comment,decision_at,created_at,updated_at,interrupt_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(aid,tenant,tid,'s1',json.dumps(action,ensure_ascii=False,sort_keys=True),sha,'u_'+str(cnum),'sv_0' if st!='pending' else None,'资金或关键字段变更需审核',st,1 if st=='pending' else 2,iso(expiration),'模拟同意' if st=='approved' else '客户历史申请撤销' if st=='rejected' else None,None if st=='pending' else iso(updated),iso(created),iso(updated),'int_'+aid))
                if (n%2==0 or n%3==0) and aid:
                    db.execute('INSERT INTO approval_evidence VALUES(?,?,?,?,?,?,?,?,?)',(tenant,aid,0,'ev_'+str(cnum),'v1.0','refund-01' if n%2==0 else 'change-01','演示-售后说明',iso(FIXED-timedelta(days=90)),None))
                if action_id:
                    s={True:('unknown' if task_mode=='reconciling' else ('accepted' if n%2 else 'declined')),False:'prepared'}[net_ok]
                    ref='EXT-DEMO-'+str(cnum) if s in ('accepted','declined') else None
                    db.execute('INSERT INTO action_requests VALUES(?,?,?,?,?,?,?,?,?,?,?)',(action_id,tenant,aid,tid,'approval:'+aid,sha,s,ref,iso(updated+timedelta(minutes=4)) if s=='unknown' else None,iso(updated),iso(updated)))
                    if ref: db.execute('INSERT INTO provider_receipts VALUES(?,?,?,?)',(tenant,'approval:'+aid,sha,ref))
    # A pair of cross-tenant test identities isolates tests from the demo customers.
    for tenant in ('tenant_demo_a','tenant_demo_b'):
        c=tenant[-1]; cid,tid,th='cv_scope_'+c,'t_scope_'+c,'th_scope_'+c; at=iso(FIXED)
        with store.tx() as db:
            if tenant == 'tenant_demo_a':
                db.execute('INSERT INTO local_orders VALUES(?,?,?,?,?,?,?,?)',('O-SCOPE-ABC','tenant_demo_a','scope_user','delivered','899','CNY','*',1))
            db.execute('INSERT INTO conversations(conversation_id,tenant_id,customer_id,task_id,mode,version,ticket_id,updated_at) VALUES(?,?,?,?,?,?,?,?)',(cid,tenant,'scope_user',tid,'wait',2,'tk_scope_'+c,at))
            db.execute('INSERT INTO tickets(ticket_id,tenant_id,conversation_id,task_id,category,status,version,reason,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',('tk_scope_'+c,tenant,cid,tid,'商品咨询','open',1,'customer_requested',at,at))
            db.execute('INSERT INTO tasks(task_id,tenant_id,conversation_id,user_id,thread_id,status,resolution,version,last_seq,graph_version,trace_id,intent,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(tid,tenant,cid,'scope_user',th,'handed_off','manual_handoff',1,2,'cs-v1','tr_scope_'+c,'商品咨询',at,at))
            db.execute('INSERT INTO checkpoint_threads(thread_id,tenant_id,task_id,graph_version,checkpoint_ref,updated_at) VALUES(?,?,?,?,?,?)',(th,tenant,tid,'cs-v1','cp_'+th,at))
    counts={t:store.first(f'SELECT count(*) AS n FROM {t}')['n'] for t in ('tasks','conversations','tickets','approvals','policy_documents')}
    if counts!={'tasks':222,'conversations':222,'tickets':65,'approvals':45,'policy_documents':2}:
        raise RuntimeError(f'预设数据量不符，请核对种子分布: {counts}')
    return counts


if __name__ == '__main__':
    from pathlib import Path
    path=Path(__file__).parent/'data'/'desk_demo.sqlite3'
    if path.exists(): raise SystemExit('目标库已存在；如需重建请显式使用演示库初始化脚本。')
    st=Store(path).migrate()
    print(json.dumps(populate(st),ensure_ascii=False,indent=2))
