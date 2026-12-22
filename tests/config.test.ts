import assert from 'node:assert/strict';
import { test } from 'node:test';
import { assertAdapterSetAllowed } from '../adapters/index.ts';
import { loadConfig } from '../platform/config.ts';

test('默认以 mock 模式启动', () => {
  const config = loadConfig({});
  assert.equal(config.mode, 'mock');
  assert.equal(config.port, 3000);
  assert.equal(config.host, '127.0.0.1');
});

test('非法模式与端口直接报错', () => {
  assert.throws(() => loadConfig({ APP_MODE: 'dev' }), /APP_MODE/);
  assert.throws(() => loadConfig({ PORT: 'abc' }), /PORT/);
  assert.throws(() => loadConfig({ PORT: '70000' }), /PORT/);
});

test('sandbox 与 prod 必须提供 DATABASE_URL', () => {
  assert.throws(() => loadConfig({ APP_MODE: 'sandbox' }), /DATABASE_URL/);
  assert.throws(() => loadConfig({ APP_MODE: 'prod' }), /DATABASE_URL/);
  const prod = loadConfig({ APP_MODE: 'prod', DATABASE_URL: 'postgres://example/db' });
  assert.equal(prod.mode, 'prod');
});

test('生产模式禁止装配 Mock 适配器', () => {
  assert.throws(() => assertAdapterSetAllowed('prod', 'mock'), /Mock/);
  assert.doesNotThrow(() => assertAdapterSetAllowed('prod', 'prod'));
  assert.doesNotThrow(() => assertAdapterSetAllowed('sandbox', 'sandbox'));
  assert.throws(() => assertAdapterSetAllowed('mock', 'prod'));
});
