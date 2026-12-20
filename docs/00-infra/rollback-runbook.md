# 发布回滚 Runbook

适用范围：DocQA 产品版本回退、跨版本 Flyway 迁移、pgvector 索引版本切换。
核心原则：**应用可回退，数据结构不自动回退**；回退前先判断「新代码写过的列 / 行」旧代码是否读得懂。

## 0. 回滚前 5 分钟检查

- 记录现场：当前 tag 与镜像 digest、Flyway `schema_history` 最大版本、`document.index_version` 分布、
  `ai-python/migrations` 最大版本、Redis 里的配额键 / audit relay 游标 / 幂等 DONE 标记、MQ 消费位点。
- 先判断能否用开关止血，不要动版本：AI 全局 / 租户级熔断、按用户配额、`DOCQA_AI_INTERNAL_TOKEN` 配置错误、
  PG 连接池耗尽、MinIO 不可达。能用开关或限流恢复就不回退。
- 摘流量并停止新的上传与解析任务，让在途 MQ 消息消费完（观察 DLQ 无新增）。

## 1. 应用版本回退

1. 网关摘流量；停机顺序：网关（`agent-gateway`）→ `user-service` / `document-service` / `admin-service` → `ai-python` → `parse-worker` / `vector-worker`；`audit-service` 为后台消费者。
2. 部署上一个 tag 的镜像（**按 digest，不用 latest**），完整可执行步骤见 §1.1。环境变量沿用当前值，但必须逐项比对新版本引入的变量。
3. 跑 `flyway validate`：若报「已应用但本地缺失的迁移」，说明库结构比目标版本新，按第 2 节判断兼容性。
   **禁止 `flyway clean`、禁止删改 `schema_history` 行**。
4. 反向启动：中间件 → ai-python / worker → Java 服务 → 网关。
5. 冒烟：登录与刷新、文档列表、一次同步问答、一次 SSE 流式、`/health`、`/health/ready`、`/metrics`（仅内网）、审计写入。

## 1.1 按 digest 部署上一版本（可执行）

前置事实（Release digest 归档与镜像 HEALTHCHECK 已落地，缺一不可）：

- 每个 Release 的 `images` job 用根目录多阶段 `Dockerfile` 构建 7 个镜像，把
  `ghcr.io/<owner>/<repo>-<service>:<version>@sha256:<digest>` 写入 `digests.txt`，
  作为 Release asset 与 `image-digests-<tag>` artifact 归档（`.github/workflows/release.yml`）。
  **仓库名与镜像名必须全小写**（GHCR / Docker 要求），实际为 `ghcr.io/bowen-stack/docqa-*`；
  7 个镜像是 `docqa-user-service`、`docqa-document-service`、`docqa-admin-service`、
  `docqa-audit-service`、`docqa-agent-gateway`、`docqa-ai-python`、`docqa-frontend`。
  `parse-worker` 与 `vector-worker` 没有独立镜像，复用 `docqa-ai-python` 镜像（不同 entrypoint）。
- 运行阶段非 root，`HEALTHCHECK` 指向 readiness（Java `/actuator/health/readiness`、
  Python `/health/ready`、前端 `/`）；`audit-service` 为非 Web 进程，无 HTTP 健康检查。

**禁止用 `latest` / 浮动 tag 回退，禁止手写或猜测 sha256**；只使用 `digests.txt` 里记录过的值。

### 1.1.1 取回上一版本的 digest 清单

```bash
export PREV_TAG=v2.1.0
export OWNER=bowen-stack
export REPO=docqa

mkdir -p rollback
gh release download "$PREV_TAG" --repo "$OWNER/$REPO" \
  --pattern 'digests.txt' --dir ./rollback
cat ./rollback/digests.txt
```

每行形如 `ghcr.io/bowen-stack/docqa-document-service:2.1.0@sha256:0123...`（镜像名全小写；若历史 `digests.txt` 不是小写，应以 compose 能拉取的小写仓库名为准）。
也可从 Actions 的 `image-digests-<tag>` artifact 下载同一文件。

### 1.1.2 按 digest 拉取并逐个核对

```bash
for image in $(awk -F'@' '{print $1"@"$2}' ./rollback/digests.txt); do
  docker pull "$image"
done

# 权威核对：docker image inspect 的 RepoDigests 必须与清单一致
for image in $(awk -F'@' '{print $1"@"$2}' ./rollback/digests.txt); do
  got="$(docker image inspect "$image" --format '{{index .RepoDigests 0}}')"
  printf '%s -> %s\n' "$image" "$got"
  case "$got" in *@sha256:*) ;; *) echo "digest 缺失或不符: $image" >&2; exit 1 ;; esac
done
```

`ops/docker-compose.infra.yml` 固定基础设施镜像用的也是这套口径
（`docker image inspect --format '{{json .RepoDigests}}'`）。

### 1.1.3 把部署清单切到该 digest

每个服务的 `image` 改成 `digests.txt` 里的 `repo:tag@sha256:...` 全串，**不要去掉 `@sha256:`**。
生成覆盖文件（从真实清单抄值，不编造 digest）：

