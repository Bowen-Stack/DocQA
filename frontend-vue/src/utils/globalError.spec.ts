import { beforeEach, describe, expect, it } from 'vitest';
import { ApiError } from '../api/errors';
import { clearGlobalError, globalError, installGlobalErrorHandler, reportGlobalError } from './globalError';

describe('global error handler', () => {
  beforeEach(() => clearGlobalError());

  it('shows ApiError detail and trace without logging raw errors', () => {
    reportGlobalError(new ApiError(403, 'COM-CORS-001', '跨域来源不在白名单内。', 'abc'), 'async');
    expect(globalError.detail).toBe('跨域来源不在白名单内。');
    expect(globalError.code).toBe('COM-CORS-001');
    expect(globalError.traceId).toBe('abc');
  });

  it('hides the local network marker from the user-facing code line', () => {
    reportGlobalError(new ApiError(0, 'CLIENT-NETWORK-001', '无法连接服务：请检查网络或跨域配置。', null), 'async');
    expect(globalError.detail).toContain('跨域');
    expect(globalError.code).toBeNull();
  });

  it('reports unknown render and async failures with generic readable text', () => {
    reportGlobalError(new Error('secret internal detail'), 'render');
    expect(globalError.detail).toBe('页面渲染出现错误，请刷新页面重试。');
    expect(globalError.detail).not.toContain('secret');
    expect(globalError.code).toBe('CLIENT-RENDER-001');

    reportGlobalError('boom', 'async');
    expect(globalError.detail).toContain('未处理的异步错误');
    expect(globalError.code).toBe('CLIENT-ASYNC-001');
  });

  it('ignores abort errors', () => {
    const abort = new Error('aborted');
    abort.name = 'AbortError';
    reportGlobalError(abort, 'async');
    expect(globalError.detail).toBeNull();
  });

  it('installs Vue error handler and window listeners', () => {
    const handler: { value?: (error: unknown) => void } = {};
    const app = { config: { errorHandler: undefined as unknown } };
    installGlobalErrorHandler(app as never);
    expect(typeof app.config.errorHandler).toBe('function');
    (app.config.errorHandler as (error: unknown) => void)(new Error('render'));
    expect(globalError.detail).toContain('页面渲染出现错误');
    clearGlobalError();

    window.dispatchEvent(new PromiseRejectionEvent('unhandledrejection', {
      promise: Promise.resolve(),
      reason: new ApiError(0, 'CLIENT-NETWORK-001', '无法连接服务：请检查网络连接，或确认服务地址与跨域（CORS）配置。', null),
    }));
    expect(globalError.detail).toContain('跨域');
    handler.value = undefined;
  });
});
