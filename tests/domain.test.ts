import assert from 'node:assert/strict';
import { test } from 'node:test';
import { assertApprovalTransition, canTransitionApproval } from '../domain/approval.ts';
import { isTerminalTaskStatus, isTaskStatus } from '../domain/task.ts';
import { modeForTicketStatus } from '../domain/ticket.ts';
import { AppError } from '../platform/errors.ts';

test('任务终态与状态枚举', () => {
  assert.equal(isTaskStatus('awaiting_approval'), true);
  assert.equal(isTaskStatus('cancelled'), false);
  assert.equal(isTerminalTaskStatus('completed'), true);
  assert.equal(isTerminalTaskStatus('handed_off'), true);
  assert.equal(isTerminalTaskStatus('reconciling'), false);
});

test('审批单只有 pending 能进入终态', () => {
  assert.equal(canTransitionApproval('draft', 'pending'), true);
  assert.equal(canTransitionApproval('pending', 'approved'), true);
  assert.equal(canTransitionApproval('approved', 'rejected'), false);
  assert.throws(() => assertApprovalTransition('approved', 'rejected'), (error: unknown) => {
    return error instanceof AppError && error.code === 'STATE_CONFLICT' && error.status === 409;
  });
});

test('工单状态映射到会话接待模式', () => {
  assert.equal(modeForTicketStatus('open'), 'wait');
  assert.equal(modeForTicketStatus('in_progress'), 'human');
  assert.equal(modeForTicketStatus('resolved'), 'closed');
  assert.equal(modeForTicketStatus('closed'), 'closed');
});
