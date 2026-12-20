package com.docqa.agentgateway.dto;

/** 主密钥轮换后重新加密凭据的结果；只返回计数，不返回任何密文或明文。 */
public record CredentialRotationData(int scanned, int reencrypted, int alreadyCurrent) {
}
