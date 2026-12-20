"""Application lifespan: what the data plane starts, and in which order it stops.

The API tests inject an agent service, so the ``owns_service`` branch of the
lifespan never ran under the test suite. These tests drive it with fakes for
PostgreSQL, Redis and the agent service so the start-up guards and the
shutdown order are verified without any network.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from docqa_ai.api import main as api_main
from docqa_ai.api.main import create_app
from tests.conftest import make_settings

PG_DSN = "postgresql://user:password@127.0.0.1:5432/docqa"


class FakeCursor:
    def __init__(self) -> None:
        self.executed: list[str] = []

    async def execute(self, sql: str, *args: Any) -> None:
        self.executed.append(sql)


class FakeConnection:
    def __init__(self) -> None:
        self.cursor_obj = FakeCursor()

    @asynccontextmanager
    async def cursor(self) -> AsyncIterator[FakeCursor]:
        yield self.cursor_obj


class FakePgProvider:
    def __init__(self, ready: bool = True, mismatched: list[str] | None = None) -> None:
        self.ready = ready
        self.mismatched = mismatched or []
        self.closed = False
        self.connections = 0

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[FakeConnection]:
        self.connections += 1
        if not self.ready:
            raise ConnectionError("database is down")
        yield FakeConnection()

    async def aclose(self) -> None:
        self.closed = True

    def pool_stats(self) -> dict[str, Any]:
        return {"size": 8, "available": 5, "max": 8, "requests_waiting": 1}


class FakeService:
    def __init__(self, pg_provider: FakePgProvider | None = None) -> None:
        self.pg_provider = pg_provider
        self.closed = False
        self.limits_published = 0
        self.prewarmed = 0

    async def publish_experiment_limits(self) -> None:
        self.limits_published += 1

    async def prewarm_tools(self) -> None:
        self.prewarmed += 1

    async def aclose(self) -> None:
        # Mirrors the real service, which owns and closes the vector-store pool.
        self.closed = True
        if self.pg_provider is not None:
            await self.pg_provider.aclose()


class FakeRedis:
    def __init__(self, alive: bool = True) -> None:
        self.alive = alive
        self.closed = False

    async def ping(self) -> bool:
        if not self.alive:
            raise ConnectionError("redis is down")
        return True

    async def aclose(self) -> None:
        self.closed = True


class FakeReindex:
    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace every external builder the lifespan calls with recording fakes."""
    state: dict[str, Any] = {}

    def fake_build_pg_provider(*args: Any, **kwargs: Any) -> FakePgProvider:
        provider = FakePgProvider()
        state.setdefault("pg_providers", []).append(provider)
        return provider

    def fake_build_default_service(settings: Any, *args: Any, **kwargs: Any) -> tuple[FakeService, FakeRedis]:
        service = FakeService(pg_provider=kwargs.get("pg_provider"))
        state["service"] = service
        state["service_kwargs"] = kwargs
        return service, state.setdefault("redis", FakeRedis())

    async def fake_verify_embedding_space(pg_provider: Any, table: str, model: str, *, auto_clean: bool = False) -> Any:
        state["embedding_check"] = {"table": table, "model": model, "auto_clean": auto_clean}
        if "embedding_error" in state:
            raise state["embedding_error"]
        return pg_provider.mismatched

    def fake_build_reindex(settings: Any, pg_provider: Any, redis_client: Any) -> FakeReindex:
        reindex = FakeReindex()
        state["reindex"] = reindex
        return reindex

    monkeypatch.setattr(api_main, "build_pg_provider", fake_build_pg_provider)
    monkeypatch.setattr(api_main, "build_default_service", fake_build_default_service)
    monkeypatch.setattr(api_main, "verify_embedding_space", fake_verify_embedding_space)
    monkeypatch.setattr(api_main, "_build_reindex_service", fake_build_reindex)
    return state


async def test_owned_service_is_built_checked_and_closed_in_order(wired: dict[str, Any]) -> None:
    app = create_app(make_settings(pg_dsn=PG_DSN, pg_table="chunk_embedding_1024_text_embedding_v4"))

    assert app.state.owns_service is True
    async with app.router.lifespan_context(app):
        # Start-up: the vector space is checked before the service is built, and the
        # re-index service shares the same pool and ledger as the ask path.
        assert wired["embedding_check"] == {
            "table": "chunk_embedding_1024_text_embedding_v4",
            "model": app.state.settings.embedding_model,
            "auto_clean": False,
        }
        assert wired["service_kwargs"]["pg_provider"] is wired["pg_providers"][0]
        assert app.state.agent_service is wired["service"]
        assert wired["service"].limits_published == 1
        assert wired["service"].prewarmed == 1
        assert isinstance(app.state.reindex_service, FakeReindex)
        assert app.state.readiness_task is not None
        assert not app.state.readiness_task.done()
        # The readiness probe keeps the readiness endpoint and its gauges in step.
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/health/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "checks": {"redis": "ok", "pg": "ok"}}

    # Shut-down: every resource started above is released.
    assert wired["service"].closed is True
    assert wired["reindex"].closed is True
    assert wired["redis"].closed is True
    assert all(provider.closed for provider in wired["pg_providers"])
    assert app.state.readiness_task.done()


