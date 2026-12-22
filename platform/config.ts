import type { LogLevel } from './logger.ts';
import { SERVICE_NAME, SERVICE_VERSION } from './version.ts';

export type AppMode = 'mock' | 'sandbox' | 'prod';

export interface AppConfig {
  readonly mode: AppMode;
  readonly host: string;
  readonly port: number;
  readonly logLevel: LogLevel;
  readonly databaseUrl: string | null;
  readonly serviceName: string;
  readonly version: string;
}

const MODES: readonly AppMode[] = ['mock', 'sandbox', 'prod'];
const LOG_LEVELS: readonly LogLevel[] = ['debug', 'info', 'warn', 'error'];

function fail(message: string): never {
  throw new Error(`配置错误：${message}`);
}

/** 读取并校验进程配置。运行模式必须显式填写，不根据环境自动猜测。 */
export function loadConfig(env: NodeJS.ProcessEnv = process.env): AppConfig {
  const mode = (env.APP_MODE ?? 'mock').trim();
  if (!MODES.includes(mode as AppMode)) {
    fail(`APP_MODE 只能是 ${MODES.join(' / ')}，收到 "${mode}"`);
  }

  const rawPort = (env.PORT ?? '3000').trim();
  const port = Number(rawPort);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    fail(`PORT 必须是 1-65535 的整数，收到 "${rawPort}"`);
  }

  const logLevel = (env.LOG_LEVEL ?? 'info').trim();
  if (!LOG_LEVELS.includes(logLevel as LogLevel)) {
    fail(`LOG_LEVEL 只能是 ${LOG_LEVELS.join(' / ')}，收到 "${logLevel}"`);
  }

  const databaseUrl = (env.DATABASE_URL ?? '').trim() || null;
  if (mode !== 'mock' && databaseUrl === null) {
    fail(`${mode} 模式必须提供 DATABASE_URL`);
  }

  const host = (env.HOST ?? '127.0.0.1').trim() || '127.0.0.1';

  return Object.freeze({
    mode: mode as AppMode,
    host,
    port,
    logLevel: logLevel as LogLevel,
    databaseUrl,
    serviceName: SERVICE_NAME,
    version: SERVICE_VERSION,
  });
}
