package com.docqa.agentgateway.dto;

/** 探测失败原因；与 AgentFlow 的 CONN-* 语义对齐，但用 DocQA 自己的枚举名。 */
public enum ModelProbeFailure {
    /** 端点返回 401/403：API Key 无效、过期或没有该模型的权限。 */
    AUTH_FAILED,
    /** 端点返回 402 或余额不足错误：账户余额或额度已用尽。 */
    INSUFFICIENT_QUOTA,
    /** 端点返回 429：模型服务限流。 */
    RATE_LIMITED,
    /** 端点返回 404 或模型不存在：Base URL 路径或模型名称不对。 */
    MODEL_NOT_FOUND,
    /** 端点返回其它 4xx：多半是请求参数或模型名称不对。 */
    HTTP_4XX,
    /** 端点返回 5xx：对端暂不可用。 */
    HTTP_5XX,
    /** 连接建立不上（拒绝、DNS 失败、网络不可达）。 */
    UNREACHABLE,
    /** 超过探测超时。 */
    TIMEOUT,
    /** 通了但不是 OpenAI 兼容形态（/models 没给出模型列表）。 */
    NOT_OPENAI_COMPATIBLE,
    /** 出网被白名单或私网判定拦下。 */
    EGRESS_BLOCKED,
    /** 这条连接还没录入 API Key。 */
    CREDENTIAL_MISSING,
    /** 密文解不开（主密钥轮换后旧密钥未保留、或行被搬动过）：需要重新录入 Key。 */
    CREDENTIAL_UNREADABLE
}
