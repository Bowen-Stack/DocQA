import type { ModelProbeFailure } from '../types/modelConnections';

/**
 * 模型连接向导的纯函数助手。
 *
 * 厂商预设目录由服务端下发（`GET /admin/ai/model-connections/presets`），不在前端硬编码：
 * 前端红线禁止生产源码出现绝对服务地址，厂商端点属于同一类字面量。
 * 这里只放不含任何地址的展示与合并逻辑。
 */

/** 从 Base URL 推导主机名，用于展示与出网提示；解析失败返回空串而不是抛错。 */
export function hostOf(baseUrl: string): string {
  try {
    return new URL(baseUrl).hostname;
  } catch {
    return '';
  }
}

/**
 * 与后端出网策略一致：公网主机必须使用 https，明文 http 仅允许 localhost 或内网地址。
 * 只做语法级判断，不解析 DNS（真正的 SSRF / 出网白名单校验在服务端）。
 */
export function isLocalOrPrivateHost(rawHostname: string): boolean {
  const host = rawHostname.toLowerCase().replace(/^\[|\]$/g, '');
  if (host === 'localhost') {
    return true;
  }
  const v4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (v4 !== null) {
    const octets = v4.slice(1).map(Number);
    if (octets.some((value) => value > 255)) {
      return false;
    }
    const [a, b] = octets as [number, number, number, number];
    return (
      a === 127
      || a === 10
      || (a === 172 && b >= 16 && b <= 31)
      || (a === 192 && b === 168)
      || (a === 169 && b === 254)
      || a === 0
    );
  }
  if (host.includes(':')) {
    return host === '::1' || host.startsWith('fc') || host.startsWith('fd') || /^fe[89ab]/.test(host);
  }
  return false;
}

/** 校验 Base URL 的协议与出网口径；返回可直接展示的错误文案，合法时返回 null。 */
export function baseUrlPolicyError(baseUrl: string): string | null {
  let parsed: URL;
  try {
    parsed = new URL(baseUrl);
  } catch {
    return 'Base URL 不是合法的 URL';
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return 'Base URL 只支持 http/https';
  }
  if (!parsed.hostname) {
    return 'Base URL 缺少主机名';
  }
  if (parsed.username || parsed.password) {
    return 'Base URL 不得内嵌账号口令';
  }
  if (parsed.protocol === 'http:' && !isLocalOrPrivateHost(parsed.hostname)) {
    return '公网地址必须使用 HTTPS；明文 http 仅允许 localhost 或内网地址';
  }
  return null;
}

/** 探测成功时统一给出「可以连接」结论与可用模型清单。 */
export function probeSuccessMessage(models: string[]): string {
  return models.length > 0 ? `可以连接，可用模型：${models.join('、')}` : '可以连接。';
}

/** 合并手填清单与探测结果，去重且保持「先填的优先」顺序。 */
export function mergeModels(...groups: string[][]): string[] {
  const seen = new Set<string>();
  for (const group of groups) {
    for (const m of group) {
      const trimmed = m.trim();
      if (trimmed) seen.add(trimmed);
    }
  }
  return [...seen];
}

/** 探测失败原因翻成人话：这些错误多半是填错了，不该只甩一个内部枚举名。 */
export function probeFailureMessage(reason: ModelProbeFailure | null, detail: string | null): string {
  switch (reason) {
    case 'INVALID_CREDENTIAL':
      return '密钥无效：端点拒绝了该 API Key，请检查 Key 是否正确、过期或被吊销';
    case 'INSUFFICIENT_QUOTA':
      return '余额或额度不足：请检查服务商账户余额与配额';
    case 'MODEL_NOT_FOUND':
      return '模型不存在：端点可达但找不到该模型，请检查模型名或账号是否已开通';
    case 'HTTP_4XX':
      return '端点拒绝了请求，检查 Base URL 路径与 API Key';
    case 'HTTP_5XX':
      return '端点暂时不可用，稍后重试';
    case 'UNREACHABLE':
      return '端点连接不上，检查 Base URL 与出网环境';
    case 'TIMEOUT':
      return '请求超时，检查网络或换一个端点';
    case 'NOT_OPENAI_COMPATIBLE':
      return '端点不像 OpenAI 兼容服务（/models 没有返回模型列表）';
    case 'EGRESS_BLOCKED':
      return '出网被策略拦截，检查主机白名单与服务端放行开关';
    case 'CREDENTIAL_MISSING':
      return '还没有保存 API Key';
    case 'CREDENTIAL_UNREADABLE':
      return '凭据无法解密，请重新录入 API Key（主密钥轮换后需保留旧密钥）';
    default:
      return detail ?? '连接失败';
  }
}

/** 探测状态的三态文案：`UNKNOWN` 是「从未探测」，不是「探测失败」。 */
export function probeStatusLabel(status: string): string {
  switch (status) {
    case 'OK':
      return '探测通过';
    case 'FAILED':
      return '探测失败';
    default:
      return '从未探测';
  }
}
