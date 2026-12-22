import type { AppConfig } from '../platform/config.ts';
import { AppError, ErrorCode } from '../platform/errors.ts';
import { createHealthHandler } from './health.ts';
import type { RouteDefinition, RouteHandler } from './types.ts';

/** 业务接口先占位，返回 501，避免联调时被误认为已实现。 */
function notImplemented(operationId: string, owner: string): RouteHandler {
  return () => {
    throw new AppError(ErrorCode.NOT_IMPLEMENTED, `接口 ${operationId} 尚未实现（归属 ${owner}）`, {
      status: 501,
    });
  };
}

/** 路由表对应 customer-service-v1.openapi.yaml 与 web/contracts/handoff.openapi.yaml。 */
export function createRouteTable(config: AppConfig, startedAt: number): RouteDefinition[] {
  return [
    { method: 'GET', path: '/health', operationId: 'getHealth', handler: createHealthHandler(config, startedAt) },

    { method: 'POST', path: '/api/chat', operationId: 'postChat', handler: notImplemented('postChat', 'api/ 任务接单') },
    { method: 'GET', path: '/api/tasks/:task_id', operationId: 'getTask', handler: notImplemented('getTask', 'api/ 任务') },
    { method: 'GET', path: '/api/tasks/:task_id/stream', operationId: 'streamTask', handler: notImplemented('streamTask', 'api/ 事件流') },

    { method: 'GET', path: '/api/approvals', operationId: 'listApprovals', handler: notImplemented('listApprovals', 'api/ 审批') },
    { method: 'GET', path: '/api/approvals/:approval_id', operationId: 'getApproval', handler: notImplemented('getApproval', 'api/ 审批') },
    { method: 'POST', path: '/api/approvals/:approval_id/decision', operationId: 'decideApproval', handler: notImplemented('decideApproval', 'api/ 审批') },
    { method: 'POST', path: '/api/approvals/:approval_id/withdraw', operationId: 'withdrawApproval', handler: notImplemented('withdrawApproval', 'api/ 审批') },

    { method: 'GET', path: '/api/tickets/:ticket_id', operationId: 'getTicket', handler: notImplemented('getTicket', 'api/ 工单') },
    { method: 'POST', path: '/api/tickets/:ticket_id/claim', operationId: 'claimTicket', handler: notImplemented('claimTicket', 'api/ 工单') },
    { method: 'POST', path: '/api/conversations/:conversation_id/handoff', operationId: 'requestHumanHandoff', handler: notImplemented('requestHumanHandoff', 'api/ 转人工') },
    { method: 'GET', path: '/api/conversations/:conversation_id/routing', operationId: 'getRouting', handler: notImplemented('getRouting', 'api/ 转人工') },
  ];
}

function segments(pathname: string): string[] {
  return pathname.split('/').filter((part) => part.length > 0);
}

export type RouteMatch =
  | { route: RouteDefinition; params: Readonly<Record<string, string>> }
  | { allowed: readonly string[] };

export function matchRoute(routes: readonly RouteDefinition[], method: string, pathname: string): RouteMatch | null {
  const actual = segments(pathname);
  const allowed: string[] = [];

  for (const route of routes) {
    const expected = segments(route.path);
    if (expected.length !== actual.length) continue;

    const params: Record<string, string> = {};
    let matched = true;
    for (let i = 0; i < expected.length; i += 1) {
      const pattern = expected[i]!;
      const value = actual[i]!;
      if (pattern.startsWith(':')) {
        try {
          params[pattern.slice(1)] = decodeURIComponent(value);
        } catch {
          matched = false;
          break;
        }
      } else if (pattern !== value) {
        matched = false;
        break;
      }
    }
    if (!matched) continue;
    if (route.method === method) return { route, params };
    allowed.push(route.method);
  }

  return allowed.length > 0 ? { allowed } : null;
}
