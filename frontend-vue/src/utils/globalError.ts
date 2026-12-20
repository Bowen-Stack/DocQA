import { reactive, type App } from 'vue';
import { ApiError, NETWORK_ERROR_CODE } from '../api/errors';

export interface GlobalErrorState {
  detail: string | null;
  code: string | null;
  traceId: string | null;
}

/** 全局错误提示的唯一状态：App.vue 渲染，main.ts 的处理器与 window 监听写入。 */
export const globalError = reactive<GlobalErrorState>({
  detail: null,
  code: null,
  traceId: null,
});

function isAbortLike(error: unknown): boolean {
  return (error as { name?: string } | null)?.name === 'AbortError';
}

/**
 * 把未捕获的渲染错误或异步错误转成统一的可见提示。
 * 不向控制台输出原始错误（前端红线禁止浏览器日志），也不回显可能含敏感信息的未知异常文本。
 */
export function reportGlobalError(error: unknown, source: 'render' | 'async' | 'window'): void {
  if (isAbortLike(error)) {
    return;
  }
  if (error instanceof ApiError) {
    globalError.detail = error.detail;
    globalError.code = error.code === NETWORK_ERROR_CODE ? null : error.code;
    globalError.traceId = error.traceId;
    return;
  }
  const fallback =
    source === 'render'
      ? '页面渲染出现错误，请刷新页面重试。'
      : source === 'window'
        ? '页面发生脚本错误，请刷新页面重试。'
        : '发生未处理的异步错误，请刷新页面或稍后重试。';
  globalError.detail = fallback;
  globalError.code = source === 'render' ? 'CLIENT-RENDER-001' : 'CLIENT-ASYNC-001';
  globalError.traceId = null;
}

export function clearGlobalError(): void {
  globalError.detail = null;
  globalError.code = null;
  globalError.traceId = null;
}

/** 在 app.mount 之前调用：安装 Vue 渲染错误处理器与 window 级异步错误监听。 */
export function installGlobalErrorHandler(app: App): void {
  app.config.errorHandler = (error) => {
    reportGlobalError(error, 'render');
  };
  window.addEventListener('unhandledrejection', (event) => {
    reportGlobalError(event.reason, 'async');
  });
  window.addEventListener('error', (event) => {
    if (event.error !== undefined && event.error !== null) {
      reportGlobalError(event.error, 'window');
    }
  });
}
