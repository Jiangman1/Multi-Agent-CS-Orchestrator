/** 与 GET /api/tickets/{id}、转人工增量契约一致的工单状态。 */
export const TICKET_STATUSES = ['open', 'in_progress', 'resolved', 'closed'] as const;

export type TicketStatus = (typeof TICKET_STATUSES)[number];

/** 会话接待模式；与任务状态相互独立。 */
export const CONVERSATION_MODES = ['ai', 'wait', 'human', 'closed'] as const;

export type ConversationMode = (typeof CONVERSATION_MODES)[number];

/** 转人工契约中的对应关系：wait 对应工单 open，human 对应 in_progress。 */
export function modeForTicketStatus(status: TicketStatus): ConversationMode {
  switch (status) {
    case 'open':
      return 'wait';
    case 'in_progress':
      return 'human';
    case 'resolved':
    case 'closed':
      return 'closed';
  }
}
