from __future__ import annotations

import pytest
from pydantic import SecretStr

import docqa_ai.config as config_module
import docqa_ai.logging_setup as logging_setup
import docqa_ai.tracing as tracing_module
from docqa_ai.parse_worker import vector_worker, worker
from tests.conftest import make_settings

PRODUCTION_ENV_NAMES = ("DOCQA_ENV", "APP_ENV", "SPRING_PROFILES_ACTIVE", "DOCQA_AI_ENVIRONMENT")
VALID_PG_DSN = "postgresql://docqa:test-pg-password@127.0.0.1:5432/docqa_vec"
VALID_REDIS_URL = "redis://:test-redis-password@127.0.0.1:6379/0"
PLACEHOLDER_PG_DSN = "postgresql://docqa:CHANGE_ME_PG_PASSWORD@127.0.0.1:5432/docqa_vec"
PLACEHOLDER_REDIS_URL = "redis://:CHANGE_ME_REDIS_PASSWORD@127.0.0.1:6379/0"


class ReachedTracing(Exception):
    """Sentinel raised once a worker passes the startup guard."""


def _clear_environment_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in PRODUCTION_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _configure_worker_env(monkeypatch: pytest.MonkeyPatch, *, production: bool) -> None:
    _clear_environment_signals(monkeypatch)
    if production:
        monkeypatch.setenv("DOCQA_ENV", "prod")
    else:
        monkeypatch.setenv("DOCQA_AI_ENVIRONMENT", "dev")
    monkeypatch.setattr(logging_setup, "configure_logging", lambda *args, **kwargs: None)

    def _reached_tracing(*args: object, **kwargs: object) -> object:
        raise ReachedTracing

    monkeypatch.setattr(tracing_module, "build_tracing", _reached_tracing)


def _parse_worker_settings(**overrides: object):
    base: dict[str, object] = {
        "mq_enabled": True,
        "minio_enabled": True,
        "pg_dsn": VALID_PG_DSN,
        "redis_url": VALID_REDIS_URL,
        "minio_access_key": SecretStr("test-minio-access-key"),
        "minio_secret_key": SecretStr("test-minio-secret-key"),
    }
    base.update(overrides)
    return make_settings(**base)


def _vector_worker_settings(**overrides: object):
    base: dict[str, object] = {
        "mq_enabled": True,
        "pg_dsn": VALID_PG_DSN,
        "redis_url": VALID_REDIS_URL,
    }
    base.update(overrides)
    return make_settings(**base)


def _patch_parse_worker(monkeypatch: pytest.MonkeyPatch, settings: object) -> None:
    monkeypatch.setattr(worker, "Settings", lambda: settings)


def _patch_vector_worker(monkeypatch: pytest.MonkeyPatch, settings: object) -> None:
    monkeypatch.setattr(config_module, "Settings", lambda: settings)


@pytest.mark.parametrize(
    ("overrides", "expected_name", "placeholder"),
    [
        ({"pg_dsn": PLACEHOLDER_PG_DSN}, "DOCQA_AI_PG_DSN", "CHANGE_ME_PG_PASSWORD"),
        ({"redis_url": PLACEHOLDER_REDIS_URL}, "DOCQA_AI_REDIS_URL", "CHANGE_ME_REDIS_PASSWORD"),
        (
            {"minio_access_key": SecretStr("CHANGE_ME_MINIO_ACCESS_KEY")},
            "DOCQA_AI_MINIO_ACCESS_KEY",
            "CHANGE_ME_MINIO_ACCESS_KEY",
        ),
        (
            {"minio_secret_key": SecretStr("CHANGE_ME_MINIO_SECRET_KEY")},
            "DOCQA_AI_MINIO_SECRET_KEY",
            "CHANGE_ME_MINIO_SECRET_KEY",
        ),
    ],
)
def test_parse_worker_refuses_to_start_with_placeholders_in_production(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    expected_name: str,
    placeholder: str,
) -> None:
    _configure_worker_env(monkeypatch, production=True)
    _patch_parse_worker(monkeypatch, _parse_worker_settings(**overrides))

    assert worker.main() == 2

    captured = capsys.readouterr()
    assert "parse worker refused to start" in captured.err
    assert expected_name in captured.err
    assert placeholder not in captured.err


def test_parse_worker_starts_with_valid_values_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_worker_env(monkeypatch, production=True)
    _patch_parse_worker(monkeypatch, _parse_worker_settings())

    with pytest.raises(ReachedTracing):
        worker.main()


def test_parse_worker_ignores_placeholders_in_non_production(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_worker_env(monkeypatch, production=False)
    _patch_parse_worker(
        monkeypatch,
        _parse_worker_settings(
            pg_dsn=PLACEHOLDER_PG_DSN,
            redis_url=PLACEHOLDER_REDIS_URL,
            minio_access_key=SecretStr("CHANGE_ME_MINIO_ACCESS_KEY"),
            minio_secret_key=SecretStr("CHANGE_ME_MINIO_SECRET_KEY"),
        ),
    )

    with pytest.raises(ReachedTracing):
        worker.main()


@pytest.mark.parametrize(
    ("overrides", "expected_name", "placeholder"),
    [
        ({"pg_dsn": PLACEHOLDER_PG_DSN}, "DOCQA_AI_PG_DSN", "CHANGE_ME_PG_PASSWORD"),
        ({"redis_url": PLACEHOLDER_REDIS_URL}, "DOCQA_AI_REDIS_URL", "CHANGE_ME_REDIS_PASSWORD"),
    ],
)
def test_vector_worker_refuses_to_start_with_placeholders_in_production(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object],
    expected_name: str,
    placeholder: str,
) -> None:
    _configure_worker_env(monkeypatch, production=True)
    _patch_vector_worker(monkeypatch, _vector_worker_settings(**overrides))

    assert vector_worker.main() == 2

    captured = capsys.readouterr()
    assert "vector worker refused to start" in captured.err
    assert expected_name in captured.err
    assert placeholder not in captured.err


def test_vector_worker_does_not_require_minio_or_api_credentials_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_worker_env(monkeypatch, production=True)
    _patch_vector_worker(
        monkeypatch,
        _vector_worker_settings(
            minio_access_key=SecretStr("CHANGE_ME_MINIO_ACCESS_KEY"),
            minio_secret_key=SecretStr("CHANGE_ME_MINIO_SECRET_KEY"),
        ),
    )

    with pytest.raises(ReachedTracing):
        vector_worker.main()


def test_vector_worker_ignores_placeholders_in_non_production(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_worker_env(monkeypatch, production=False)
    _patch_vector_worker(
        monkeypatch,
        _vector_worker_settings(pg_dsn=PLACEHOLDER_PG_DSN, redis_url=PLACEHOLDER_REDIS_URL),
    )

    with pytest.raises(ReachedTracing):
        vector_worker.main()
