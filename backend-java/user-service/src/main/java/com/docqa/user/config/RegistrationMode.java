package com.docqa.user.config;

import com.fasterxml.jackson.annotation.JsonCreator;
import com.fasterxml.jackson.annotation.JsonValue;
import java.util.Locale;

/**
 * 注册模式：{@code closed} 拒绝注册，{@code invite} 必须携带有效邀请码，{@code open} 开放注册。
 *
 * <p>线上 JSON 与配置枚举值统一使用小写，和 {@code docqa.registration.mode} 的取值一致，
 * 避免运维在配置文件里写 {@code invite}、接口里却看到 {@code INVITE} 的认知错位。
 */
public enum RegistrationMode {
    CLOSED("closed"),
    INVITE("invite"),
    OPEN("open");

    private final String wireValue;

    RegistrationMode(String wireValue) {
        this.wireValue = wireValue;
    }

    @JsonValue
    public String wireValue() {
        return wireValue;
    }

    @JsonCreator
    public static RegistrationMode fromWire(String raw) {
        return parseConfig(raw);
    }

    public static RegistrationMode parseConfig(String raw) {
        if (raw == null || raw.isBlank()) {
            throw new IllegalArgumentException("registration mode must be one of closed, invite, open");
        }
        return switch (raw.trim().toLowerCase(Locale.ROOT)) {
            case "closed" -> CLOSED;
            case "invite" -> INVITE;
            case "open" -> OPEN;
            default -> throw new IllegalArgumentException(
                    "registration mode must be one of closed, invite, open");
        };
    }
}