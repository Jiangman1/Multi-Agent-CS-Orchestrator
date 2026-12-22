export interface ErrorBody {
  code: string;
  message: string;
  retryable: boolean;
  trace_id: string;
}

export const ErrorCode = {
  VALIDATION_FAILED: 'VALIDATION_FAILED',
  UNAUTHENTICATED: 'UNAUTHENTICATED',
  FORBIDDEN: 'FORBIDDEN',
  NOT_FOUND: 'NOT_FOUND',
  METHOD_NOT_ALLOWED: 'METHOD_NOT_ALLOWED',
  VERSION_CONFLICT: 'VERSION_CONFLICT',
  STATE_CONFLICT: 'STATE_CONFLICT',
  IDEMPOTENCY_CONFLICT: 'IDEMPOTENCY_CONFLICT',
  CURSOR_AHEAD: 'CURSOR_AHEAD',
  CURSOR_EXPIRED: 'CURSOR_EXPIRED',
  APPROVAL_EXPIRED: 'APPROVAL_EXPIRED',
  RATE_LIMITED: 'RATE_LIMITED',
  SERVICE_UNAVAILABLE: 'SERVICE_UNAVAILABLE',
  NOT_IMPLEMENTED: 'NOT_IMPLEMENTED',
  INTERNAL: 'INTERNAL',
} as const;

export type ErrorCodeValue = (typeof ErrorCode)[keyof typeof ErrorCode];

const DEFAULT_STATUS: Record<ErrorCodeValue, number> = {
  VALIDATION_FAILED: 422,
  UNAUTHENTICATED: 401,
  FORBIDDEN: 403,
  NOT_FOUND: 404,
  METHOD_NOT_ALLOWED: 405,
  VERSION_CONFLICT: 409,
  STATE_CONFLICT: 409,
  IDEMPOTENCY_CONFLICT: 409,
  CURSOR_AHEAD: 409,
  CURSOR_EXPIRED: 410,
  APPROVAL_EXPIRED: 410,
  RATE_LIMITED: 429,
  SERVICE_UNAVAILABLE: 503,
  NOT_IMPLEMENTED: 501,
  INTERNAL: 500,
};

const DEFAULT_RETRYABLE: Partial<Record<ErrorCodeValue, boolean>> = {
  RATE_LIMITED: true,
  SERVICE_UNAVAILABLE: true,
};

export interface AppErrorOptions {
  status?: number;
  retryable?: boolean;
  cause?: unknown;
}

/** 业务错误。message 会返回给调用方，不得放入堆栈、内部提示词或上游地址。 */
export class AppError extends Error {
  readonly code: ErrorCodeValue;
  readonly status: number;
  readonly retryable: boolean;

  constructor(code: ErrorCodeValue, message: string, options: AppErrorOptions = {}) {
    super(message, options.cause === undefined ? undefined : { cause: options.cause });
    this.name = 'AppError';
    this.code = code;
    this.status = options.status ?? DEFAULT_STATUS[code];
    this.retryable = options.retryable ?? DEFAULT_RETRYABLE[code] ?? false;
  }
}

/** 把任意异常归一成契约里的错误结构；未知异常只暴露通用文案。 */
export function toErrorBody(error: unknown, traceId: string): { status: number; body: ErrorBody } {
  if (error instanceof AppError) {
    return {
      status: error.status,
      body: { code: error.code, message: error.message, retryable: error.retryable, trace_id: traceId },
    };
  }
  return {
    status: 500,
    body: { code: ErrorCode.INTERNAL, message: '服务内部错误', retryable: false, trace_id: traceId },
  };
}
