import type { IncomingMessage } from 'node:http';

export interface RouteContext {
  request: IncomingMessage;
  url: URL;
  params: Readonly<Record<string, string>>;
  traceId: string;
}

export interface RouteResult {
  status: number;
  body?: unknown;
  headers?: Record<string, string>;
}

export type RouteHandler = (ctx: RouteContext) => Promise<RouteResult> | RouteResult;

export interface RouteDefinition {
  method: 'GET' | 'POST';
  /** 路径模板，动态段写作 :name。 */
  path: string;
  operationId: string;
  handler: RouteHandler;
}
