"""DocQA 全栈负载测试（需先起全栈：基础设施 + 4 Java 服务 + ai-python；见 scripts/start-dev.ps1）。

只依赖 httpx（ai-python 虚拟环境已装）。
测量口径：
- ask_ms：POST /api/v1/conversations/{id}/ask 的 HTTP 往返耗时，覆盖网关、用户/文档校验、
  Java 侧治理与审计、Python 数据面检索/生成、PG 向量与 MySQL 持久化；每个请求用新会话 ID；
- read_ms：GET /api/v1/conversations?limit=20 的 HTTP 往返耗时；
- throughput：完成的问答数 / 并发问答阶段墙钟时间。

被测文档须处于 INDEXED 且向量已写入（-Containers 模式下走上传/解析 worker；
本地 dev 模式可先向 MySQL/PG 写入测试文档，见 docs/perf.md 的口径说明）。

用法（仓库根执行）：
    ai-python/.venv/Scripts/python scripts/loadtest_fullstack.py \
        --username benchuser01 --password BenchPass12345 \
        --document-id <uuid> --concurrency 10 --asks 50 --reads 200
"""

from __future__ import annotations

import argparse
import json
import math
import queue
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

DEFAULT_QUESTION = "DocQA 支持哪些检索方式和文档格式？"


def percentile(samples: list[float], pct: float) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return round(ordered[rank - 1], 2)


def summarize(samples: list[float]) -> dict[str, float]:
    return {
        "samples": len(samples),
        "p50": percentile(samples, 50),
        "p95": percentile(samples, 95),
        "p99": percentile(samples, 99),
        "mean": round(sum(samples) / len(samples), 2) if samples else 0.0,
    }


def get_token(args: argparse.Namespace) -> str:
    with httpx.Client(base_url=args.base_url, timeout=args.request_timeout) as client:
        resp = client.post(
            "/api/v1/auth/login",
            headers={"Idempotency-Key": uuid.uuid4().hex},
            json={"username": args.username, "password": args.password},
        )
        if resp.status_code == 200:
            return str(resp.json()["data"]["accessToken"])
        resp = client.post(
            "/api/v1/auth/register",
            headers={"Idempotency-Key": uuid.uuid4().hex},
            json={"username": args.username, "password": args.password},
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"login/register failed: {resp.status_code} {resp.text[:200]}")
        return str(resp.json()["data"]["accessToken"])


def run_asks(
    args: argparse.Namespace,
    token: str,
    tasks: queue.Queue[int],
) -> dict[str, Any]:
    hdrs = {"Authorization": f"Bearer {token}"}
    samples: list[float] = []
    cited = 0
    cache_hits = 0
    low_confidence = 0
    errors: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        nonlocal cited, cache_hits, low_confidence
        client = httpx.Client(base_url=args.base_url, timeout=args.request_timeout)
        try:
            while True:
                try:
                    tasks.get_nowait()
                except queue.Empty:
                    return
                conversation_id = str(uuid.uuid4())
                headers = {**hdrs, "Idempotency-Key": uuid.uuid4().hex}
                payload = {
                    "question": args.question,
                    "documentIds": [args.document_id],
                }
                t0 = time.perf_counter()
                try:
                    resp = client.post(
                        f"/api/v1/conversations/{conversation_id}/ask",
                        headers=headers,
                        json=payload,
                    )
                    elapsed = (time.perf_counter() - t0) * 1000
                    body = resp.json()
                    if resp.status_code != 200 or body.get("code") != "OK":
                        raise RuntimeError(f"HTTP {resp.status_code} {resp.text[:160]}")
                    data = body.get("data", {})
                    with lock:
                        samples.append(round(elapsed, 2))
                        if data.get("citations"):
                            cited += 1
                        if data.get("cacheHit"):
                            cache_hits += 1
                        if data.get("budgetStatus") == "LOW_CONFIDENCE":
                            low_confidence += 1
                except Exception as exc:  # noqa: BLE001 - 压测需收集全部失败样本
                    with lock:
                        errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            client.close()

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        list(pool.map(lambda _: worker(), range(args.concurrency)))
    wall = time.perf_counter() - started
    ok = len(samples)
    return {
        "requested": args.asks,
        "succeeded": ok,
        "with_citations": cited,
        "cache_hits": cache_hits,
        "low_confidence": low_confidence,
        "errors": errors[:5],
        "error_count": len(errors),
        "wall_seconds": round(wall, 3),
        "throughput_per_s": round(ok / wall, 2) if wall > 0 else 0.0,
        "latency_ms": summarize(samples),
    }


