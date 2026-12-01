# syntax=docker/dockerfile:1
# DocQA 多阶段制品。构建 context = 仓库根目录，.dockerignore 已排除
# .venv / node_modules / target / .git 等。用法示例：
#   docker build --target java-service --build-arg JAR_PATH=/out/document-service.jar -t dq-document .
#   docker build --target ai-python -t dq-ai .
#   docker build --target frontend -t dq-frontend .
#
# 所有运行阶段均以非 root UID/GID 10001 运行；HEALTHCHECK 指向 readiness 端点：
#   Java 服务 -> GET /actuator/health/readiness（Spring Boot readiness 组，
#                document-service 纳入 db/redis/mq/minio 真实依赖探针）
#   Python 数据面 -> GET /health/ready（探 PG + Redis，依赖 down 返回 503）
#   前端静态站 -> GET /（入口 HTML 可返回即 ready）
# 基础镜像带 digest 的取值来自本机 docker image inspect 的真实 RepoDigests。

# ---------- 1. Java 构建 ----------
FROM maven:3.9-eclipse-temurin-17@sha256:1a352420f7aba21f5ad08df31bab55f74c013fb491f1ae8ab1dd7ff9ed698584 AS java-build
WORKDIR /src
# 依赖层缓存：pom 不变时跳过 go-offline 重解析（多模块互依赖未安装，best-effort）
COPY backend-java/pom.xml backend-java/
COPY backend-java/common/pom.xml backend-java/common/
COPY backend-java/mq-support/pom.xml backend-java/mq-support/
COPY backend-java/user-service/pom.xml backend-java/user-service/
COPY backend-java/document-service/pom.xml backend-java/document-service/
COPY backend-java/reminder-service/pom.xml backend-java/reminder-service/
COPY backend-java/audit-service/pom.xml backend-java/audit-service/
COPY backend-java/agent-gateway/pom.xml backend-java/agent-gateway/
RUN cd backend-java && mvn -B -ntp -q dependency:go-offline -Dcheckstyle.skip || true
COPY . .
WORKDIR /src/backend-java
RUN mkdir -p /out \
 && mvn -B -ntp -DskipTests -Dcheckstyle.skip package \
 && for m in user-service document-service reminder-service audit-service agent-gateway; do \
      cp "$(ls "$m"/target/"$m"-*.jar | grep -v '\.original$' | head -1)" "/out/$m.jar"; \
    done

# ---------- 2. 前端构建 ----------
FROM node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a AS frontend-build
WORKDIR /src/frontend-vue
COPY frontend-vue/package.json frontend-vue/package-lock.json ./
RUN npm ci
COPY frontend-vue/ ./
# 相对 base 在 history 深链接下会把 assets 解析到子路径；镜像内固定绝对 base。
RUN VITE_APP_BASE=/ npm run build

# ---------- 3. Java 运行时公共层（非 root + readiness 探针） ----------
FROM eclipse-temurin:17-jre-jammy@sha256:b3054a20e1a851574cdb1692dd0db5310c647e62214a2a7abecbec1b9e3ae8f1 AS java-base
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=45s --retries=5 \
  CMD curl -fsS http://127.0.0.1:8080/actuator/health/readiness || exit 1

FROM java-base AS java-service
ARG JAR_PATH=/out/document-service.jar
COPY --from=java-build --chown=10001:10001 ${JAR_PATH} /app/app.jar
ENTRYPOINT ["java", "-jar", "/app/app.jar"]

# audit-service 为 web-application-type: none（无 HTTP 端口），共享层的 readiness
# 探针不适用；该 target 关闭 HEALTHCHECK，存活由编排层进程级探针负责。
FROM java-base AS java-service-nonweb
HEALTHCHECK NONE
ARG JAR_PATH=/out/audit-service.jar
COPY --from=java-build --chown=10001:10001 ${JAR_PATH} /app/app.jar
ENTRYPOINT ["java", "-jar", "/app/app.jar"]

