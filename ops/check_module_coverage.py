"""核心模块分支覆盖率门禁（方案 §4.2）。

为什么不用「全局 50%」：全局数字会被低风险的启动装配、模型与协议 DTO 稀释，
无法阻止 agent/rag/eval 这些决定答案正确性的模块退化。本脚本按目录设**分模块
分支覆盖率**下限，但**不读 pytest-cov 结束时写的那份 coverage.json**：

那份报告在「多个 --cov-report 组合 + 1000+ 测试」下会早于全部覆盖率数据落盘，
实测同一份数据 terminal 报告 overall 78.3% 而 json 只有 72.5%（providers 模块
75.6% vs 25.2%），门禁读它等于随机误杀/放行。这里改为在项目目录里用 coverage
自己的 `json` 命令从 .coverage 重新渲染，与 terminal 报告同源同口径。

口径：
- 只统计 branches；行覆盖仅作参考——分支覆盖更难被「无断言测试」蒙过去。
- 门槛只能收紧；下调必须给出等价替代证据（例如把该分支迁到契约测试覆盖）。
- 真实 PG/Redis/MCP 契约测试必须一并运行：rag 的 SQL 与 MCP 的传输分支只有真链路能覆盖。

用法：python ops/check_module_coverage.py ai-python
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

# 模块前缀 → 分支覆盖率下限（百分数）。
# 基线取自 2026-12-14 Linux（unit + 真实 PG/Redis 契约）实测 78.27%，向下取整留余量。
# rag 的门槛依赖真实 PG 契约用例；providers/tools 依赖 HTTP 契约用例，缺 DSN 时会自然失败。
TARGETS: dict[str, float] = {
    "src/docqa_ai/agent/": 82.0,
    "src/docqa_ai/rag/": 86.0,
    "src/docqa_ai/eval/": 62.0,
    "src/docqa_ai/api/": 69.0,
    "src/docqa_ai/governance/": 79.0,
    "src/docqa_ai/tools/": 78.0,
    "src/docqa_ai/providers/": 74.0,
    "src/docqa_ai/parse_worker/": 74.0,
}
OVERALL_BRANCH = 77.0


def _pct(covered: int, total: int) -> float:
    return 100.0 * covered / total if total else 0.0


def _render_report(target: Path) -> dict:
    """target 是 .coverage 所在目录时重新渲染；是 json 文件时直接读（调试用）。"""
    if target.suffix == ".json":
        return json.loads(target.read_text(encoding="utf-8"))
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as handle:
        out = Path(handle.name)
    try:
        subprocess.run(
            [sys.executable, "-m", "coverage", "json", "-o", str(out)],
            cwd=str(target),
            check=True,
            capture_output=True,
        )
        return json.loads(out.read_text(encoding="utf-8"))
    finally:
        out.unlink(missing_ok=True)


def main(argv: list[str]) -> int:
    target = Path(argv[1] if len(argv) > 1 else ".")
    report = _render_report(target)
    totals = report["totals"]
    overall = _pct(totals["covered_branches"], totals["num_branches"])
    ok = overall >= OVERALL_BRANCH
    print(f"{'ok  ' if ok else 'FAIL'} overall branch: {overall:.2f}% (min {OVERALL_BRANCH}%)")

    files = {name.replace("\\", "/"): data for name, data in report["files"].items()}
    for prefix, minimum in TARGETS.items():
        matched = [d for n, d in files.items() if n.startswith(prefix)]
        covered = sum(d["summary"]["covered_branches"] for d in matched)
        total = sum(d["summary"]["num_branches"] for d in matched)
        pct = _pct(covered, total)
        # 匹配为空说明路径改了 / 报告口径变了：必须失败，否则门禁静默失效。
        good = bool(matched) and total > 0 and pct >= minimum
        print(
            f"{'ok  ' if good else 'FAIL'} {prefix:28s} {pct:6.2f}% branch "
            f"(min {minimum}%) [{total} branches]"
        )
        ok = ok and good
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
