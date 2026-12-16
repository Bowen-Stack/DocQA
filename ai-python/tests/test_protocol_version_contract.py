"""协议版本跨语言一致性：Java 与 Python 的 protocolVersion 常量必须逐字相同。

为什么值得单独钉死：`protocolVersion` 是唯一版本闸门，两侧各自硬编码常量。
任一侧升版而另一侧没跟上，症状是**全部请求 422**（或流式接口 422），
但编译、单测、OpenAPI 对账都不会报错——因为它只是两个字符串字面量。

这里直接读 Java 源码常量做对账，与 CT-3 的 yaml↔Pydantic 对账互补：
yaml 是设计态，Java/Python 常量是运行态，两种漂移都要拦住。
"""

from __future__ import annotations

import re
from pathlib import Path

from docqa_ai.protocol.models import PROTOCOL_VERSION, STREAM_PROTOCOL_VERSION

ROOT = Path(__file__).resolve().parents[2]
ASK_SERVICE = ROOT / "backend-java/agent-gateway/src/main/java/com/docqa/agentgateway/service/AskService.java"
RESPONSE_VALIDATOR = (
    ROOT / "backend-java/agent-gateway/src/main/java/com/docqa/agentgateway/service/PythonResponseValidator.java"
)


def _java_constant(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(rf'static\s+final\s+String\s+{name}\s*=\s*"([^"]+)"', text)
    assert match is not None, f"{name} not found in {path.name}"
    return match.group(1)


def test_sync_protocol_version_matches_java_validator() -> None:
    assert PROTOCOL_VERSION == "1.0", "Python 同步协议版本变更必须同步 Java 响应校验器"
    assert _java_constant(RESPONSE_VALIDATOR, "PROTOCOL_VERSION") == PROTOCOL_VERSION


def test_stream_protocol_version_matches_java_client() -> None:
    assert STREAM_PROTOCOL_VERSION == "1.1", "流式协议版本变更必须同步 Java 客户端"
    assert _java_constant(ASK_SERVICE, "PYTHON_PROTOCOL_STREAM") == STREAM_PROTOCOL_VERSION


def test_sync_and_stream_versions_are_distinct() -> None:
    # 流式是 1.1 增量能力，混用会让同步端点接受 SSE 语义的请求体
    assert PROTOCOL_VERSION != STREAM_PROTOCOL_VERSION