# ---------- 4. Python 数据面（锁文件 + --require-hashes） ----------
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS python-base
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
EXPOSE 18000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
  CMD curl -fsS http://127.0.0.1:18000/health/ready || exit 1

FROM python-base AS ai-python
COPY ai-python/ ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock.txt \
 && pip install --no-cache-dir --no-deps -e .
# parse/vector worker 的 MQ 客户端需要 librocketmq.so + rocketmq-client-python。
# 构建环境 DNS 常不可用，故把官方 deb 随源码放进 build context 离线安装，
# pip 包也用本地 sdist 离线装（--no-index），不依赖任何外网源（版本与 librocketmq 2.2.0 匹配）。
COPY ops/infra/librocketmq-2.2.0.amd64.deb /tmp/librocketmq.deb
COPY ops/infra/rocketmq-client-python-2.0.0.tar.gz /tmp/rocketmq-client.tar.gz
ARG TARGETARCH
# sdist 的 PEP 517 构建隔离会尝试联网下载 setuptools，在 --no-index 下必失败。
# 该包仅依赖标准库（ctypes/enum）+ librocketmq.so，故直接解压把 rocketmq/ 放进
# site-packages，完全绕过构建后端；运行时非 root 只读亦可 import。
RUN if [ "${TARGETARCH:-}" != "amd64" ]; then \
      echo "librocketmq-2.2.0 is available only for linux/amd64; got TARGETARCH=${TARGETARCH:-unset}" >&2; \
      exit 1; \
    fi \
 && dpkg -i /tmp/librocketmq.deb \
 && ldconfig \
 && mkdir -p /tmp/rmqpkg \
 && tar -xzf /tmp/rocketmq-client.tar.gz -C /tmp/rmqpkg \
 && cp -r /tmp/rmqpkg/rocketmq-client-python-2.0.0/rocketmq \
      "$(python -c 'import site; print(site.getsitepackages()[0])')"/ \
 && rm -rf /tmp/librocketmq.deb /tmp/rocketmq-client.tar.gz /tmp/rmqpkg
# librocketmq C++ 按 $HOME/logs/rocketmq-cpp 写日志；非 root UID 10001 的 HOME
# 默认落在不可写目录，Producer/Consumer.start() 会报 create_directories Permission denied。
ENV HOME=/tmp
USER 10001:10001
ENTRYPOINT ["python", "-m", "uvicorn", "docqa_ai.api.main:app", "--host", "0.0.0.0", "--port", "18000"]

# ---------- 5. 前端静态站 ----------
FROM nginx:1.27-alpine@sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10 AS frontend
COPY --from=frontend-build /src/frontend-vue/dist /usr/share/nginx/html
# SPA history fallback + /api 反代 + 安全响应头；include 按 nginx prefix（/etc/nginx）解析，
# 故 security-headers 落在 /etc/nginx 而非 conf.d。
COPY frontend-vue/nginx.conf.example /etc/nginx/conf.d/default.conf
COPY frontend-vue/security-headers.conf.example /etc/nginx/security-headers.conf.example
USER root
# pid 路径必须在配置文件里改，不能放进 ENTRYPOINT 的 -g：
# -g 里的 `pid /tmp/nginx.pid;` 与 nginx.conf 第 6 行已有的 `pid /run/nginx.pid;` 重复，
# nginx 报 "pid directive is duplicate" 直接退出。sed 用宽松空白匹配兼容不同基础镜像的缩进。
RUN chown -R 10001:10001 /usr/share/nginx/html /var/cache/nginx /var/log/nginx /var/run /tmp \
 && sed -i -E 's|^[[:space:]]*pid[[:space:]]+/[^;]+;|pid /tmp/nginx.pid;|' /etc/nginx/nginx.conf \
 && sed -i -E 's|^user[[:space:]]+[^;]+;|#user nginx;|' /etc/nginx/nginx.conf
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1
ENTRYPOINT ["nginx", "-g", "daemon off;"]
