from __future__ import annotations

import enum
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


class SecretProblem(enum.Enum):
    """密钥配置问题的种类。说明文字是固定模板，只填入配置项名称，绝不包含密钥本身."""

    MISSING = "{name} is not configured in production; set it to a high-entropy secret"
    MISSING_AT_LEAST_ONE = "{name} is not configured in production; set at least one to a high-entropy secret"
    PLACEHOLDER = "{name} still uses the example placeholder value (CHANGE_ME*); replace it with a high-entropy secret"
    URL_MISSING = "{name} is not configured in production; set it with a non-empty password"
    URL_PASSWORD_MISSING = "{name} must include a non-empty password in production"
    URL_PASSWORD_PLACEHOLDER = (
        "{name} password still uses the example placeholder value (CHANGE_ME*); replace it with a high-entropy secret"
    )


_INTERNAL_TOKEN = "DOCQA_AI_INTERNAL_TOKEN"
_INTERNAL_HMAC_SECRET = "DOCQA_AI_INTERNAL_HMAC_SECRET"
_CRED_MASTER_KEY = "DOCQA_CRED_MASTER_KEY"
_CRED_MASTER_KEY_PREVIOUS = "DOCQA_CRED_MASTER_KEY_PREVIOUS"
_MINIO_ACCESS_KEY = "DOCQA_AI_MINIO_ACCESS_KEY"
_MINIO_SECRET_KEY = "DOCQA_AI_MINIO_SECRET_KEY"
_PG_DSN = "DOCQA_AI_PG_DSN (DOCQA_PG_DSN)"
_REDIS_URL = "DOCQA_AI_REDIS_URL (DOCQA_REDIS_URL)"


def is_placeholder_secret(value: str) -> bool:
    return value.strip().startswith(PLACEHOLDER_PREFIX)


def _is_blank(value: str) -> bool:
    return not value.strip()


def _url_password(url: str) -> str:
    """取出 DSN / Redis URL 里内嵌的口令（解码后）；URL 非法时按空口令处理."""
    try:
        password = urlsplit(url).password
    except ValueError:
        return ""
    return unquote(password or "")


def production_secret_problems(
    settings: Settings,
    *,
    internal_credentials: bool = True,
    cred_master_key: bool = True,
    minio: bool = True,
    pg_dsn: bool = True,
    redis_url: bool = True,
) -> list[tuple[str, SecretProblem]]:
    """收集生产环境下的密钥问题，返回（配置项名称, 问题种类）；调用方按服务实际使用的配置项选择检查范围.

    判定只用到“是否为空”“是否以占位前缀开头”这类是/否结果；追加到清单里的始终是
    固定的配置项名称和问题种类，密钥的值不会进入清单，也就不会进入任何一条输出信息。
    """
    problems: list[tuple[str, SecretProblem]] = []

    def check(name: str, value: str, *, required: bool) -> None:
        if _is_blank(value):
            if required:
                problems.append((name, SecretProblem.MISSING))
        elif is_placeholder_secret(value):
            problems.append((name, SecretProblem.PLACEHOLDER))

    def check_url(name: str, url: str) -> None:
        if _is_blank(url):
            problems.append((name, SecretProblem.URL_MISSING))
            return
        password = _url_password(url)
        if _is_blank(password):
            problems.append((name, SecretProblem.URL_PASSWORD_MISSING))
        elif is_placeholder_secret(password):
            problems.append((name, SecretProblem.URL_PASSWORD_PLACEHOLDER))

    if internal_credentials:
        internal_token = settings.internal_token.get_secret_value()
        hmac_secret = settings.internal_hmac_secret.get_secret_value()
        if _is_blank(internal_token) and _is_blank(hmac_secret):
            problems.append((f"{_INTERNAL_TOKEN} or {_INTERNAL_HMAC_SECRET}", SecretProblem.MISSING_AT_LEAST_ONE))
        else:
            check(_INTERNAL_TOKEN, internal_token, required=False)
            check(_INTERNAL_HMAC_SECRET, hmac_secret, required=False)
    if cred_master_key:
        check(_CRED_MASTER_KEY, settings.cred_master_key.get_secret_value(), required=True)
        for previous in settings.cred_previous_key_entries:
            check(_CRED_MASTER_KEY_PREVIOUS, previous, required=False)
    if minio:
        check(_MINIO_ACCESS_KEY, settings.minio_access_key.get_secret_value(), required=True)
        check(_MINIO_SECRET_KEY, settings.minio_secret_key.get_secret_value(), required=True)
    if pg_dsn:
        check_url(_PG_DSN, settings.pg_dsn)
    if redis_url:
        check_url(_REDIS_URL, settings.redis_url)
    return problems


def describe_secret_problems(problems: list[tuple[str, SecretProblem]]) -> list[str]:
    """按固定模板把（配置项名称, 问题种类）转成说明文字；这里不接触任何密钥值."""
    return [problem.value.format(name=name) for name, problem in problems]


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
    problems = describe_secret_problems(
        production_secret_problems(
            settings,
            internal_credentials=internal_credentials,
            cred_master_key=cred_master_key,
            minio=minio,
            pg_dsn=pg_dsn,
            redis_url=redis_url,
        )
    )
    if not problems:
        return None
    return (
        "production secret guard rejected the configuration: "
        + "; ".join(problems)
        + ". Replace empty or placeholder secrets with high-entropy values, "
        "or set DOCQA_ENV=dev/local for non-production."
    )
