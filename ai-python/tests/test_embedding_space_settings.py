"""向量空间守卫的行为面：真实 embedding 不许写进 offline 空间。

判据本身在 `config.py` 的 `validate_consistency` 里，是**启动期**的 fail-closed 检查；
它与分表迁移（`migrations/003_*.sql`）是一对：迁移给出「另一个空间」，守卫保证
「切了 Provider 却忘了切表」不会变成静默的混空间。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from docqa_ai.config import OFFLINE_VECTOR_TABLE
from tests.conftest import make_settings
from tests.test_migrations import REAL_MODEL_TABLE

REAL_EMBEDDING = {
    "embedding_provider": "openai",
    "embedding_base_url": "https://example.invalid/v1",
    "embedding_api_key": "keyword-injected",
    "experiment_budget": 200,
    "experiment_token_budget": 200_000,
}


def test_offline_provider_stays_allowed_on_the_offline_table() -> None:
    """默认形态必须一行不动：offline Provider + 默认表 + 额度 0 是合法组合。"""

    settings = make_settings()
    assert settings.embedding_provider == "offline"
    assert settings.pg_table == OFFLINE_VECTOR_TABLE


def test_real_embedding_provider_must_leave_the_offline_space() -> None:
    with pytest.raises(ValidationError, match="dedicated vector space"):
        make_settings(**REAL_EMBEDDING)


def test_real_embedding_provider_with_the_split_table_starts_fine() -> None:
    settings = make_settings(pg_table=REAL_MODEL_TABLE, **REAL_EMBEDDING)
    assert settings.pg_table == REAL_MODEL_TABLE
    # 启动日志要读得出写向哪个空间，否则混空间只在事后由人工对账才发现（与维度默认值是同一课）。
    assert settings.redacted_summary()["pg_table"] == REAL_MODEL_TABLE


def test_the_guard_is_deliberately_one_sided() -> None:
    """已知边界：反向组合（offline Provider 写真实模型表）**不拦**。

    拦它等于关掉「不花额度也能验证 003 形态」这条运维路径——一次性库里用离线伪向量试建表、试索引形态是
    本期唯一零成本的形态取证手段。反向污染的检测归  的有界对账查询：它按 `metadata->>'embedding_model'`
    分组，两个方向的混写都会露出第二行。守卫只消掉最容易 accidental 的那一格（切了 Provider 忘了切表）。
    """

    settings = make_settings(pg_table=REAL_MODEL_TABLE)
    assert settings.embedding_provider == "offline"
    assert settings.pg_table == REAL_MODEL_TABLE


def test_budget_guard_still_fires_before_the_space_guard() -> None:
    """两条守卫的先后是刻意的：先问能不能花钱，再问写到哪张表。

    这条用例保护的是覆盖面而不是实现细节——`test_experiment_budget` 里「embedding 轴缺额度」的断言
    一旦排到空间守卫之后，它测到的就是另一件事了。
    """

    without_budget = {key: value for key, value in REAL_EMBEDDING.items() if not key.startswith("experiment_")}
    with pytest.raises(ValidationError, match="experiment_budget"):
        make_settings(**without_budget)


def test_generation_and_rerank_providers_do_not_move_the_vector_space() -> None:
    """只有 embedding 写向量：`llm_provider` / `rerank_provider` 切真时默认表仍然合法。"""

    llm_only = make_settings(
        llm_provider="openai",
        llm_base_url="https://example.invalid/v1",
        experiment_budget=200,
        experiment_token_budget=200_000,
    )
    assert llm_only.pg_table == OFFLINE_VECTOR_TABLE

    rerank_only = make_settings(
        rerank_provider="dashscope",
        rerank_base_url="https://example.invalid",
        rerank_api_key="keyword-injected",
        experiment_budget=200,
        experiment_token_budget=200_000,
    )
    assert rerank_only.pg_table == OFFLINE_VECTOR_TABLE


class _Cursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows
        self.sql = ""
        self.params: tuple[object, ...] = ()

    async def execute(self, sql: str, params: tuple[object, ...] | None = None) -> None:
        self.sql = sql
        self.params = tuple(params or ())

    async def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows

    async def __aenter__(self) -> _Cursor:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False


class _FakeConnections:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.cursor = _Cursor(rows)

    def connection(self):
        cursor = self.cursor

        class _Ctx:
            async def __aenter__(self) -> _FakeConnections:
                return self

            async def __aexit__(self, *args: object) -> bool:
                return False

            def cursor(self) -> _Cursor:
                return cursor

        return _Ctx()


async def test_verify_embedding_space_rejects_recorded_model_mismatch() -> None:
    from docqa_ai.rag.repository import EmbeddingSpaceMismatch, verify_embedding_space

    connections = _FakeConnections([("other-embedding-model",)])
    with pytest.raises(EmbeddingSpaceMismatch) as raised:
        await verify_embedding_space(connections, "document_chunk_vectors", "current-model")  # type: ignore[arg-type]
    message = str(raised.value)
    assert "other-embedding-model" in message
    assert "current-model" in message
    assert "rebuild the index" in message
    assert connections.cursor.sql.lstrip().upper().startswith("SELECT")
    assert connections.cursor.params == ("current-model",)


async def test_verify_embedding_space_accepts_matching_or_empty_table() -> None:
    from docqa_ai.rag.repository import verify_embedding_space

    connections = _FakeConnections([])
    assert await verify_embedding_space(connections, "document_chunk_vectors", "current-model") == ()  # type: ignore[arg-type]


def test_public_model_endpoints_reject_plain_http() -> None:
    with pytest.raises(ValidationError, match="plain HTTP"):
        make_settings(
            llm_provider="openai",
            llm_base_url="http://llm.example.com/v1",
            llm_api_key="k",
            experiment_budget=10,
            experiment_token_budget=1000,
        )
    with pytest.raises(ValidationError, match="plain HTTP"):
        make_settings(
            embedding_provider="openai",
            embedding_base_url="http://embedding.example.com/v1",
            embedding_api_key="k",
            pg_table=REAL_MODEL_TABLE,
            experiment_budget=10,
            experiment_token_budget=1000,
        )
    # loopback / private addresses may still use plain HTTP
    settings = make_settings(
        llm_provider="openai",
        llm_base_url="http://127.0.0.1:11434/v1",
        llm_api_key="k",
        experiment_budget=10,
        experiment_token_budget=1000,
    )
    assert settings.llm_base_url == "http://127.0.0.1:11434/v1"


class _MultiCursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.statements: list[tuple[str, tuple[object, ...]]] = []

    async def execute(self, sql: str, params: tuple[object, ...] | None = None) -> None:
        self.statements.append((sql, tuple(params or ())))

    async def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows

    async def __aenter__(self) -> _MultiCursor:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False


class _MultiConnections:
    def __init__(self, rows: list[tuple[object, ...]], fail_delete: bool = False) -> None:
        self.cursor = _MultiCursor(rows)
        self.fail_delete = fail_delete

    def connection(self):
        cursor = self.cursor
        fail_delete = self.fail_delete

        class _CursorProxy(_MultiCursor):
            async def execute(self, sql: str, params: tuple[object, ...] | None = None) -> None:
                if fail_delete and sql.lstrip().upper().startswith("DELETE"):
                    raise RuntimeError("delete failed")
                await cursor.execute(sql, params)

            async def fetchall(self) -> list[tuple[object, ...]]:
                return await cursor.fetchall()

        class _Ctx:
            async def __aenter__(self) -> _MultiConnections:
                return self

            async def __aexit__(self, *args: object) -> bool:
                return False

            def cursor(self) -> _MultiCursor:
                return _CursorProxy([])

        return _Ctx()


async def test_auto_clean_removes_mismatched_vectors_only_when_opted_in() -> None:
    from docqa_ai.rag.repository import verify_embedding_space

    connections = _MultiConnections([("other-embedding-model",)])
    found = await verify_embedding_space(
        connections,
        "document_chunk_vectors",
        "current-model",
        auto_clean=True,  # type: ignore[arg-type]
    )
    assert found == ("other-embedding-model",)
    sqls = [sql for sql, _ in connections.cursor.statements]
    assert any(sql.lstrip().upper().startswith("SELECT") for sql in sqls)
    delete = [
        (sql, params) for sql, params in connections.cursor.statements if sql.lstrip().upper().startswith("DELETE")
    ]
    assert len(delete) == 1
    assert "metadata->>'embedding_model' <> %s" in delete[0][0]
    assert delete[0][1] == ("current-model",)


async def test_auto_clean_failure_is_sanitized_runtime_error() -> None:
    from docqa_ai.rag.repository import verify_embedding_space

    connections = _MultiConnections([("other-embedding-model",)], fail_delete=True)
    with pytest.raises(RuntimeError, match="unable to clean mismatched vectors"):
        await verify_embedding_space(
            connections,
            "document_chunk_vectors",
            "current-model",
            auto_clean=True,  # type: ignore[arg-type]
        )


def test_auto_clean_setting_defaults_off() -> None:
    assert make_settings().auto_clean_mismatched_vectors is False
    assert make_settings(auto_clean_mismatched_vectors=True).auto_clean_mismatched_vectors is True