```bash
mkdir -p ops/rollback
python - <<'GEN_EOF' > ops/rollback/prev-version.override.yml
from pathlib import Path

lines = [l.strip() for l in Path('rollback/digests.txt').read_text().splitlines() if '@sha256:' in l]
images: dict[str, str] = {}
for line in lines:
    name = line.split('/')[-1].split(':')[0].removeprefix('docqa-')
    images[name] = line

# digests.txt 的镜像名与 compose 服务名不是一一对应：parse-worker / vector-worker
# 复用 docqa-ai-python 镜像，必须一起覆盖，否则回退后仍会跑新版本 worker。
service_images = {
    'user-service': 'user-service',
    'document-service': 'document-service',
    'admin-service': 'admin-service',
    'audit-service': 'audit-service',
    'agent-gateway': 'agent-gateway',
    'ai-python': 'ai-python',
    'parse-worker': 'ai-python',
    'vector-worker': 'ai-python',
    'frontend': 'frontend',
}
print('services:')
for service, image_name in service_images.items():
    if image_name not in images:
        raise SystemExit(f'digests.txt 缺少镜像 {image_name}（服务 {service}）')
    print(f'  {service}:')
    print(f'    image: {images[image_name]}')
GEN_EOF

# 本仓库的实际编排是 infra + app 两个文件（没有单独的 ops/docker-compose.prod.yml）；
# 生产环境需再叠加自己的密钥 / TLS / 资源覆盖文件（<生产覆盖文件>）。
docker compose \
  -f ops/docker-compose.infra.yml \
  -f ops/docker-compose.app.yml \
  -f <生产覆盖文件> \
  -f ops/rollback/prev-version.override.yml \
  up -d
```

> 若使用 `scripts/start-dev.ps1` 或 `docker compose ... build` 从源码构建的本地镜像，不存在
> `digests.txt`：应切回上一 tag 重新构建，或拉取该 tag 的 GHCR digest 镜像，不能把当前源码构建的
> 镜像当作历史版本。`ops/docker-compose.app.yml` 的镜像默认 `${DOCQA_IMAGE_TAG:-2.2.2}`，
> override 文件会按服务覆盖为 `repo:tag@sha256:...` 全串。

切换期间 readiness 未 200 不接流量：

```bash
curl -fsS http://127.0.0.1:18080/actuator/health/readiness  # Java，依赖 down 应 503
curl -fsS http://127.0.0.1:18000/health/ready               # Python，探 PG + Redis
```

### 1.1.4 回退后必须记录

把 `PREV_TAG`、`digests.txt` 全文、各服务 `RepoDigests` 核对输出、切换时间点写入复盘，
并按第 5 节清单逐项打勾。

## 2. 数据库 / Flyway 兼容

- 迁移只向前。需要撤销结构时写**新的补偿迁移**，不修改已应用的脚本（见 `git-workflow.md` §4）。
- 旧代码能否读新结构：新增可空列 / 新表 / 索引通常兼容；新增 `NOT NULL` 且无默认值的列会让旧代码 INSERT 失败，
  此时必须补默认值或保留双写，不能只回退应用。
- 唯一键 / 复合键改造（V10 起全部含 `tenant_id`）：旧代码按旧键查询可能失效，回退前确认查询谓词与索引顺序。
- 数据订正脚本必须幂等可重放，并在预发用 `MigrationOnRealMysqlTest` 的等价授权流程演练。
- 审计表 append-only：任何情况下不删除、不更新 `audit_event` 行；回退过程产生的事件照常留痕。

## 3. pgvector / 向量索引版本回退

- `document.index_version` 是向量集合的唯一版本标识，`vector-change` 只在该版本上增删，
  **绝不退化成删整篇文档**（`vector_worker.py` 在作用域缺失时回投 FAILED 而不碰 PG）。
- 回退 embedding 维度或分块策略时不删现有 chunk 表：给新文档启用新的 `index_version`，
  旧版本文档保持原 version 可检索；确认无引用后再按 `(tenant_id, document_id, index_version)` 归档。
- 若回退涉及本轮新增的 `tenant_id` 列：旧代码不写该列时，列必须有默认值，且**检索侧的租户谓词仍要生效**；
  禁止通过去掉 `WHERE tenant_id = %s` 来「兼容」旧代码。
- 向量写入是单事务 `DELETE + INSERT + COUNT`，回滚只需重发一次 `vector-change`；重放前确认幂等键未过期。
- `ai-python/migrations` 001–008 由 `scripts/start-dev.ps1` 幂等重放（005 需先完成租户回填并人工执行）；
  008 新增 `vector_reindex_job` 任务表。回退应用版本时该表可保留（旧代码不读写它）；批量重建任务
  使用中时先取消或等待终态，确认目标表未被切为读路径后再回退 `DOCQA_AI_PG_TABLE`。

## 4. 配置与密钥回退

- `DOCQA_AI_INTERNAL_TOKEN` 必须**两端同时改**：只改一端会让全部问答 401。生产留空会 fail-fast。
- JWT 密钥轮换 / 回退会让全部在途 access token 失效（上限 15 分钟），refresh 按家族吊销；
  操作前确认用户可接受一次全量重新登录。
- Redis 中的配额计数、audit relay 游标、幂等 DONE 标记：清库会导致当日配额归零、历史事件重投风暴，
  仅在确认消费端幂等完好时允许，并记录清理时间点。
- 演示种子账号、审计 append-only 自检模式均为默认关闭 / 默认 fail-fast，回退时不要把配置带回不安全默认值。

## 5. 回退后验证清单

- [ ] `scripts/verify-all.sh --offline` 在目标 tag 上通过
- [ ] 登录 / 刷新轮换 / 改密后旧 token 失效
- [ ] 上传 → 解析 → INDEXED → 问答带引用（抽 1 篇真实文档）
- [ ] 跨租户访问返回 404（双租户环境）
- [ ] 审计事件只追加、无重复投递风暴
- [ ] MQ 无堆积、DLQ 无新增
- [ ] 指标回到基线：问答 P99、PG 连接数、Redis 命中率

## 6. 复盘必填项

记录触发条件、实际止血手段、回退版本与 digest、数据是否发生不可逆变化、补偿脚本编号，
以及下一次发布必须满足的前向兼容约束。
