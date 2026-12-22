import type { BranchInput, BranchResult } from '../agents/types.ts';

export interface TaskRef {
  taskId: string;
  tenantId: string;
  /** 线程 ID 由服务端从任务记录解析，不接受客户端传入。 */
  threadId: string;
}

export interface ResumeCommand {
  taskId: string;
  tenantId: string;
  approvalId: string;
  interruptId: string;
  /** 执行租约的栅栏号，防止过期 Worker 回写状态。 */
  fence: number;
}

export type GraphRunResult =
  | { status: 'interrupted'; interruptId: string }
  | { status: 'finished' }
  | { status: 'failed'; reason: string };

/** 图执行入口。内存实现只用于单元测试，不写生产状态。 */
export interface GraphPort {
  start(taskRef: TaskRef, graphVersion: string): Promise<GraphRunResult>;
  resume(command: ResumeCommand): Promise<GraphRunResult>;
}

/** 领域 Agent 是只读分支，不持有写凭据，也不导入其他 Agent 的实现。 */
export interface AgentPort {
  run(input: BranchInput): Promise<BranchResult>;
}
