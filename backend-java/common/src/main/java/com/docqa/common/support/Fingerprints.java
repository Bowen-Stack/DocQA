package com.docqa.common.support;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;

/**
 * 各服务 Fingerprints 工具的纯实现，统一收敛在 common。
 *
 * <p>各服务原先各自复制了同一份 SHA-256 十六进制工具；这里作为唯一实现，
 * 各服务保留同名薄委托类，调用点、包路径、方法签名一律不变。
 */
public final class Fingerprints {

    private Fingerprints() {
    }

    public static String sha256(String value) {
        return sha256(value.getBytes(StandardCharsets.UTF_8));
    }

    public static String sha256(byte[] value) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(digest.digest(value));
        } catch (NoSuchAlgorithmException ex) {
            throw new IllegalStateException("SHA-256 is not available", ex);
        }
    }
}
