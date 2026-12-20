"""统一图端口（LangGraph/LangChain 升级）.

三条臂（`baseline` / `agentic` / `langchain`）通过同一个 `GraphPort` 接入
`AgentAskService`。目的：

- service 只依赖这个协议，不再关心具体图是两节点的 plan/tool loop 还是
  六节点的 Agentic RAG 闭环；
- 所有治理（PII / 预算 / deadline / 审计 / 异常映射 / 流式掩码）继续留在
  service 外壳，图端口只承载「编排 + 结果」；
- 新增臂不需要再改 service 的调用点，回滚就是换一个 adapter。

字段设计刻意包含三臂的并集，缺失字段由各 adapter 填中性值，保证
`GraphOutput` 对外形态稳定。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from docqa_ai.agent.graph import ToolExecution
from docqa_ai.providers.planner import PlanContext


@dataclass(frozen=True)
class GraphInput:
    """图的统一入参。

    `plan_context` 是 baseline 臂的原生入参；`question` 是 RAG 两臂的原生入参。
    两者都由 service 的 `_prepare` 产出，这里同时携带，adapter 各取所需。
    """

    question: str
    plan_context: PlanContext
    thread_id: str | None = None
    resume: bool = False
    resume_value: dict[str, Any] | None = None


@dataclass(frozen=True)
class GraphOutput:
    """图的统一出参：三臂字段的并集，缺字段填中性值。

    - `answer` / `citation_indexes` / `budget_exhausted` / `pending_approval`
      是 service 现有调用点直接读取的四个字段，语义与 `GraphResult` 逐字一致；
    - 其余字段供评测与对照使用，baseline 臂填中性值，不改变其对外行为。
    """

    answer: str
    citation_indexes: tuple[int, ...]
    token_in: int = 0
    token_out: int = 0
    budget_exhausted: bool = False
    pending_approval: dict | None = None
    # baseline 特有：_build_response 逐条审计工具执行；RAG 臂填空 tuple
    tool_executions: tuple[ToolExecution, ...] = ()
    # RAG 两臂特有（baseline 填中性值）
    refused: bool = False
    sufficient: bool = False
    top_score: float = 0.0
    rounds: int = 0
    sub_queries: tuple[str, ...] = ()
    dropped_citations: int = 0
    # 非图产出的系统合成响应（记忆确认等）：没有引用是预期内的，不参与低置信拒答。
    synthetic: bool = False
    # 图内检索（agentic/langchain 臂）消耗的 rerank token；baseline 为 0，由 service 外层累加。
    rerank_tokens: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


class GraphPort(Protocol):
    """三臂统一协议。一次问答绑定一个实例（与现有图一致）。"""

    async def run(self, inp: GraphInput) -> GraphOutput: ...
