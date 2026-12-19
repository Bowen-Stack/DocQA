package com.docqa.user.config;

import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * 注册模式配置（{@code docqa.registration.mode}）。
 *
 * <p>兼容性约定：未显式配置（属性缺省或为空串）时完全沿用旧开关
 * {@code docqa.auth.self-registration-enabled}——打开即 {@code open}、关闭即 {@code closed}，
 * 现有部署升级后行为不变。只有显式给出 {@code closed / invite / open} 时才覆盖旧开关；
 * 非法取值在绑定阶段直接失败，避免拼写错误静默退回旧开关。
 */
@ConfigurationProperties(prefix = "docqa.registration")
public class RegistrationProperties {

    private String mode;

    public String getMode() {
        return mode;
    }

    public void setMode(String mode) {
        if (mode == null || mode.isBlank()) {
            this.mode = null;
            return;
        }
        this.mode = RegistrationMode.parseConfig(mode).wireValue();
    }

    public boolean isExplicit() {
        return mode != null;
    }

    public RegistrationMode effectiveMode(AuthProperties authProperties) {
        if (mode != null) {
            return RegistrationMode.fromWire(mode);
        }
        return authProperties.isSelfRegistrationEnabled()
                ? RegistrationMode.OPEN
                : RegistrationMode.CLOSED;
    }
}