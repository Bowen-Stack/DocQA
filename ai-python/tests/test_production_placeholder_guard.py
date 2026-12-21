from __future__ import annotations

import base64

import pytest
from pydantic import SecretStr

from docqa_ai.api.main import _startup_guard_error, create_app
from docqa_ai.config import Settings
from tests.conftest import make_settings

VALID_INTERNAL_TOKEN = "test-internal-token-7f3a9c"
VALID_HMAC_SECRET = "test-internal-hmac-4d8e2b"
VALID_CRED_MASTER_KEY = base64.b64encode(bytes(range(32))).decode()
VALID_PG_DSN = "postgresql://docqa:test-pg-password-8b2e@127.0.0.1:5432/docqa_vec"
VALID_REDIS_URL = "redis://:test-redis-password-4c1d@127.0.0.1:6379/0"
VALID_MINIO_ACCESS_KEY = "test-minio-access-key-91aa"
VALID_MINIO_SECRET_KEY = "test-minio-secret-key-52bb"


def _production_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "environment": "prod",
        "internal_token": SecretStr(VALID_INTERNAL_TOKEN),
        "pg_dsn": VALID_PG_DSN,
        "redis_url": VALID_REDIS_URL,
        "minio_access_key": SecretStr(VALID_MINIO_ACCESS_KEY),
        "minio_secret_key": SecretStr(VALID_MINIO_SECRET_KEY),
        "cred_master_key": SecretStr(VALID_CRED_MASTER_KEY),
    }
    base.update(overrides)
    return make_settings(**base)


def _guard_error(settings: Settings) -> str | None:
    return _startup_guard_error(settings, production=True)


@pytest.mark.parametrize(
    ("overrides", "expected_name"),
    [
        ({"internal_token": SecretStr("CHANGE_ME_REPLACE_WITH_A_RANDOM_SECRET")}, "DOCQA_AI_INTERNAL_TOKEN"),
        (
            {
                "internal_token": SecretStr(""),
                "internal_hmac_secret": SecretStr("CHANGE_ME_HMAC_SECRET"),
            },
            "DOCQA_AI_INTERNAL_HMAC_SECRET",
        ),
        ({"cred_master_key": SecretStr("CHANGE_ME_MASTER_KEY")}, "DOCQA_CRED_MASTER_KEY"),
        ({"cred_master_key_previous": "CHANGE_ME_PREVIOUS_KEY"}, "DOCQA_CRED_MASTER_KEY_PREVIOUS"),
        (
            {"pg_dsn": "postgresql://docqa:CHANGE_ME_PG_PASSWORD@127.0.0.1:5432/docqa_vec"},
            "DOCQA_AI_PG_DSN",
        ),
        ({"redis_url": "redis://:CHANGE_ME_REDIS_PASSWORD@127.0.0.1:6379/0"}, "DOCQA_AI_REDIS_URL"),
        ({"minio_access_key": SecretStr("CHANGE_ME_MINIO_ACCESS_KEY")}, "DOCQA_AI_MINIO_ACCESS_KEY"),
        ({"minio_secret_key": SecretStr("CHANGE_ME_MINIO_SECRET_KEY")}, "DOCQA_AI_MINIO_SECRET_KEY"),
    ],
)
def test_production_rejects_example_placeholders(overrides: dict[str, object], expected_name: str) -> None:
    error = _guard_error(_production_settings(**overrides))
    assert error is not None
    assert expected_name in error
    assert "high-entropy" in error


@pytest.mark.parametrize(
    ("overrides", "expected_name"),
    [
        ({"internal_token": SecretStr(""), "internal_hmac_secret": SecretStr("")}, "DOCQA_AI_INTERNAL_TOKEN"),
        ({"cred_master_key": SecretStr("")}, "DOCQA_CRED_MASTER_KEY"),
        ({"pg_dsn": ""}, "DOCQA_AI_PG_DSN"),
        ({"pg_dsn": "postgresql://docqa@127.0.0.1:5432/docqa_vec"}, "DOCQA_AI_PG_DSN"),
        ({"redis_url": ""}, "DOCQA_AI_REDIS_URL"),
        ({"redis_url": "redis://127.0.0.1:6379/0"}, "DOCQA_AI_REDIS_URL"),
        ({"minio_access_key": SecretStr("")}, "DOCQA_AI_MINIO_ACCESS_KEY"),
        ({"minio_secret_key": SecretStr("")}, "DOCQA_AI_MINIO_SECRET_KEY"),
    ],
)
def test_production_rejects_empty_secrets(overrides: dict[str, object], expected_name: str) -> None:
    error = _guard_error(_production_settings(**overrides))
    assert error is not None
    assert expected_name in error


def test_production_accepts_non_placeholder_values() -> None:
    assert _guard_error(_production_settings()) is None


def test_production_accepts_an_hmac_only_internal_credential() -> None:
    settings = _production_settings(internal_token=SecretStr(""), internal_hmac_secret=SecretStr(VALID_HMAC_SECRET))
    assert _guard_error(settings) is None


@pytest.mark.parametrize("environment", ["dev", "test"])
def test_non_production_accepts_placeholders(environment: str) -> None:
    settings = make_settings(
        environment=environment,
        internal_token=SecretStr("CHANGE_ME_REPLACE_WITH_A_RANDOM_SECRET"),
        cred_master_key=SecretStr("CHANGE_ME_MASTER_KEY"),
        pg_dsn="postgresql://docqa:CHANGE_ME_PG_PASSWORD@127.0.0.1:5432/docqa_vec",
        redis_url="redis://:CHANGE_ME_REDIS_PASSWORD@127.0.0.1:6379/0",
        minio_access_key=SecretStr("CHANGE_ME_MINIO_ACCESS_KEY"),
        minio_secret_key=SecretStr("CHANGE_ME_MINIO_SECRET_KEY"),
    )
    assert _startup_guard_error(settings, production=False) is None


def test_create_app_fails_startup_guard_on_placeholder_in_production() -> None:
    placeholder = "CHANGE_ME_REPLACE_WITH_A_RANDOM_SECRET"
    app = create_app(
        _production_settings(internal_token=SecretStr(placeholder)),
        agent_service=object(),  # type: ignore[arg-type]
    )
    assert app.state.startup_guard_error is not None
    assert "DOCQA_AI_INTERNAL_TOKEN" in app.state.startup_guard_error
    assert placeholder not in app.state.startup_guard_error


def test_create_app_passes_startup_guard_with_valid_production_secrets() -> None:
    app = create_app(_production_settings(), agent_service=object())  # type: ignore[arg-type]
    assert app.state.startup_guard_error is None
