export type LogLevel = 'debug' | 'info' | 'warn' | 'error';

const LEVEL_WEIGHT: Record<LogLevel, number> = {
  debug: 10,
  info: 20,
  warn: 30,
  error: 40,
};

export type LogFields = Record<string, unknown>;

export interface Logger {
  debug(msg: string, fields?: LogFields): void;
  info(msg: string, fields?: LogFields): void;
  warn(msg: string, fields?: LogFields): void;
  error(msg: string, fields?: LogFields): void;
  child(fields: LogFields): Logger;
}

export interface LoggerOptions {
  level: LogLevel;
  service: string;
  version: string;
  /** 测试注入用；默认写 stdout（error 级别写 stderr）。 */
  sink?: (line: string, level: LogLevel) => void;
}

// 默认不采集原始对话、令牌与联系方式，字段名命中时直接丢弃。
const SENSITIVE_KEY = /(token|authorization|password|secret|cookie|phone|messages?|content)/i;

function sanitize(value: unknown, depth = 0): unknown {
  if (depth > 4 || value === null || typeof value !== 'object') return value;
  if (Array.isArray(value)) return value.map((item) => sanitize(item, depth + 1));
  const out: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
    if (SENSITIVE_KEY.test(key)) continue;
    out[key] = sanitize(item, depth + 1);
  }
  return out;
}

function sanitizeFields(fields: LogFields): LogFields {
  const out: LogFields = {};
  for (const [key, value] of Object.entries(fields)) {
    if (SENSITIVE_KEY.test(key)) continue;
    out[key] = sanitize(value, 1);
  }
  return out;
}

export function createLogger(options: LoggerOptions): Logger {
  const threshold = LEVEL_WEIGHT[options.level];
  const sink =
    options.sink ??
    ((line: string, level: LogLevel) => {
      (level === 'error' ? process.stderr : process.stdout).write(`${line}\n`);
    });

  const write = (level: LogLevel, base: LogFields, msg: string, fields?: LogFields): void => {
    if (LEVEL_WEIGHT[level] < threshold) return;
    const record = {
      time: new Date().toISOString(),
      level,
      service: options.service,
      version: options.version,
      msg,
      ...sanitizeFields({ ...base, ...fields }),
    };
    sink(JSON.stringify(record), level);
  };

  const make = (base: LogFields): Logger => ({
    debug: (msg, fields) => write('debug', base, msg, fields),
    info: (msg, fields) => write('info', base, msg, fields),
    warn: (msg, fields) => write('warn', base, msg, fields),
    error: (msg, fields) => write('error', base, msg, fields),
    child: (fields) => make({ ...base, ...fields }),
  });

  return make({});
}
