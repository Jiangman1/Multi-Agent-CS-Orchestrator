import type { AppMode } from '../platform/config.ts';

export type AdapterSetName = 'mock' | 'sandbox' | 'prod';

/** 启动时校验适配器装配，避免生产进程误连 Mock 或测试进程误连生产。 */
export function assertAdapterSetAllowed(mode: AppMode, set: AdapterSetName): void {
  if (mode === 'prod' && set === 'mock') {
    throw new Error('生产模式禁止装配 Mock 适配器');
  }
  if (mode !== 'prod' && set === 'prod') {
    throw new Error(`${mode} 模式禁止装配生产适配器`);
  }
  if (mode === 'sandbox' && set === 'mock') {
    throw new Error('sandbox 模式请使用 sandbox 适配器，或显式切到 mock 模式');
  }
}
