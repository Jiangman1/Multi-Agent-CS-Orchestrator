import assert from 'node:assert/strict';
import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import { test } from 'node:test';
import { createApp } from '../api/server.ts';
import { loadConfig } from '../platform/config.ts';
import { createLogger } from '../platform/logger.ts';

async function withServer(run: (baseUrl: string) => Promise<void>): Promise<void> {
  const config = loadConfig({ APP_MODE: 'mock', PORT: '3000', LOG_LEVEL: 'error' });
  const logger = createLogger({ level: 'error', service: config.serviceName, version: config.version, sink: () => {} });
  const server = createApp({ config, logger });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const { port } = server.address() as AddressInfo;
  try {
    await run(`http://127.0.0.1:${port}`);
  } finally {
    server.close();
    await once(server, 'close');
  }
}

test('GET /health 返回服务状态与追踪号', async () => {
  await withServer(async (base) => {
    const res = await fetch(`${base}/health`);
    assert.equal(res.status, 200);
    assert.ok(res.headers.get('x-trace-id'));
    const body = (await res.json()) as Record<string, unknown>;
    assert.equal(body.status, 'ok');
    assert.equal(body.mode, 'mock');
    assert.equal(body.service, 'yunqiao-customer-service');
  });
});

test('业务接口占位返回 501 和契约错误结构', async () => {
  await withServer(async (base) => {
    const res = await fetch(`${base}/api/chat`, { method: 'POST' });
    assert.equal(res.status, 501);
    const body = (await res.json()) as Record<string, unknown>;
    assert.equal(body.code, 'NOT_IMPLEMENTED');
    assert.equal(body.retryable, false);
    assert.equal(body.trace_id, res.headers.get('x-trace-id'));
    assert.deepEqual(Object.keys(body).sort(), ['code', 'message', 'retryable', 'trace_id']);
  });
});

test('路径参数与未知路径、方法不匹配', async () => {
  await withServer(async (base) => {
    const stream = await fetch(`${base}/api/tasks/t-1/stream`);
    assert.equal(stream.status, 501);

    const missing = await fetch(`${base}/api/orders/o-1`);
    assert.equal(missing.status, 404);
    assert.equal(((await missing.json()) as Record<string, unknown>).code, 'NOT_FOUND');

    const wrongMethod = await fetch(`${base}/health`, { method: 'DELETE' });
    assert.equal(wrongMethod.status, 405);
    assert.equal(((await wrongMethod.json()) as Record<string, unknown>).code, 'METHOD_NOT_ALLOWED');
  });
});
