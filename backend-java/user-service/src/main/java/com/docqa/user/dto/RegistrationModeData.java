package com.docqa.user.dto;

import com.docqa.user.config.RegistrationMode;

/** 公开的注册模式视图：只返回模式枚举，不包含开关来源、白名单或任何内部配置。 */
public record RegistrationModeData(RegistrationMode mode) {
}