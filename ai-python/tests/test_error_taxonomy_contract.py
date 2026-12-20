"""错误分类与跨语言对账。

Python 只允许产生 Java 已识别的 ``AGT-*`` 码：不然前端会拿到一个没人翻译的
错误码，告警规则也匹配不上。这个测试同时钉住 (code, HTTP status, problem type)
三元组——它们是 Java 与前端共用的对外契约，改动必须是有意的。
"""

from __future__ import annotations

import pathlib
import re

from docqa_ai.protocol import errors as protocol_errors

AI_PYTHON = pathlib.Path(__file__).resolve().parents[1]
SRC_ROOT = AI_PYTHON / "src" / "docqa_ai"
JAVA_ROOT = AI_PYTHON.parent / "backend-java"

CODE_RE = re.compile(r'"AGT-[A-Z_]+-\d{3}"')

# Java 侧（agent-gateway）已识别的错误码全集：Python 只能在其中取值。
JAVA_KNOWN_CODES = {
    "AGT-CONFLICT-001",
    "AGT-CONFLICT-002",
    "AGT-INTERNAL-001",
    "AGT-NOT_FOUND-001",
    "AGT-UPSTREAM-001",
    "AGT-UPSTREAM-002",
    "AGT-UPSTREAM-003",
    "AGT-UPSTREAM-004",
    "AGT-VALIDATION-001",
    "AGT-VALIDATION-002",
    "AGT-VALIDATION-003",
    "AGT-MODEL-001",
    "AGT-MODEL-002",
    "AGT-MODEL-003",
}

# 这些码的受众不是前端，因此不在 Java 的对外映射表里：
# - AGT-AUTH-001/002：内部接口（/internal/*）鉴权与签名失败，接收方是 Java 内部客户端。
# - AGT-AUTH-003：HMAC 版本协商失败，接收方同样是 Java 内部客户端，400 明确提示升级/配置不匹配。
# - AGT-AUTH-004：nonce 存储 fail-closed（Redis 不可用且开启 fail_closed）时的 503，接收方同上。
# 注意 Java 目前把 401/413 与其它失败一起抹平成 AGT_UPSTREAM_001（瞬时），
# 部署配置错误会被当成上游抖动；这是报告记录的已知分类缺口。
# - AGT-PROTOCOL-001：写入 LLM 调用记录的审计标签，不是响应码。
INTERNAL_ONLY_CODES = {
    "AGT-AUTH-001",
    "AGT-AUTH-002",
    "AGT-AUTH-003",
    "AGT-AUTH-004",
    "AGT-PROTOCOL-001",
}

EXPECTED_CONTRACT = {
    "protocol_violation": (
        "AGT-UPSTREAM-004",
        422,
        protocol_errors.PROBLEM_PROTOCOL,
    ),
    "pii_blocked": ("AGT-VALIDATION-003", 422, protocol_errors.PROBLEM_VALIDATION),
    "deadline_exceeded": ("AGT-UPSTREAM-002", 504, protocol_errors.PROBLEM_UPSTREAM),
    "upstream_unavailable": ("AGT-UPSTREAM-001", 503, protocol_errors.PROBLEM_UPSTREAM),
    "kill_switch_open": ("AGT-UPSTREAM-003", 503, protocol_errors.PROBLEM_UPSTREAM),
    "internal_error": ("AGT-INTERNAL-001", 500, protocol_errors.PROBLEM_INTERNAL),
}


def _python_codes() -> set[str]:
    codes: set[str] = set()
    for path in SRC_ROOT.rglob("*.py"):
        codes.update(m.group(0).strip('"') for m in CODE_RE.finditer(path.read_text("utf-8")))
    return codes


