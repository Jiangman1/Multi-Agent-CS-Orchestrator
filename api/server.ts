import http from 'node:http';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadConfig, type AppConfig } from '../platform/config.ts';
import { AppError, ErrorCode, toErrorBody } from '../platform/errors.ts';
import { createLogger, type Logger } from '../platform/logger.ts';
import { newTraceId } from '../platform/trace.ts';
import { createRouteTable, matchRoute } from './router.ts';

export interface AppDeps {
  config: AppConfig;
  logger: Logger;
}

export function createApp(deps: AppDeps): http.Server {
  const startedAt = Date.now();
  const routes = createRouteTable(deps.config, startedAt);

  return http.createServer((request, response) => {
    const traceId = newTraceId();
    const started = performance.now();
    const method = (request.method ?? 'GET').toUpperCase();
    const url = new URL(request.url ?? '/', `http://${request.headers.host ?? 'localhost'}`);
    const log = deps.logger.child({ trace_id: traceId });

    const send = (status: number, body: unknown, headers: Record<string, string> = {}): void => {
      if (response.headersSent) return;
      response.writeHead(status, {
        'content-type': 'application/json; charset=utf-8',
        'x-trace-id': traceId,
        'cache-control': 'no-store',
        ...headers,
      });
      response.end(body === undefined ? '' : JSON.stringify(body));
      log.info('http_request', {
        method,
        path: url.pathname,
        status,
        duration_ms: Math.round(performance.now() - started),
      });
    };

    const handle = async (): Promise<void> => {
      const matched = matchRoute(routes, method, url.pathname);
      if (matched === null) {
        throw new AppError(ErrorCode.NOT_FOUND, '资源不存在或不在可见范围内');
      }
      if ('allowed' in matched) {
        throw new AppError(ErrorCode.METHOD_NOT_ALLOWED, `不支持 ${method} ${url.pathname}`);
      }
      const result = await matched.route.handler({ request, url, params: matched.params, traceId });
      send(result.status, result.body, result.headers);
    };

    handle().catch((error: unknown) => {
      if (!(error instanceof AppError)) {
        log.error('unhandled_error', { error: error instanceof Error ? error.name : typeof error });
      }
      const { status, body } = toErrorBody(error, traceId);
      send(status, body);
    });
  });
}

function start(): void {
  let config: AppConfig;
  try {
    config = loadConfig();
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n`);
    process.exit(1);
  }
  const logger = createLogger({ level: config.logLevel, service: config.serviceName, version: config.version });
  const server = createApp({ config, logger });

  server.listen(config.port, config.host, () => {
    logger.info('server_listening', { mode: config.mode, host: config.host, port: config.port });
  });

  const shutdown = (signal: string): void => {
    logger.info('server_shutdown', { signal });
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(1), 5000).unref();
  };
  process.once('SIGINT', () => shutdown('SIGINT'));
  process.once('SIGTERM', () => shutdown('SIGTERM'));
}

const entry = process.argv[1];
if (entry !== undefined && resolve(entry) === fileURLToPath(import.meta.url)) {
  start();
}
