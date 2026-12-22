import type { AppConfig } from '../platform/config.ts';
import type { RouteHandler } from './types.ts';

export function createHealthHandler(config: AppConfig, startedAt: number): RouteHandler {
  return () => ({
    status: 200,
    body: {
      status: 'ok',
      service: config.serviceName,
      version: config.version,
      mode: config.mode,
      uptime_s: Math.floor((Date.now() - startedAt) / 1000),
    },
  });
}
