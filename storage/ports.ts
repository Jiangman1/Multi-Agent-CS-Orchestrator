import type { ApprovalStatus } from '../domain/approval.ts';
import type { Resolution, TaskStatus } from '../domain/task.ts';
import type { TicketStatus } from '../domain/ticket.ts';

export interface TaskRecord {
  taskId: string;
  tenantId: string;
  threadId: string;
  status: TaskStatus;
  resolution: Resolution | null;
  version: number;
}

export interface ApprovalRecord {
  approvalId: string;
  tenantId: string;
  taskId: string;
  status: ApprovalStatus;
  version: number;
  snapshotHash: string;
}

export interface TicketRecord {
  ticketId: string;
  tenantId: string;
  conversationId: string;
  taskId: string;
  status: TicketStatus;
  assigneeId: string | null;
  version: number;
}

/** 事务边界由业务域定义，仓储只接受同一个事务句柄。 */
export interface TransactionScope {
  readonly traceId: string;
}

export interface UnitOfWork {
  run<T>(work: (tx: TransactionScope) => Promise<T>): Promise<T>;
}

export interface TaskRepo {
  findById(tenantId: string, taskId: string): Promise<TaskRecord | null>;
  updateStatus(tenantId: string, taskId: string, expectedVersion: number, next: Partial<Pick<TaskRecord, 'status' | 'resolution'>>): Promise<boolean>;
}

export interface ApprovalRepo {
  findById(tenantId: string, approvalId: string): Promise<ApprovalRecord | null>;
  decide(tenantId: string, approvalId: string, expectedVersion: number, decision: 'approved' | 'rejected'): Promise<boolean>;
}

export interface ActionRepo {
  findByKey(tenantId: string, idempotencyKey: string): Promise<{ state: 'pending' | 'confirmed' | 'unknown' | 'rejected'; receiptId: string | null } | null>;
}

export interface CheckpointStore {
  load(threadId: string, checkpointId: string): Promise<unknown>;
  save(threadId: string, checkpointId: string, state: unknown): Promise<void>;
}

// 具体实现在 storage/ 下按数据库补齐；并发与事务行为用真实 PostgreSQL 验证。
