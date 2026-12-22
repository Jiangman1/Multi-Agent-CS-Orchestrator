export const AGENT_NAMES = ['order', 'logistics', 'knowledge', 'risk'] as const;

export type AgentName = (typeof AGENT_NAMES)[number];

export interface EvidenceRef {
  source: string;
  version: string;
}

export interface BranchInput {
  taskId: string;
  threadId: string;
  tenantId: string;
  traceId: string;
  /** 已归一化的意图与槽位，由编排层提供，Agent 不自行解析原始对话。 */
  intent: string;
  slots?: Readonly<Record<string, unknown>>;
}

export type BranchResult =
  | { agent: AgentName; status: 'ok'; data: unknown; evidence: readonly EvidenceRef[] }
  | { agent: AgentName; status: 'empty' | 'failed'; reason: string; evidence: readonly EvidenceRef[] };
