from __future__ import annotations

import os
from urllib.parse import unquote, urlsplit

from docqa_ai.config import Settings

PRODUCTION_ENV_NAMES = ("DOCQA_ENV", "APP_ENV", "SPRING_PROFILES_ACTIVE", "DOCQA_AI_ENVIRONMENT")
NON_PRODUCTION_VALUES = frozenset({"dev", "local", "test", "development", "testing", "ci"})
# 示例配置（ops/env/local.env.example）里的占位值全部以 CHANGE_ME 开头。
# 只按“空值 + 该占位前缀”判定，不做强度评分，避免误伤真实高熵密钥。
PLACEHOLDER_PREFIX = "CHANGE_ME"


def runs_in_production() -> bool:
    """默认最严：只有显式声明 dev/local/test 才放宽，未设置任何信号一律按生产处理。

    反转前是「含 prod 才算生产」，而全仓没有任何地方设置这四个环境变量，
    导致按仓库自带配置启动时 8000 端口对所有网卡零鉴权。
    """
    for name in PRODUCTION_ENV_NAMES:
        raw = os.getenv(name, "")
        if raw and any(part.strip().lower() in NON_PRODUCTION_VALUES for part in raw.split(",")):
            return False
    return True


def is_placeholder_secret(value: str) -> bool:
    return value.strip().startswith(PLACEHOLDER_PREFIX)


def secret_problem(name: str, value: str, *, required: bool = True) -> str | None:
    """生产密钥判据：空值（必填项）或示例占位前缀，仅此两种；错误信息不回显密钥本身。"""
    stripped = value.strip()
    if not stripped:
        if not required:
            return None
        return f"{name} is not configured in production; set it to a high-entropy secret"
    if stripped.startswith(PLACEHOLDER_PREFIX):
        return f"{name} still uses the example placeholder value (CHANGE_ME*); replace it with a high-entropy secret"
    return None


def url_password_problem(name: str, url: str) -> str | None:
    """校验 DSN / Redis URL 里内嵌的口令：必须存在且不是示例占位值。"""
    if not url.strip():
        return f"{name} is not configured in production; set it with a non-empty password"
    try:
        password = urlsplit(url).password
    except ValueError:
        password = None
    decoded = unquote(password or "")
    if not decoded.strip():
        return f"{name} must include a non-empty password in production"
    if decoded.strip().startswith(PLACEHOLDER_PREFIX):
        return (
            f"{name} password still uses the example placeholder value (CHANGE_ME*); "
            "replace it with a high-entropy secret"
        )
    return None


def production_secret_problems(
    settings: Settings,
    *,
    internal_credentials: bool = True,
    cred_master_key: bool = True,
    minio: bool = True,
    pg_dsn: bool = True,
    redis_url: bool = True,
) -> list[str]:
    """收集生产环境下的密钥问题；调用方按服务实际使用的配置项选择检查范围。"""
    problems: list[str] = []
    if internal_credentials:
        internal_token = settings.internal_token.get_secret_value()
        hmac_secret = settings.internal_hmac_secret.get_secret_value()
        if not internal_token.strip() and not hmac_secret.strip():
            problems.append(
                "DOCQA_AI_INTERNAL_TOKEN or DOCQA_AI_INTERNAL_HMAC_SECRET is not configured in production; "
                "set at least one to a high-entropy secret"
            )
        else:
            for name, value in (
                ("DOCQA_AI_INTERNAL_TOKEN", internal_token),
                ("DOCQA_AI_INTERNAL_HMAC_SECRET", hmac_secret),
            ):
                problem = secret_problem(name, value, required=False)
                if problem is not None:
                    problems.append(problem)
    if cred_master_key:
        problem = secret_problem("DOCQA_CRED_MASTER_KEY", settings.cred_master_key.get_secret_value())
        if problem is not None:
            problems.append(problem)
        for previous in settings.cred_previous_key_entries:
            problem = secret_problem("DOCQA_CRED_MASTER_KEY_PREVIOUS", previous, required=False)
            if problem is not None:
                problems.append(problem)
    if minio:
        for name, value in (
            ("DOCQA_AI_MINIO_ACCESS_KEY", settings.minio_access_key.get_secret_value()),
            ("DOCQA_AI_MINIO_SECRET_KEY", settings.minio_secret_key.get_secret_value()),
        ):
            problem = secret_problem(name, value)
            if problem is not None:
                problems.append(problem)
    if pg_dsn:
        problem = url_password_problem("DOCQA_AI_PG_DSN (DOCQA_PG_DSN)", settings.pg_dsn)
        if problem is not None:
            problems.append(problem)
    if redis_url:
        problem = url_password_problem("DOCQA_AI_REDIS_URL (DOCQA_REDIS_URL)", settings.redis_url)
        if problem is not None:
            problems.append(problem)
    return problems


def production_secret_guard_error(
    settings: Settings,
    *,
    production: bool,
    internal_credentials: bool = True,
    cred_master_key: bool = True,
    minio: bool = True,
    pg_dsn: bool = True,
    redis_url: bool = True,
) -> str | None:
    if not production:
        return None
    problems = production_secret_problems(
        settings,
        internal_credentials=internal_credentials,
        cred_master_key=cred_master_key,
        minio=minio,
        pg_dsn=pg_dsn,
        redis_url=redis_url,
    )
    if not problems:
        return None
    return (
        "production secret guard rejected the configuration: "
        + "; ".join(problems)
        + ". Replace empty or placeholder secrets with high-entropy values, "
        "or set DOCQA_ENV=dev/local for non-production."
    )