def run_reads(
    args: argparse.Namespace,
    token: str,
    tasks: queue.Queue[int],
) -> dict[str, Any]:
    hdrs = {"Authorization": f"Bearer {token}"}
    samples: list[float] = []
    errors: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        client = httpx.Client(base_url=args.base_url, timeout=args.request_timeout)
        try:
            while True:
                try:
                    tasks.get_nowait()
                except queue.Empty:
                    return
                t0 = time.perf_counter()
                try:
                    resp = client.get(
                        "/api/v1/conversations",
                        params={"limit": 20},
                        headers=hdrs,
                    )
                    resp.raise_for_status()
                    elapsed = (time.perf_counter() - t0) * 1000
                    with lock:
                        samples.append(round(elapsed, 2))
                except Exception as exc:  # noqa: BLE001
                    with lock:
                        errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            client.close()

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        list(pool.map(lambda _: worker(), range(args.concurrency)))
    wall = time.perf_counter() - started
    ok = len(samples)
    return {
        "requested": args.reads,
        "succeeded": ok,
        "error_count": len(errors),
        "errors": errors[:5],
        "wall_seconds": round(wall, 3),
        "requests_per_s": round(ok / wall, 2) if wall > 0 else 0.0,
        "latency_ms": summarize(samples),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:18080")
    parser.add_argument("--username", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--document-id", required=True)
    parser.add_argument("--question", default=DEFAULT_QUESTION)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--asks", type=int, default=50)
    parser.add_argument("--reads", type=int, default=200)
    parser.add_argument("--warmup", type=int, default=5)
    parser.add_argument("--read-warmup", type=int, default=20)
    parser.add_argument("--request-timeout", type=float, default=30.0)
    parser.add_argument("--json", action="store_true", help="只输出 JSON")
    args = parser.parse_args()

    token = get_token(args)
    hdrs = {"Authorization": f"Bearer {token}"}
    with httpx.Client(base_url=args.base_url, timeout=args.request_timeout) as client:
        for _ in range(args.warmup):
            resp = client.post(
                f"/api/v1/conversations/{uuid.uuid4()}/ask",
                headers={**hdrs, "Idempotency-Key": uuid.uuid4().hex},
                json={"question": args.question, "documentIds": [args.document_id]},
            )
            if resp.status_code != 200 or resp.json().get("code") != "OK":
                print(f"warmup ask failed: {resp.status_code} {resp.text[:200]}", file=sys.stderr)
                return 1
        for _ in range(args.read_warmup):
            resp = client.get("/api/v1/conversations", params={"limit": 20}, headers=hdrs)
            resp.raise_for_status()

    ask_tasks: queue.Queue[int] = queue.Queue()
    for i in range(args.asks):
        ask_tasks.put(i)
    read_tasks: queue.Queue[int] = queue.Queue()
    for i in range(args.reads):
        read_tasks.put(i)

    ask_result = run_asks(args, token, ask_tasks)
    read_result = run_reads(args, token, read_tasks)
    report = {
        "base_url": args.base_url,
        "concurrency": args.concurrency,
        "warmup": args.warmup,
        "asks": ask_result,
        "reads": read_result,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        a = ask_result
        r = read_result
        print(f"DocQA full-stack load test @ {args.base_url} (concurrency={args.concurrency})")
        print(
            f"asks: ok={a['succeeded']}/{a['requested']} cited={a['with_citations']} "
            f"cache_hit={a['cache_hits']} low_conf={a['low_confidence']} "
            f"errors={a['error_count']} wall={a['wall_seconds']}s "
            f"throughput={a['throughput_per_s']}/s"
        )
        s = a["latency_ms"]
        print(
            f"  ask: p50={s['p50']}ms p95={s['p95']}ms p99={s['p99']}ms "
            f"mean={s['mean']}ms n={s['samples']}"
        )
        print(
            f"reads: ok={r['succeeded']}/{r['requested']} errors={r['error_count']} "
            f"rps={r['requests_per_s']}/s"
        )
        s = r["latency_ms"]
        print(
            f"  read: p50={s['p50']}ms p95={s['p95']}ms p99={s['p99']}ms "
            f"mean={s['mean']}ms n={s['samples']}"
        )
        if a["errors"]:
            print("ask errors: " + "; ".join(a["errors"]), file=sys.stderr)
        if r["errors"]:
            print("read errors: " + "; ".join(r["errors"]), file=sys.stderr)

    if ask_result["error_count"] or ask_result["succeeded"] != args.asks:
        return 1
    if read_result["error_count"] or read_result["succeeded"] != args.reads:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
