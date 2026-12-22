import { AppError, ErrorCode } from '../platform/errors.ts';

export const APPROVAL_STATUSES = ['draft', 'pending', 'approved', 'rejected', 'expired', 'withdrawn'] as const;

export type ApprovalStatus = (typeof APPROVAL_STATUSES)[number];

const ALLOWED_TRANSITIONS: Record<ApprovalStatus, readonly ApprovalStatus[]> = {
  draft: ['pending'],
  pending: ['approved', 'rejected', 'expired', 'withdrawn'],
  approved: [],
  rejected: [],
  expired: [],
  withdrawn: [],
};

export function canTransitionApproval(from: ApprovalStatus, to: ApprovalStatus): boolean {
  return ALLOWED_TRANSITIONS[from].includes(to);
}

/** 仅允许从 pending 进入终态；并发决策只能有一个成功，其余返回 409。 */
export function assertApprovalTransition(from: ApprovalStatus, to: ApprovalStatus): void {
  if (!canTransitionApproval(from, to)) {
    throw new AppError(ErrorCode.STATE_CONFLICT, `审批单状态不能从 ${from} 变为 ${to}`);
  }
}
