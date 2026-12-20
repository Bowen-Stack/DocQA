#!/usr/bin/env python3
"""把 Release 的 digests.txt 转成 docker compose 镜像覆盖文件。

用法： python ops/rollback/render-image-override.py rollback/digests.txt ops/rollback/prev-version.override.yml

每个 release 镜像会被映射到一个或多个 compose 服务：
- docqa-ai-python 同时被 ai-python、parse-worker、vector-worker 三个服务使用；
- 其余镜像与 compose 服务一一对应。
缺少任何必需镜像或 digest 格式不对都会以非零码退出，避免生成半套回滚清单。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

IMAGE_TO_SERVICES = {
    "docqa-user-service": ["user-service"],
    "docqa-document-service": ["document-service"],
    "docqa-admin-service": ["admin-service"],
    "docqa-audit-service": ["audit-service"],
    "docqa-agent-gateway": ["agent-gateway"],
    "docqa-ai-python": ["ai-python", "parse-worker", "vector-worker"],
    "docqa-frontend": ["frontend"],
}
DIGEST_RE = re.compile(r"^(?P<repo>[^:\s]+/)?(?P<name>docqa-[a-z0-9-]+):(?P<tag>[^@\s]+)@(?P<digest>sha256:[0-9a-f]{64})$")


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    source = Path(sys.argv[1])
    target = Path(sys.argv[2])
    if not source.is_file():
        print(f"digests.txt 不存在：{source}", file=sys.stderr)
        return 1
    services: dict[str, str] = {}
    for lineno, raw in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        match = DIGEST_RE.match(line)
        if not match:
            print(f"第 {lineno} 行不是 repo:tag@sha256:<64位> 格式：{line}", file=sys.stderr)
            return 1
        name = match.group("name")
        if name not in IMAGE_TO_SERVICES:
            print(f"第 {lineno} 行是未知镜像：{name}", file=sys.stderr)
            return 1
        for service in IMAGE_TO_SERVICES[name]:
            if service in services:
                print(f"服务 {service} 被多个镜像覆盖", file=sys.stderr)
                return 1
            services[service] = line
    missing = sorted(set(s for group in IMAGE_TO_SERVICES.values() for s in group) - set(services))
    if missing:
        print(f"digests.txt 缺少以下服务对应镜像：{', '.join(missing)}", file=sys.stderr)
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = ["services:"]
    for service in sorted(services):
        lines.append(f"  {service}:")
        lines.append(f'    image: "{services[service]}"')
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"已写出 {target}（{len(services)} 个服务）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
