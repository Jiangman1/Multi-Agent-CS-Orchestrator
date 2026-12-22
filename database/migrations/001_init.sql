-- 电商客服业务库 / SQLite 本地版。外部订单、物流、售后的权威数据不在此库维护。
-- tenant_id、user_id、reviewer_id 是已认证的引用，不是公共请求中可指定身份。
-- JSON 仅承载快照、事件载荷或结构化领域资料；查改业务状态仍用显式字段。
PRAGMA foreign_keys = ON;

CREATE TABLE tenants (
  tenant_id TEXT PRIMARY KEY,
  display_name TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE conversations (
  conversation_id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL REFERENCES tenants,
  customer_id TEXT NOT NULL,
  channel TEXT NOT NULL DEFAULT 'web' CHECK(channel IN ('web','app')),
  task_id TEXT,
  mode TEXT NOT NULL CHECK(mode IN ('ai','wait','human','closed')),
  version INTEGER NOT NULL CHECK(version >= 1),
  ticket_id TEXT,
  draft TEXT NOT NULL DEFAULT '' CHECK(length(draft) <= 4000),
  updated_at TEXT NOT NULL,
  UNIQUE(tenant_id, conversation_id),
  UNIQUE(tenant_id, ticket_id)
) WITHOUT ROWID;
-- 活动任务映射只存引用，归属通过 conversations/tasks 的复合外键校验。
CREATE VIEW task_threads AS SELECT conversation_id,tenant_id,task_id FROM conversations WHERE mode IN ('ai','wait','human');
CREATE TABLE tickets (
  ticket_id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL REFERENCES tenants,
  conversation_id TEXT NOT NULL,
  task_id TEXT NOT NULL,
  category TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('open','in_progress','resolved','closed')),
  owner_id TEXT,
  version INTEGER NOT NULL CHECK(version >= 1),
  reason TEXT NOT NULL CHECK(reason IN ('operator_requested','customer_requested','evidence_insufficient')),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(tenant_id, ticket_id),
  UNIQUE(tenant_id, conversation_id, task_id, reason),
  FOREIGN KEY(conversation_id,tenant_id) REFERENCES conversations(conversation_id,tenant_id)
) WITHOUT ROWID;
CREATE UNIQUE INDEX tickets_only_one_open ON tickets(tenant_id,conversation_id) WHERE status IN ('open','in_progress');
CREATE TABLE tasks (
  task_id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL REFERENCES tenants,
  conversation_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  parent_task_id TEXT,
  thread_id TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK(status IN ('queued','running','awaiting_approval','reconciling','completed','handed_off','failed')),
  resolution TEXT CHECK(resolution IN ('answered','partial','needs_info','application_accepted','action_declined','rejected','expired','withdrawn','manual_handoff','failed')),
  version INTEGER NOT NULL CHECK(version >= 1),
  last_seq INTEGER NOT NULL DEFAULT 0 CHECK(last_seq >= 0),
  graph_version TEXT NOT NULL,
  trace_id TEXT NOT NULL,
  intent TEXT, answer TEXT, evidence_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(evidence_json) AND json_type(evidence_json)='array'),
  failure_code TEXT, approval_id TEXT, action_id TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(tenant_id, task_id),
  FOREIGN KEY(tenant_id,conversation_id) REFERENCES conversations(tenant_id,conversation_id),
  FOREIGN KEY(tenant_id,parent_task_id) REFERENCES tasks(tenant_id,task_id),
  CHECK((status='handed_off' AND resolution='manual_handoff') OR (status<>'handed_off' AND resolution IS NOT 'manual_handoff')),
  CHECK(status<>'awaiting_approval' OR approval_id IS NOT NULL),
  CHECK(status<>'failed' OR (failure_code IS NOT NULL AND resolution='failed')),
  CHECK(status NOT IN ('completed','handed_off','failed') OR resolution IS NOT NULL),
  CHECK(status<>'completed' OR resolution IS NOT 'failed')
) WITHOUT ROWID;
CREATE INDEX tasks_by_customer ON tasks(tenant_id,user_id,created_at);
CREATE INDEX tasks_by_status ON tasks(status,updated_at);
CREATE TABLE task_events (
  tenant_id TEXT NOT NULL, task_id TEXT NOT NULL,
  seq INTEGER NOT NULL CHECK(seq >= 1), type TEXT NOT NULL CHECK(type IN ('plan','agent_started','agent_done','approval_required','done','error')),
  ts TEXT NOT NULL, stage TEXT NOT NULL,
  payload_json TEXT NOT NULL CHECK(json_valid(payload_json) AND json_type(payload_json)='object'),
  FOREIGN KEY(tenant_id,task_id) REFERENCES tasks(tenant_id,task_id),
  PRIMARY KEY(tenant_id,task_id,seq)
) WITHOUT ROWID;
CREATE TABLE agent_runs (
  run_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, task_id TEXT NOT NULL,
  plan_version INTEGER NOT NULL CHECK(plan_version >= 1), step_id TEXT NOT NULL,
  attempt INTEGER NOT NULL CHECK(attempt >= 1), agent_name TEXT NOT NULL CHECK(agent_name IN ('order','logistics','knowledge','risk')),
  status TEXT NOT NULL CHECK(status IN ('queued','running','ok','no_result','retryable_error','fatal_error','partial')),
  error_code TEXT, latency_ms INTEGER CHECK(latency_ms >= 0), result_digest TEXT,
  UNIQUE(tenant_id,task_id,plan_version,step_id,attempt),
  FOREIGN KEY(tenant_id,task_id) REFERENCES tasks(tenant_id,task_id)
);
-- 本地演示用途的订单引用，仅用来演示业务范围；不是真实订单、地址或用户的权威源。
CREATE TABLE local_orders (
  order_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants, customer_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('created','shipped','delivered','after_sale')), amount_f TEXT NOT NULL CHECK(amount_f IN ('299','599','899','1099')),
  currency_code TEXT NOT NULL CHECK(currency_code='CNY'), department_scope TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>=1),
  UNIQUE(tenant_id,order_id)
) WITHOUT ROWID;
CREATE TABLE approvals (
  approval_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants,
  task_id TEXT NOT NULL, step_id TEXT NOT NULL,
  action_snapshot TEXT NOT NULL CHECK(json_valid(action_snapshot)),
  snapshot_hash TEXT NOT NULL CHECK(length(snapshot_hash)=64),
  applicant_id TEXT NOT NULL, reviewer_id TEXT, risk_reason TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL CHECK(status IN ('draft','pending','approved','rejected','expired','withdrawn')),
  version INTEGER NOT NULL CHECK(version >= 1),
  expires_at TEXT NOT NULL, comment TEXT, decision_at TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  interrupt_id TEXT,
  UNIQUE(tenant_id,approval_id), UNIQUE(tenant_id,task_id,step_id),
  CHECK((status IN ('approved','rejected','expired','withdrawn') AND decision_at IS NOT NULL) OR (status IN ('pending','draft') AND decision_at IS NULL AND reviewer_id IS NULL)),
  CHECK(status NOT IN ('rejected','withdrawn') OR length(trim(coalesce(comment,''))) > 0),
  CHECK(status<>'approved' OR reviewer_id IS NOT NULL),
  CHECK(status<>'pending' OR (interrupt_id IS NOT NULL AND reviewer_id IS NULL)),
  CHECK(status<>'draft' OR length(coalesce(interrupt_id,''))>0),
  FOREIGN KEY(tenant_id,task_id) REFERENCES tasks(tenant_id,task_id)
);
CREATE INDEX approvals_workqueue ON approvals(status,expires_at,created_at);
CREATE TABLE approval_evidence (
  tenant_id TEXT NOT NULL, approval_id TEXT NOT NULL, ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
  evidence_id TEXT NOT NULL, doc_version TEXT NOT NULL, chunk_id TEXT NOT NULL, source TEXT NOT NULL,
  effective_at TEXT, expires_at TEXT,
  PRIMARY KEY(tenant_id,approval_id,ordinal),
  FOREIGN KEY(tenant_id,approval_id) REFERENCES approvals(tenant_id,approval_id)
) WITHOUT ROWID;
CREATE TABLE action_requests (
  action_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants,
  approval_id TEXT NOT NULL UNIQUE, task_id TEXT NOT NULL, business_key TEXT NOT NULL,
  snapshot_hash TEXT NOT NULL CHECK(length(snapshot_hash)=64),
  status TEXT NOT NULL CHECK(status IN ('prepared','sending','accepted','declined','unknown')),
  external_request_id TEXT, next_check_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(tenant_id,action_id), UNIQUE(tenant_id,business_key),
  CHECK(status <> 'accepted' OR external_request_id IS NOT NULL),
  CHECK(status<>'unknown' OR next_check_at IS NOT NULL),
  CHECK(status NOT IN ('prepared','sending') OR external_request_id IS NULL),
  FOREIGN KEY(tenant_id,approval_id) REFERENCES approvals(tenant_id,approval_id),
  FOREIGN KEY(tenant_id,task_id) REFERENCES tasks(tenant_id,task_id)
) WITHOUT ROWID;
CREATE TABLE provider_receipts (
  tenant_id TEXT NOT NULL, business_key TEXT NOT NULL, snapshot_hash TEXT NOT NULL,
  receipt_id TEXT NOT NULL,
  FOREIGN KEY(tenant_id,business_key) REFERENCES action_requests(tenant_id,business_key),
  PRIMARY KEY(tenant_id,business_key,receipt_id,snapshot_hash)
) WITHOUT ROWID;
CREATE TRIGGER actions_same_receipt BEFORE INSERT ON provider_receipts
WHEN EXISTS (SELECT 1 FROM provider_receipts WHERE tenant_id=NEW.tenant_id AND business_key=NEW.business_key AND (snapshot_hash<>NEW.snapshot_hash OR receipt_id<>NEW.receipt_id))
BEGIN SELECT RAISE(ABORT,'ACTION_RECEIPT_CONFLICT'); END;
CREATE TABLE request_keys (
  tenant_id TEXT NOT NULL REFERENCES tenants, actor_id TEXT NOT NULL,
  operation TEXT NOT NULL CHECK(operation IN ('chat.create','handoff.request','ticket.claim','conversation.mode','approval.decide','approval.withdraw')),
  resource_id TEXT NOT NULL, key TEXT NOT NULL,
  request_hash TEXT NOT NULL CHECK(length(request_hash)=64), response_status INTEGER NOT NULL CHECK(response_status IN (200,202)),
  response_json TEXT NOT NULL CHECK(json_valid(response_json) AND json_type(response_json)='object'),
  PRIMARY KEY(tenant_id,actor_id,operation,resource_id,key)
) WITHOUT ROWID;
CREATE TABLE outbox (
  command_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('START','RESUME','CONFIRM_HANDOFF','CLAIM_TICKET','CLOSE_TICKET','ACTION_SEND')),
  dedup_key TEXT NOT NULL UNIQUE, aggregate_id TEXT NOT NULL, payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
  status TEXT NOT NULL CHECK(status IN ('pending','leased','done','quarantined')),
  available_at TEXT NOT NULL, lease_owner TEXT, lease_until TEXT, fence INTEGER NOT NULL DEFAULT 0 CHECK(fence >= 0),
  attempt INTEGER NOT NULL DEFAULT 0 CHECK(attempt >= 0), created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX outbox_pick ON outbox(status,available_at);
