-- 受理任务及对话待发送消息：一张 outbox 对应一句话，Worker 在同一个数据库事务中确认。
CREATE TABLE messages (
  message_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
  sender_kind TEXT NOT NULL CHECK(sender_kind IN ('customer','ai','staff','system')),
  sender_id TEXT NOT NULL, text TEXT NOT NULL CHECK(length(text) BETWEEN 1 AND 4000),
  status TEXT NOT NULL CHECK(status IN ('pending','sent','cancelled','quarantined')),
  generation INTEGER NOT NULL CHECK(generation >= 0), created_at TEXT NOT NULL, sent_at TEXT,
  FOREIGN KEY(tenant_id,conversation_id) REFERENCES conversations(tenant_id,conversation_id)
);
CREATE UNIQUE INDEX messages_once ON messages(tenant_id,conversation_id,sender_kind,sender_id);
CREATE INDEX messages_for_chat ON messages(tenant_id,conversation_id,created_at,status);
CREATE TABLE delivery_leases (
  conversation_id TEXT PRIMARY KEY, fence INTEGER NOT NULL CHECK(fence >= 0), updated_at TEXT NOT NULL
) WITHOUT ROWID;
CREATE TRIGGER message_insert_guard BEFORE INSERT ON messages
WHEN NEW.sender_kind='ai' AND (SELECT mode FROM conversations WHERE tenant_id=NEW.tenant_id AND conversation_id=NEW.conversation_id)<>'ai'
BEGIN SELECT RAISE(ABORT,'AI_ROUTING_CHANGED'); END;
CREATE TRIGGER message_delivery_guard BEFORE UPDATE ON messages
WHEN (NEW.text IS NOT OLD.text OR NEW.conversation_id IS NOT OLD.conversation_id OR NEW.tenant_id IS NOT OLD.tenant_id OR NEW.sender_kind IS NOT OLD.sender_kind)
BEGIN SELECT RAISE(ABORT,'MESSAGE_IMMUTABLE'); END;
-- 人工备注独立于时间线，不在患者可见的消息投影中。
CREATE TABLE conversation_notes (
  tenant_id TEXT NOT NULL, conversation_id TEXT NOT NULL, author_id TEXT NOT NULL,
  note TEXT NOT NULL CHECK(length(note) BETWEEN 1 AND 300), updated_at TEXT NOT NULL,
  PRIMARY KEY(tenant_id,conversation_id),
  FOREIGN KEY(tenant_id,conversation_id) REFERENCES conversations(tenant_id,conversation_id)
) WITHOUT ROWID;
-- 状态迁移接口阻止终态回写；另保留原始事件供历史审计重放与导入。
CREATE TRIGGER event_sequence BEFORE INSERT ON task_events
WHEN NOT EXISTS (SELECT 1 FROM tasks WHERE tenant_id=NEW.tenant_id AND task_id=NEW.task_id AND last_seq=NEW.seq-1)
BEGIN SELECT RAISE(ABORT,'EVENT_SEQUENCE_MISMATCH'); END;
CREATE TRIGGER audit_append_only_tenant BEFORE UPDATE ON audit_logs
WHEN NEW.tenant_id IS NOT OLD.tenant_id OR NEW.actor_id IS NOT OLD.actor_id OR NEW.action IS NOT OLD.action OR NEW.resource IS NOT OLD.resource OR NEW.trace_id IS NOT OLD.trace_id OR NEW.result IS NOT OLD.result OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
CREATE TRIGGER checkpoint_history_immutable_update BEFORE UPDATE ON checkpoint_history BEGIN SELECT RAISE(ABORT,'CHECKPOINT_IMMUTABLE'); END;
CREATE TRIGGER checkpoint_history_immutable_delete BEFORE DELETE ON checkpoint_history BEGIN SELECT RAISE(ABORT,'CHECKPOINT_IMMUTABLE'); END;
