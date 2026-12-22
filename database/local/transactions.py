"""Local-only Graph/action gate. The caller sends after the durable intent commits."""
import json
import uuid
from database.store import Store, DeskError, TERMINAL, actor, check_text, digest, now, validate_action


class LocalStore(Store):
    def open_approval(self, a, task_id, step_id, action, *, reason, expires_at, interrupt_id, evidence=()):
        """Require a matching durable interrupted checkpoint. Gateway tests with one connection run both writes together;
        real graph storage and PostgreSQL business tables require an explicit resume/reconciliation scanner.
        """
        if a['role'] not in ('agent','supervisor'): raise DeskError('FORBIDDEN','无审批创建权限',403)
        validate_action(action); check_text(reason,500); check_text(step_id,128); check_text(interrupt_id,128)
        at=now(self.clock)
        if at>=expires_at: raise DeskError('VALIDATION_ERROR','审批有效期已过',422)
        sha=digest(action)
        with self.tx() as db:
            t=db.execute('SELECT * FROM tasks WHERE tenant_id=? AND task_id=?',(a['tenant_id'],task_id)).fetchone()
            if not t: raise DeskError('NOT_FOUND','任务不存在',404)
            cp=db.execute('SELECT * FROM checkpoint_threads WHERE thread_id=? AND task_id=?',(t['thread_id'],task_id)).fetchone()
            if not cp or cp['interrupt_id']!=interrupt_id or not cp['checkpoint_ref']: raise DeskError('CHECKPOINT_MISMATCH','无匹配的持久中断',409)
            old=db.execute('SELECT * FROM approvals WHERE tenant_id=? AND task_id=? AND step_id=?',(a['tenant_id'],task_id,step_id)).fetchone()
            if old:
                if old['snapshot_hash']!=sha or old['interrupt_id']!=interrupt_id: raise DeskError('STABLE_ACTION_REQUIRED','冻结动作不可变更，请开新步骤',409)
                return self._approval_dto(db,old)
            if t['status'] not in ('queued','running'): raise DeskError('STATE_CONFLICT','任务不在可挂起状态',409)
            aid='ap_'+uuid.uuid4().hex
            db.execute("INSERT INTO approvals(approval_id,tenant_id,task_id,step_id,action_snapshot,snapshot_hash,applicant_id,risk_reason,status,version,expires_at,created_at,updated_at,interrupt_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(aid,a['tenant_id'],task_id,step_id,json.dumps(action,ensure_ascii=False,sort_keys=True),sha,a['user_id'],reason,'draft',1,expires_at,at,at,interrupt_id))
            for ordinal,ev in enumerate(evidence):
                if not all(isinstance(ev.get(k),str) for k in ('evidence_id','doc_id','doc_version','chunk_id')) or ev.get('tenant_id')!=a['tenant_id']: raise DeskError('EVIDENCE_NOT_AUTHORIZED','证据引用不完整或不属于租户',409)
                row=db.execute("SELECT c.source,c.doc_id,c.doc_version,c.chunk_id,d.effective_at,d.expires_at FROM knowledge_chunks c JOIN policy_documents d USING(tenant_id,doc_id,doc_version) WHERE c.tenant_id=? AND c.doc_id=? AND c.doc_version=? AND c.chunk_id=? AND d.status='published' AND d.effective_at<=? AND (d.expires_at IS NULL OR d.expires_at>?)",(a['tenant_id'],ev['doc_id'],ev['doc_version'],ev['chunk_id'],at,at)).fetchone()
                if not row: raise DeskError('EVIDENCE_NOT_AUTHORIZED','证据不可用',409)
                db.execute('INSERT INTO approval_evidence VALUES(?,?,?,?,?,?,?,?,?)',(a['tenant_id'],aid,ordinal,ev['evidence_id'],row['doc_version'],row['chunk_id'],row['source'],row['effective_at'],row['expires_at']))
                db.execute('INSERT OR IGNORE INTO evidence_pins VALUES(?,?,?,?,?,?)',(a['tenant_id'],aid,ev['evidence_id'],row['doc_id'],row['doc_version'],row['chunk_id']))
            db.execute("UPDATE tasks SET status='awaiting_approval',approval_id=?,version=version+1,updated_at=? WHERE task_id=?",(aid,at,task_id))
            self.append_event(db,a,task_id,'approval_required',{'approval_id':aid})
            db.execute("UPDATE approvals SET status='pending' WHERE tenant_id=? AND approval_id=? AND status='draft'",(a['tenant_id'],aid))
            return self._approval_dto(db,db.execute('SELECT * FROM approvals WHERE tenant_id=? AND approval_id=?',(a['tenant_id'],aid)).fetchone())