CREATE TABLE audit_logs (
  audit_id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, actor_id TEXT NOT NULL,
  action TEXT NOT NULL, resource TEXT NOT NULL, request_id TEXT NOT NULL, trace_id TEXT NOT NULL,
  result TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX audit_by_task ON audit_logs(tenant_id,request_id,audit_id);
CREATE TRIGGER audit_append_only_u BEFORE UPDATE ON audit_logs BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
CREATE TRIGGER audit_append_only_d BEFORE DELETE ON audit_logs BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
CREATE TABLE checkpoint_threads (
  thread_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, task_id TEXT NOT NULL UNIQUE,
  graph_version TEXT NOT NULL, checkpoint_ref TEXT, interrupt_id TEXT, graph_state_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(graph_state_json) AND json_type(graph_state_json)='object'),
  fence INTEGER NOT NULL DEFAULT 0 CHECK(fence >= 0), updated_at TEXT NOT NULL,
  FOREIGN KEY(tenant_id,task_id) REFERENCES tasks(tenant_id,task_id)
) WITHOUT ROWID;
CREATE TABLE checkpoint_history (
  thread_id TEXT NOT NULL REFERENCES checkpoint_threads, checkpoint_id INTEGER NOT NULL,
  checkpoint_ref TEXT NOT NULL, graph_version TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY(thread_id,checkpoint_id)
) WITHOUT ROWID;
CREATE TABLE policy_documents (
  tenant_id TEXT NOT NULL REFERENCES tenants, doc_id TEXT NOT NULL, doc_version TEXT NOT NULL,
  title TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('draft','published','withdrawn')),
  effective_at TEXT NOT NULL, expires_at TEXT,
  CHECK(expires_at IS NULL OR expires_at > effective_at), PRIMARY KEY(tenant_id,doc_id,doc_version)
) WITHOUT ROWID;
CREATE TABLE knowledge_chunks (
  tenant_id TEXT NOT NULL, doc_id TEXT NOT NULL, doc_version TEXT NOT NULL, chunk_id TEXT NOT NULL,
  source TEXT NOT NULL, content TEXT NOT NULL,
  PRIMARY KEY(tenant_id,doc_id,doc_version,chunk_id),
  FOREIGN KEY(tenant_id,doc_id,doc_version) REFERENCES policy_documents(tenant_id,doc_id,doc_version)
) WITHOUT ROWID;
CREATE TABLE evidence_pins (
  tenant_id TEXT NOT NULL, approval_id TEXT NOT NULL, evidence_id TEXT NOT NULL, doc_id TEXT NOT NULL, doc_version TEXT NOT NULL, chunk_id TEXT NOT NULL,
  PRIMARY KEY(tenant_id,approval_id,evidence_id),
  FOREIGN KEY(tenant_id,doc_id,doc_version,chunk_id) REFERENCES knowledge_chunks(tenant_id,doc_id,doc_version,chunk_id)
) WITHOUT ROWID;
CREATE TABLE policy_documents_acl_lock (
  tenant_id TEXT NOT NULL, doc_id TEXT NOT NULL, doc_version TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('allow','deny')),
  PRIMARY KEY(tenant_id,doc_id,doc_version),
  FOREIGN KEY(tenant_id,doc_id,doc_version) REFERENCES policy_documents(tenant_id,doc_id,doc_version)
) WITHOUT ROWID;
CREATE VIEW knowledge_acl_view AS
SELECT tenant_id,doc_id,doc_version,'public' AS principal_kind,'*' AS principal_id FROM policy_documents_acl_lock WHERE status='allow';
-- Audit rows are append-only; changes to task state are audited separately.
CREATE VIEW task_snapshot AS SELECT task_id,conversation_id,status,resolution,last_seq AS last_event_id,answer,evidence_json AS evidence,failure_code AS failure_code FROM tasks;