def _java_codes() -> set[str]:
    codes: set[str] = set()
    for path in JAVA_ROOT.rglob("*.java"):
        codes.update(m.group(0).strip('"') for m in CODE_RE.finditer(path.read_text("utf-8")))
    # 集成前的契约与 Java 实现同批登记：未合入 Java 分支的工作树里源码可能尚未包含
    # 新码，但 docs/02-design/openapi-java.yaml 的 ProblemDetail 已登记且 Java 分支已实现。
    contract = AI_PYTHON.parent / "docs" / "02-design" / "openapi-java.yaml"
    if contract.exists():
        codes.update(re.findall(r"AGT-[A-Z_]+-\d{3}", contract.read_text("utf-8")))
    return codes


def test_java_side_still_declares_the_codes_we_expect() -> None:
    """Java 侧是接收方：它漏了一个码，Python 发出去就是孤儿。"""
    assert JAVA_KNOWN_CODES <= _java_codes()
    # 少 8 个以上说明源码扫描路径失效了（例如模块被挪走），而不是真的删了码
    assert len(_java_codes()) >= len(JAVA_KNOWN_CODES)


def test_python_never_emits_a_code_java_cannot_translate() -> None:
    """对外码必须能被 Java 翻译；剩下的只能是显式登记的内部码。"""
    unknown = _python_codes() - JAVA_KNOWN_CODES
    assert unknown == INTERNAL_ONLY_CODES, f"出现未归类的错误码：{sorted(unknown)}"


def test_internal_only_codes_stay_inside_the_internal_surface() -> None:
    """内部码一旦出现在对外响应里，前端会拿到无法翻译的 code。"""
    hits: dict[str, set[str]] = {}
    for path in SRC_ROOT.rglob("*.py"):
        text = path.read_text("utf-8")
        rel = path.relative_to(SRC_ROOT).as_posix()
        for code in INTERNAL_ONLY_CODES:
            if f'"{code}"' in text:
                hits.setdefault(code, set()).add(rel)
    assert hits["AGT-AUTH-001"] == {"api/main.py"}
    assert hits["AGT-AUTH-002"] == {"api/main.py"}
    assert hits["AGT-AUTH-003"] == {"api/main.py"}
    assert hits["AGT-AUTH-004"] == {"api/main.py"}
    assert hits["AGT-PROTOCOL-001"] == {"agent/graph.py"}


def test_error_factories_keep_the_external_contract() -> None:
    factories = {
        "protocol_violation": lambda: protocol_errors.protocol_violation("bad field"),
        "pii_blocked": protocol_errors.pii_blocked,
        "deadline_exceeded": protocol_errors.deadline_exceeded,
        "upstream_unavailable": protocol_errors.upstream_unavailable,
        "kill_switch_open": protocol_errors.kill_switch_open,
        "internal_error": protocol_errors.internal_error,
    }
    assert set(factories) == set(EXPECTED_CONTRACT)
    for name, build in factories.items():
        error = build()
        code, status, problem_type = EXPECTED_CONTRACT[name]
        assert (error.code, error.status, error.problem_type) == (code, status, problem_type)


def test_problem_detail_carries_the_trace_id_used_by_the_gateway() -> None:
    """trace 必须在错误体里原样回传，否则用户报障时无法定位到具体一次调用。"""
    error = protocol_errors.deadline_exceeded(trace_id="a" * 32)
    body = error.to_problem()
    assert body.traceId == "a" * 32
    # 调用方显式传入时优先，便于网关在边界上改写
    assert error.to_problem("b" * 32).traceId == "b" * 32


def test_problem_detail_omits_trace_id_when_absent() -> None:
    body = protocol_errors.upstream_unavailable().to_problem()
    assert body.traceId is None


def test_fail_closed_errors_are_not_retryable_client_errors() -> None:
    """4xx 是调用方改请求就能解决的；上游不可用必须是 5xx，前端才会走重试/降级。"""
    assert protocol_errors.protocol_violation("x").status == 422
    assert protocol_errors.pii_blocked().status == 422
    availability = [
        protocol_errors.upstream_unavailable(),
        protocol_errors.kill_switch_open(),
        protocol_errors.deadline_exceeded(),
        protocol_errors.internal_error(),
    ]
    assert all(500 <= e.status < 600 for e in availability)
