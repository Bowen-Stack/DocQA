"""Upstream model error classification shared by LLM / embedding providers.

The classification is deliberately small and side-effect free: callers pass the upstream
HTTP status and response body, and receive a stable kind string (or None for generic
transport/5xx failures). Raw upstream bodies must never be copied into user-facing
details, audit payloads or logs — only the kind and status may be recorded.
"""

from __future__ import annotations

from typing import Literal

ModelErrorKind = Literal["AUTH_FAILED", "INSUFFICIENT_QUOTA", "RATE_LIMITED", "MODEL_NOT_FOUND"]

MODEL_ERROR_KINDS: frozenset[str] = frozenset({"AUTH_FAILED", "INSUFFICIENT_QUOTA", "RATE_LIMITED", "MODEL_NOT_FOUND"})

_QUOTA_HINTS = (
    "insufficient_quota",
    "insufficient quota",
    "quota exhausted",
    "exhausted quota",
    "insufficient balance",
    "insufficient_balance",
    "balance exhausted",
    "balance_exhausted",
    "billing hard limit",
    "out of credits",
    "arrearage",
    "arrears",
    "余额不足",
    "欠费",
    "额度不足",
    "额度已用尽",
    "额度用尽",
)
_RATE_HINTS = (
    "rate limit",
    "rate_limit",
    "too many requests",
    "throttling",
    "requests per minute",
    "限流",
    "请求过于频繁",
)
_AUTH_HINTS = (
    "invalid_api_key",
    "invalid api key",
    "incorrect api key",
    "authentication failed",
    "unauthorized",
    "permission denied",
    "access denied",
    "鉴权失败",
    "无效的api",
    "无效的 api",
)
_MODEL_NOT_FOUND_HINTS = (
    "model_not_found",
    "model not found",
    "model does not exist",
    "unknown model",
    "no such model",
    "模型不存在",
    "模型未找到",
)


def classify_model_error(status: int, body: str = "") -> ModelErrorKind | None:
    """Map one upstream failure to a stable model-error kind.

    401/403 -> AUTH_FAILED; 402 -> INSUFFICIENT_QUOTA; 404 -> MODEL_NOT_FOUND.
    429 is split by explicit quota/balance wording (some providers return 429 for arrears),
    otherwise RATE_LIMITED. Body keywords also upgrade 400-class billing/auth failures.
    """

    text = (body or "").lower()
    if any(hint in text for hint in _MODEL_NOT_FOUND_HINTS):
        return "MODEL_NOT_FOUND"
    if any(hint in text for hint in _QUOTA_HINTS):
        return "INSUFFICIENT_QUOTA"
    if status in (401, 403):
        return "AUTH_FAILED"
    if status == 402:
        return "INSUFFICIENT_QUOTA"
    if status == 404:
        return "MODEL_NOT_FOUND"
    if status == 429:
        return "RATE_LIMITED"
    if any(hint in text for hint in _AUTH_HINTS):
        return "AUTH_FAILED"
    if any(hint in text for hint in _RATE_HINTS):
        return "RATE_LIMITED"
    return None


class ModelCallFailure(Exception):
    """A classified upstream model error raised out of retrieval/embedding providers."""

    def __init__(self, kind: ModelErrorKind, *, upstream_status: int | None = None) -> None:
        super().__init__(kind)
        self.upstream_error_kind = kind
        self.upstream_status = upstream_status