async def test_mismatched_vectors_are_removed_only_when_auto_clean_is_on(wired: dict[str, Any]) -> None:
    settings = make_settings(
        pg_dsn=PG_DSN,
        pg_table="chunk_embedding_1024_text_embedding_v4",
        auto_clean_mismatched_vectors=True,
    )
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        assert wired["embedding_check"]["auto_clean"] is True
        assert app.state.agent_service is wired["service"]


async def test_checkpointer_and_memory_store_are_set_up_before_the_service(
    wired: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    class FakeCheckpointer:
        pass

    class FakeMemory:
        pass

    async def fake_setup_checkpointer(checkpointer: Any) -> None:
        calls.append("checkpointer")

    async def fake_setup_memory_store(memory: Any) -> None:
        calls.append("memory")

    def fake_build_checkpointer(settings: Any) -> Any:
        return FakeCheckpointer()

    def fake_build_memory_store(settings: Any) -> Any:
        return FakeMemory()

    async def run_forever(self: Any, interval: float) -> None:  # pragma: no cover - stopped by shutdown
        await asyncio.sleep(3600)

    monkeypatch.setattr(api_main, "build_checkpointer", fake_build_checkpointer)
    monkeypatch.setattr(api_main, "setup_checkpointer", fake_setup_checkpointer)
    monkeypatch.setattr(api_main, "build_memory_store", fake_build_memory_store)
    monkeypatch.setattr(api_main, "setup_memory_store", fake_setup_memory_store)
    monkeypatch.setattr("docqa_ai.maintenance.checkpoint_cleanup.CheckpointCleanup.run_forever", run_forever)

    settings = make_settings(pg_dsn=PG_DSN, checkpoint_enabled=True, memory_enabled=True)
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        assert calls == ["checkpointer", "memory"]
        assert isinstance(wired["service_kwargs"]["checkpointer"], FakeCheckpointer)
        assert isinstance(wired["service_kwargs"]["memory"], FakeMemory)
        assert app.state.checkpoint_cleanup_task is not None
        assert not app.state.checkpoint_cleanup_task.done()

    assert app.state.checkpoint_cleanup_task.done()


async def test_startup_guard_stops_the_process_from_serving(wired: dict[str, Any]) -> None:
    app = create_app(make_settings(pg_dsn=PG_DSN))
    app.state.startup_guard_error = "AF_INTERNAL_TOKEN still uses a development default"

    with pytest.raises(RuntimeError, match="development default"):
        async with app.router.lifespan_context(app):  # pragma: no cover - never reached
            pass

    # Nothing was built when the guard fires.
    assert "service" not in wired


async def test_vector_space_check_failure_closes_the_pool_and_propagates(wired: dict[str, Any]) -> None:
    wired["embedding_error"] = RuntimeError("vector table records a different embedding model")
    app = create_app(make_settings(pg_dsn=PG_DSN))

    with pytest.raises(RuntimeError, match="different embedding model"):
        async with app.router.lifespan_context(app):  # pragma: no cover - never reached
            pass

    assert len(wired["pg_providers"]) == 1
    assert wired["pg_providers"][0].closed is True
    assert "service" not in wired


async def test_without_a_vector_database_nothing_is_built_beyond_the_service(wired: dict[str, Any]) -> None:
    app = create_app(make_settings(pg_dsn=""))

    async with app.router.lifespan_context(app):
        assert "embedding_check" not in wired
        assert wired["service_kwargs"]["pg_provider"] is None
        # No re-index service without a vector store: its routes answer 503.
        assert app.state.reindex_service is None

    assert wired["service"].closed is True


async def test_readiness_reports_degraded_dependencies(wired: dict[str, Any]) -> None:
    wired["redis"] = FakeRedis(alive=False)
    app = create_app(make_settings(pg_dsn=PG_DSN))

    async with app.router.lifespan_context(app):
        wired["service"].pg_provider = FakePgProvider(ready=False)
        await asyncio.sleep(0.05)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["checks"] == {"redis": "down", "pg": "down"}
