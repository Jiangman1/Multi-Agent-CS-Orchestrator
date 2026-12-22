import { randomUUID } from 'node:crypto';

/** 服务端生成的追踪号，错误响应与日志共用同一个值。 */
export function newTraceId(): string {
  return randomUUID();
}
