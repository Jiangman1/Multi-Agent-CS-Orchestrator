/** 与 customer-service-v1.openapi.yaml 的 TaskStatus 保持一致。 */
export const TASK_STATUSES = [
  'queued',
  'running',
  'awaiting_approval',
  'reconciling',
  'completed',
  'handed_off',
  'failed',
] as const;

export type TaskStatus = (typeof TASK_STATUSES)[number];

/** 与 customer-service-v1.openapi.yaml 的 Resolution 保持一致。 */
export const RESOLUTIONS = [
  'answered',
  'partial',
  'needs_info',
  'application_accepted',
  'action_declined',
  'rejected',
  'expired',
  'withdrawn',
  'manual_handoff',
  'failed',
] as const;

export type Resolution = (typeof RESOLUTIONS)[number];

const TERMINAL: ReadonlySet<TaskStatus> = new Set(['completed', 'handed_off', 'failed']);

export function isTaskStatus(value: string): value is TaskStatus {
  return (TASK_STATUSES as readonly string[]).includes(value);
}

export function isResolution(value: string): value is Resolution {
  return (RESOLUTIONS as readonly string[]).includes(value);
}

export function isTerminalTaskStatus(status: TaskStatus): boolean {
  return TERMINAL.has(status);
}
