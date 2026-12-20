# DocQA 一键启动（Windows PowerShell 5.1+）
#
# 顺序：读 ops/env/local.env 注入进程作用域 + 预检 → docker compose up → 等 MySQL 健康
#       → 预建 MQ topic → 幂等重放最小权限授权 → 幂等重放 pgvector 结构
#       → mvn package → 起 4 个 Java 服务
#       → 起 Python 数据面 API(:18000) → 起前端 dev server(:5173)
# 停止：scripts/stop-dev.ps1（-Infra 连容器一起 down，卷保留）
#
# 配置只在进程作用域，不写 Windows 全局；
# 中间件全在 Docker Desktop bridge，端点固定 127.0.0.1，因此不需要开机自启、不需要刷 IP。
# 旧 WSL 链（docs/00-infra/{start-local,run-local,prepare-local-stack} 等）已于 2026-11-24 删除；
# 解析/向量 Worker 由 ops/docker-compose.app.yml 的 parse-worker / vector-worker 容器承载。
[CmdletBinding()]
param(
    [switch]$NoBuild,     # 跳过 mvn package（jar 已是最新时使用）
    [switch]$InfraOnly,   # 只起中间件，不构建、不起任何应用层进程
    [switch]$Containers,  # 中间件就绪后用全栈 compose 起应用层（含 parse/vector worker 容器）
    [switch]$SkipGrants,  # 跳过授权重放（账号已建好时使用）
    [switch]$WithLangfuse # 追加 LangFuse v3 追踪面（compose langfuse profile，约 +2–3GB 内存）
)

$ErrorActionPreference = 'Continue'
# PS 5.1 会把 native 命令写到 stderr 的普通警告当成终止错误，故不用 Stop；
# 真正的失败点用 $LASTEXITCODE 显式检查 + throw 兜底。


# 清大小写重复的代理变量：本机同时存在 HTTPS_PROXY / https_proxy 时，
# .NET 构造子进程环境字典会抛「已添加项」，Start-Process 一个服务都起不来。
foreach ($n in @('http_proxy','https_proxy','no_proxy','HTTP_PROXY','HTTPS_PROXY','NO_PROXY','ALL_PROXY','all_proxy')) {
    [Environment]::SetEnvironmentVariable($n, $null, 'Process')
}

$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$backend = Join-Path $root 'backend-java'
$compose = Join-Path $root 'ops/docker-compose.infra.yml'
$envFile = Join-Path $root 'ops/env/local.env'
$logs = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logs | Out-Null

function Get-Conf([string]$Name) {
    return [Environment]::GetEnvironmentVariable($Name, 'Process')
}

# 只看「端口有没有人监听」，不看进程是否存活：uvicorn / vite 都可能在父进程还在时已崩掉。
function Test-Port([int]$Port) {
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $c.Connect('127.0.0.1', $Port)
        $c.Close()
        return $true
    } catch { return $false }
}

# -----------------------------------------------------------------------------
# 1. 配置：唯一事实来源 = ops/env/local.env（gitignored）
# -----------------------------------------------------------------------------
if (-not (Test-Path -LiteralPath $envFile)) {
    throw '缺少 ops/env/local.env；请先 Copy-Item ops/env/local.env.example ops/env/local.env 并填写。'
}
$loaded = 0
foreach ($line in Get-Content -LiteralPath $envFile -Encoding UTF8) {
    if ($line -match '^\s*(#|$)') { continue }
    $idx = $line.IndexOf('=')
    if ($idx -lt 1) { continue }
    $k = $line.Substring(0, $idx).Trim()
    $v = $line.Substring($idx + 1).Trim()
    if ($v.Length -ge 2 -and ((($v[0] -eq '"') -and ($v[-1] -eq '"')) -or (($v[0] -eq "'") -and ($v[-1] -eq "'")))) {
        $v = $v.Substring(1, $v.Length - 2)
    }
    [Environment]::SetEnvironmentVariable($k, $v, 'Process')
    $loaded++
}
Write-Host ("==> [1/8] 已注入 {0} 个变量（进程作用域，不写 Windows 全局）" -f $loaded)

$required = @(
    'DOCQA_DB_PASSWORD','DOCQA_APP_DB_PASSWORD','DOCQA_MIGRATOR_DB_PASSWORD',
    'DOCQA_AUDIT_DB_PASSWORD','DOCQA_REDIS_PASSWORD','DOCQA_PG_PASSWORD',
    'DOCQA_MINIO_ACCESS_KEY','DOCQA_MINIO_SECRET_KEY','DOCQA_JWT_SECRET',
    'DOCQA_DEMO_PASSWORD_HASH','DOCQA_DB_PORT','DOCQA_ROCKETMQ_NAMESRV_PORT',
    'DOCQA_AI_PORT'
)
$missing = @($required | Where-Object { -not (Get-Conf $_) })
if ($missing.Count -gt 0) { throw ("local.env 缺少必需项：{0}" -f ($missing -join ', ')) }

# 真模型凭据派生（与 AgentFlow 的 AF_LLM_* 派生同一套做法）：local.env 里保留
# 占位符即可；只要机器环境有 DASHSCOPE_API_KEY，就在进程作用域覆盖 DOCQA_AI_LLM_*
# 三项。密钥只活在当前进程，不写回 local.env、不入库、不回显；-Containers 与本地
# 直起两条路径都会读到同一份派生值。
$llmSourceKey = $env:DASHSCOPE_API_KEY
if (-not $llmSourceKey) { $llmSourceKey = [Environment]::GetEnvironmentVariable('DASHSCOPE_API_KEY', 'User') }
if (-not $llmSourceKey) { $llmSourceKey = [Environment]::GetEnvironmentVariable('DASHSCOPE_API_KEY', 'Machine') }
$llmKeyCurrent = Get-Conf 'DOCQA_AI_LLM_API_KEY'
$llmDerivedFromEnv = $false
if ($llmSourceKey -and (-not $llmKeyCurrent -or $llmKeyCurrent.StartsWith('CHANGE_ME'))) {
    $env:DOCQA_AI_LLM_API_KEY  = $llmSourceKey
    $env:DOCQA_AI_LLM_PROVIDER = 'openai'
    $llmModelCurrent = Get-Conf 'DOCQA_AI_LLM_MODEL'
    if (-not $llmModelCurrent -or $llmModelCurrent -eq 'offline-extractive') {
        $env:DOCQA_AI_LLM_MODEL = 'qwen-plus'
    }
    if (-not (Get-Conf 'DOCQA_AI_LLM_BASE_URL')) {
        $env:DOCQA_AI_LLM_BASE_URL = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
    }
    $llmDerivedFromEnv = $true
    Write-Host '   已从 DASHSCOPE_API_KEY 派生 DOCQA_AI_LLM_*（进程作用域，未写 local.env）。'
}

# 凭据主密钥：模型连接的 API Key 以 AES-256-GCM 密文落库，网关与数据面必须共用同一把。
# 本地首次启动自动生成一次并写回 gitignored 的 local.env；绝不回显、不入库、不写全局环境变量。
# 生产部署应自行注入高熵值，本段只在缺失时补本地开发用的那一份。
if (-not (Get-Conf 'DOCQA_CRED_MASTER_KEY')) {
    $keyBytes = [byte[]]::new(32)
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($keyBytes)
    $masterKey = [Convert]::ToBase64String($keyBytes)
    [Environment]::SetEnvironmentVariable('DOCQA_CRED_MASTER_KEY', $masterKey, 'Process')

    # local.env 是无 BOM 的 UTF-8：compose --env-file 会把 BOM 当成首行键名的一部分。
    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    $lines = [System.IO.File]::ReadAllLines($envFile, $utf8NoBom)
    $replaced = $false
    for ($i = 0; $i -lt $lines.Length; $i++) {
        if ($lines[$i] -match '^\s*DOCQA_CRED_MASTER_KEY\s*=') {
            $lines[$i] = "DOCQA_CRED_MASTER_KEY=$masterKey"
            $replaced = $true
            break
        }
    }
    if (-not $replaced) {
        $lines = @($lines) + @("DOCQA_CRED_MASTER_KEY=$masterKey")
    }
    [System.IO.File]::WriteAllLines($envFile, $lines, $utf8NoBom)
    Write-Host '   已生成凭据主密钥并写入 ops/env/local.env（未回显）；模型连接的 API Key 将用它加密。'
}

# LangFuse 本地秘密：与主密钥同一纪律——只在缺失/占位符时生成一次并写回 gitignored 的
# local.env，绝不回显、不入库。只在 -WithLangfuse 时执行，默认启动路径逐字节不变。
function Set-LocalEnvValue([string]$Name, [string]$Value) {
    [Environment]::SetEnvironmentVariable($Name, $Value, 'Process')
    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    $lines = [System.IO.File]::ReadAllLines($envFile, $utf8NoBom)
    $replaced = $false
    for ($i = 0; $i -lt $lines.Length; $i++) {
        if ($lines[$i] -match ('^\s*' + [regex]::Escape($Name) + '\s*=')) {
            $lines[$i] = "$Name=$Value"
            $replaced = $true
            break
        }
    }
    if (-not $replaced) { $lines = @($lines) + @("$Name=$Value") }
    [System.IO.File]::WriteAllLines($envFile, $lines, $utf8NoBom)
}

function Test-Placeholder([string]$Value) {
    return (-not $Value) -or $Value.StartsWith('CHANGE_ME')
}

function New-RandomBase64([int]$Bytes) {
    $buf = [byte[]]::new($Bytes)
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($buf)
    return [Convert]::ToBase64String($buf)
}

if ($WithLangfuse) {
    $generated = $false
    foreach ($name in @(
        'DOCQA_LANGFUSE_NEXTAUTH_SECRET', 'DOCQA_LANGFUSE_SALT',
        'DOCQA_LANGFUSE_REDIS_PASSWORD', 'DOCQA_CLICKHOUSE_PASSWORD',
        'DOCQA_LANGFUSE_INIT_USER_PASSWORD'
    )) {
        if (Test-Placeholder (Get-Conf $name)) {
            Set-LocalEnvValue $name (New-RandomBase64 32)
            $generated = $true
        }
    }
    if (Test-Placeholder (Get-Conf 'DOCQA_LANGFUSE_ENCRYPTION_KEY')) {
        # LangFuse 要求 64 位十六进制（32 字节）；base64 形态会被首启直接拒绝。
        $buf = [byte[]]::new(32)
        [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($buf)
        Set-LocalEnvValue 'DOCQA_LANGFUSE_ENCRYPTION_KEY' (($buf | ForEach-Object { $_.ToString('x2') }) -join '')
        $generated = $true
    }
    $pk = Get-Conf 'DOCQA_LANGFUSE_INIT_PUBLIC_KEY'
    $sk = Get-Conf 'DOCQA_LANGFUSE_INIT_SECRET_KEY'
    if ((Test-Placeholder $pk) -or (Test-Placeholder $sk)) {
        $pk = 'pk-lf-' + [guid]::NewGuid().ToString()
        $sk = 'sk-lf-' + [guid]::NewGuid().ToString()
        Set-LocalEnvValue 'DOCQA_LANGFUSE_INIT_PUBLIC_KEY' $pk
        Set-LocalEnvValue 'DOCQA_LANGFUSE_INIT_SECRET_KEY' $sk
        $generated = $true
    }
    # 数据面导出与首启 bootstrap 必须是同一对密钥，否则 OTLP 401 且追踪静默缺失。
    if (Test-Placeholder (Get-Conf 'DOCQA_AI_LANGFUSE_PUBLIC_KEY')) {
        Set-LocalEnvValue 'DOCQA_AI_LANGFUSE_PUBLIC_KEY' $pk
    }
    if (Test-Placeholder (Get-Conf 'DOCQA_AI_LANGFUSE_SECRET_KEY')) {
        Set-LocalEnvValue 'DOCQA_AI_LANGFUSE_SECRET_KEY' $sk
    }
    if ($generated) {
        Write-Host '   已生成 LangFuse 本地秘密并写入 ops/env/local.env（未回显）。'
    }
}

$aiPort = [int](Get-Conf 'DOCQA_AI_PORT')
# 与 frontend-vue/vite.config.ts 的 server.port 同源；改一处必须改另一处。
$webPort = 5173

# 跨域允许来源：未显式配置时按运行模式自动补齐前端地址，避免浏览器登录被 403 拒绝（DQ-N1）。
function Add-CorsOrigin([string]$Existing, [string[]]$Origins) {
    $list = New-Object System.Collections.Generic.List[string]
    if ($Existing) {
        foreach ($item in ($Existing -split ',')) {
            $trimmed = $item.Trim()
            if ($trimmed -and -not $list.Contains($trimmed)) { $list.Add($trimmed) }
        }
    }
    foreach ($origin in $Origins) {
        if (-not $list.Contains($origin)) { $list.Add($origin) }
    }
    return ($list -join ',')
}
if ($Containers) {
    $containerWebPort = Get-Conf 'DOCQA_WEB_PORT'
    if (-not $containerWebPort) { $containerWebPort = '18090' }
    $env:DOCQA_CORS_ALLOWED_ORIGINS = Add-CorsOrigin (Get-Conf 'DOCQA_CORS_ALLOWED_ORIGINS') @(
        "http://127.0.0.1:$containerWebPort", "http://localhost:$containerWebPort")
} else {
    $env:DOCQA_CORS_ALLOWED_ORIGINS = Add-CorsOrigin (Get-Conf 'DOCQA_CORS_ALLOWED_ORIGINS') @(
        "http://127.0.0.1:$webPort", "http://localhost:$webPort")
}

# -----------------------------------------------------------------------------
# 1.5 预检两处「启动不报错、用的时候才塌」的配置
# -----------------------------------------------------------------------------
# 占位符 key 过得了 Settings（它只校验类型），OpenAIPlanner 要到生成那一步才带 401 出去，
# 而网关把所有上游异常统一塌成 AGT-UPSTREAM-001，日志里看不出是凭据问题。
# 这里把它压回启动期：显式降级到 offline-extractive（项目自带的无凭证演示路径），
# 让本地问答仍然给得出答案，而不是给得出 503。
$llmOfflineFallback = $false
if ((Get-Conf 'DOCQA_AI_LLM_PROVIDER') -eq 'openai') {
    $llmKey = Get-Conf 'DOCQA_AI_LLM_API_KEY'
    if (-not $llmKey -or $llmKey.StartsWith('CHANGE_ME')) {
        $llmOfflineFallback = $true
        Write-Host '   注意：DOCQA_AI_LLM_PROVIDER=openai，但 DOCQA_AI_LLM_API_KEY 仍是占位符，且本机未找到 DASHSCOPE_API_KEY。'
        Write-Host '         本次运行把数据面生成降级为 offline-extractive（抽取式，不调外部模型）。'
        Write-Host '         要真实模型回答：设置 DASHSCOPE_API_KEY 后重跑（推荐，密钥不落盘），或把 key 填进 local.env。'
    }
}

# 种子开关一旦打开，摘要就必须在启动期可用：DemoUserSeeder 对非 BCrypt 形态和 cost < 12
# 都抛 IllegalStateException，user-service 会在 [6/8] 直接起不来，现象像「构建坏了」。
if ((Get-Conf 'DOCQA_DEMO_USER_ENABLED') -eq 'true') {
    $demoHash = Get-Conf 'DOCQA_DEMO_PASSWORD_HASH'
    $m = [regex]::Match($demoHash, '^\$2[aby]\$(\d{2})\$[./A-Za-z0-9]{53}$')
    if (-not $m.Success) {
        throw 'DOCQA_DEMO_USER_ENABLED=true 但 DOCQA_DEMO_PASSWORD_HASH 不是合法 BCrypt 摘要（模板占位符 CHANGE_ME_BCRYPT_HASH 不算）。'
    }
    if ([int] $m.Groups[1].Value -lt 12) {
        throw ("DOCQA_DEMO_PASSWORD_HASH 的 BCrypt cost={0} 低于种子账号下限 12；请用 cost 12 重新生成摘要。" -f [int] $m.Groups[1].Value)
    }
}

# -----------------------------------------------------------------------------
# 2. Docker Desktop + 基础设施
# -----------------------------------------------------------------------------
Write-Host '==> [2/8] 检查 Docker Desktop 并启动基础设施'
docker info 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Docker Desktop 未运行；请先打开 Docker Desktop，再执行本脚本。' }

# 管道给 docker exec -i 的 SQL 必须是 UTF-8 字节（PS5.1 默认 ASCII 会毁掉中文）
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
if ($WithLangfuse) {
    docker compose -f $compose --profile langfuse up -d
} else {
    docker compose -f $compose up -d
}
if ($LASTEXITCODE -ne 0) { throw 'docker compose up 失败；查看上面的输出。' }

# -----------------------------------------------------------------------------
# 3. 等 MySQL 健康
# -----------------------------------------------------------------------------
Write-Host '==> [3/8] 等待 docqa-mysql 就绪'
$deadline = (Get-Date).AddMinutes(3)
do {
    Start-Sleep -Seconds 3
    $health = docker inspect -f '{{.State.Health.Status}}' docqa-mysql 2>$null
} until ($health -eq 'healthy' -or (Get-Date) -ge $deadline)
if ($health -ne 'healthy') { throw 'MySQL 未在 3 分钟内就绪；docker logs docqa-mysql 查看。' }

# -----------------------------------------------------------------------------
# 3.5 预建 MQ topic（旧 WSL 脚本有此步，迁移时遗漏会让 document-service 的
#     MQ 消费 lag 探针查不到 %RETRY% 路由，readiness 一直 DOWN）
#     三个坑与 AgentFlow 同源：
#     1) namesrv 是独立容器，broker 容器内的 127.0.0.1 够不到它，走 docker 网络主机名；
#     2) mqadmin 失败仍返回退出码 0，按 topicRoute 输出有无 brokerDatas 判定；
#     3) broker TCP 健康通过 ≠ 完成首次 namesrv 注册（~30s 周期），带重试窗口。
#     HOME=/tmp：命名卷属主问题让 rocketmq 用户建不了工具日志目录。
# -----------------------------------------------------------------------------
Write-Host '==> [3.5/8] 预建 MQ topic（消费端 readiness 依赖路由存在）'
$namesrvPort = Get-Conf 'DOCQA_ROCKETMQ_NAMESRV_PORT'
$topics = @('parse-requested', 'parse-completed', 'parse-failed',
            'vector-change-requested', 'vector-change-completed', 'audit-event',
            # examineConsumeStats 读位点时会查 %RETRY%<group> 路由；冷启动无重试消息时
            # topic 不存在 → CODE 17 → document-service 的 mq health indicator 误判 DOWN。
            '%RETRY%document-service-parse-result', '%RETRY%document-vector-result',
            '%RETRY%audit-service-audit-event',
            '%RETRY%ai-python-parse-worker', '%RETRY%ai-python-vector-worker')
foreach ($t in $topics) {
    $ok = $false
    foreach ($i in 1..18) {
        docker exec -e HOME=/tmp docqa-rmq-broker sh -c "sh mqadmin updateTopic -n rocketmq-namesrv:$namesrvPort -c DefaultCluster -t $t" *> $null
        $route = docker exec -e HOME=/tmp docqa-rmq-broker sh -c "sh mqadmin topicRoute -t $t -n rocketmq-namesrv:$namesrvPort" 2>$null
        if ($route -match 'brokerDatas') { $ok = $true; break }
        Start-Sleep -Seconds 5
    }
    if (-not $ok) { throw "预建 topic $t 失败：90s 内 namesrv 始终查不到路由（docker logs docqa-rmq-broker）" }
}

# -----------------------------------------------------------------------------
# 4. 幂等重放最小权限授权（复用 ops/sql/least-privilege.sql.tmpl）
#    账号 host 必须是 '%'：Windows 侧经端口映射连入时，MySQL 看到的是 bridge 网关地址，
#    不是 localhost。模板只做加法（CREATE USER IF NOT EXISTS + GRANT），可重复执行。
#    口令走容器自带的 MYSQL_ROOT_PASSWORD，不写进命令行：-p 形式的口令在
#    docker top / 容器内 ps 里是明文可见的。
# -----------------------------------------------------------------------------
$accountHost = '%'
# 幂等建库兜底：infra 的 initdb 只对「全新空卷」生效；若卷已初始化过但库不存在
# （例如旧卷迁移、initdb 挂载前创建的数据卷），授权重放会撞 ERROR 1049 直接中断。
# CREATE DATABASE 不可重复执行，故先查 information_schema 再建。
# 用 -e MYSQL_PWD 直接传给 mysql，不套 sh -c：三层引号（PowerShell→argv→sh）会把
# -e "SQL ... 'docqa' ..." 的内层引号吃掉，导致 SQL 语法错或退出码非 0。
$dbRootPw = Get-Conf 'DOCQA_DB_PASSWORD'
$dbCheck = @(
    '-e', "MYSQL_PWD=$dbRootPw", 'docqa-mysql', 'mysql', '-N', '-B', '-uroot',
    '-e', "SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='docqa';"
)
$dbExists = docker exec @dbCheck 2>$null
if ("$dbExists" -notmatch '1') {
    Write-Host '==> [3.8/8] docqa 库不存在，幂等创建'
    $dbCreate = @(
        '-e', "MYSQL_PWD=$dbRootPw", 'docqa-mysql', 'mysql', '-uroot',
        '-e', 'CREATE DATABASE IF NOT EXISTS docqa CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;'
    )
    docker exec @dbCreate 2>$null | Out-Null
    # 建完立即重查，以库是否真实存在为准（不信可能被警告污染的 $LASTEXITCODE）
    $dbExists = docker exec @dbCheck 2>$null
    if ("$dbExists" -notmatch '1') { throw '创建 docqa 库失败；docker logs docqa-mysql 查看。' }
}
# 冷启动空库时预建 Flyway 账本表，打破授权循环依赖：
# document-service 内嵌 Flyway 用 ss_migrator 账号读/写 flyway_schema_history，
# 而该账号的授权由下面的重放步骤下发——账本表不存在 → 授权被过滤 → Flyway 读不到账本
# → document-service 起不来 → grants-finalize 永远等不到它 healthy。这里用 root 幂等建
# 一张结构对齐 Flyway 10.x 的空表（CREATE TABLE IF NOT EXISTS 不碰已存在的表），
# 让它进入 $existingTables 从而拿到 GRANT，循环即解开。
$historyCheck = @(
    '-e', "MYSQL_PWD=$dbRootPw", 'docqa-mysql', 'mysql', '-N', '-B', '-uroot',
    '-e', "SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA='docqa' AND TABLE_NAME='flyway_schema_history';"
)
$historyExists = docker exec @historyCheck 2>$null
if ("$historyExists" -notmatch '1') {
    Write-Host '==> [3.9/8] 预建 flyway_schema_history（解开迁移账号授权循环依赖）'
    $historyDdl = @'
CREATE TABLE IF NOT EXISTS `flyway_schema_history` (
  `installed_rank` int NOT NULL,
  `version` varchar(50) DEFAULT NULL,
  `description` varchar(200) NOT NULL,
  `type` varchar(20) NOT NULL,
  `script` varchar(1000) NOT NULL,
  `checksum` int DEFAULT NULL,
  `installed_by` varchar(100) NOT NULL,
  `installed_on` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `execution_time` int NOT NULL,
  `success` tinyint(1) NOT NULL,
  PRIMARY KEY (`installed_rank`),
  KEY `flyway_schema_history_s_idx` (`success`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
'@
    $historyCreate = @(
        '-e', "MYSQL_PWD=$dbRootPw", 'docqa-mysql', 'mysql', '-uroot', 'docqa', '-e', $historyDdl
    )
    docker exec @historyCreate 2>$null | Out-Null
    $historyExists = docker exec @historyCheck 2>$null
    if ("$historyExists" -notmatch '1') { throw '预建 flyway_schema_history 失败；docker logs docqa-mysql 查看。' }
}
if (-not $SkipGrants) {
    Write-Host '==> [4/8] 幂等重放最小权限授权'
    $tplPath = Join-Path $root 'ops/sql/least-privilege.sql.tmpl'
    $sql = Get-Content -LiteralPath $tplPath -Raw -Encoding UTF8
    $sql = $sql.Replace('__ACCOUNT_HOST__', $accountHost)
    $sql = $sql.Replace('__MIGRATOR_PASSWORD__', (Get-Conf 'DOCQA_MIGRATOR_DB_PASSWORD'))
    $sql = $sql.Replace('__APP_PASSWORD__',     (Get-Conf 'DOCQA_APP_DB_PASSWORD'))
    $sql = $sql.Replace('__AUDIT_PASSWORD__',   (Get-Conf 'DOCQA_AUDIT_DB_PASSWORD'))
    # 新表由 document-service 启动期的 Flyway 创建，此刻可能还不存在：整份重放会撞
    # ERROR 1146 把启动打断。这里只放行「表已存在」的逐表 GRANT，缺表的记下来，
    # 等服务起来后在 [6b] 补齐并对账——授权不会被静默跳过。
    $existingTables = @(
        ("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA='docqa';" |
            docker exec -i docqa-mysql sh -c 'export MYSQL_PWD=$MYSQL_ROOT_PASSWORD; exec mysql -N -B -uroot' 2>$null) |
            ForEach-Object { "$_".Trim() } | Where-Object { $_ -ne '' -and $_ -notmatch '^mysql: ' }
    )
    $deferredTables = @()
    $keptLines = New-Object System.Collections.Generic.List[string]
    # 模板里的 GRANT 存在跨行写法（如 flyway_schema_history 那条：GRANT 权限在上一行、
    # ON `docqa`.`table` 在下一行）。按单行匹配会漏掉这些语句，空库重放时撞 ERROR 1146。
    # 先把跨行语句折叠为单行再判断，确保每条 GRANT 都经过「表是否存在」过滤。
    $folded = [regex]::Replace($sql, '(?ms)^GRANT\b.*?;', {
        param($m) ($m.Value -replace '\s*\r?\n\s*', ' ')
    })
    foreach ($line in ($folded -split "`r?`n")) {
        if ($line -match '^GRANT\s.+ON\s+`docqa`\.`([A-Za-z0-9_]+)`') {
            $table = $Matches[1]
            if ($existingTables -contains $table) {
                $keptLines.Add($line)
            } else {
                $deferredTables += $table
            }
        } else {
            $keptLines.Add($line)
        }
    }
    if ($deferredTables.Count -gt 0) {
        Write-Host ("   待补授权（表尚未创建，服务启动后补）：{0}" -f ($deferredTables -join ', '))
    }
    $sqlToRun = $keptLines -join "`n"
    $sqlToRun | docker exec -i docqa-mysql sh -c 'export MYSQL_PWD=$MYSQL_ROOT_PASSWORD; exec mysql --default-character-set=utf8mb4 -N -B -uroot docqa' 2>&1 |
        Select-Object -Last 4 | ForEach-Object { Write-Host "   $_" }
    if ($LASTEXITCODE -ne 0) { throw '授权重放失败；确认 docqa 库与 flyway_schema_history 表已导入。' }
} else {
    Write-Host '==> [4/8] 跳过授权重放（-SkipGrants）'
}

# 授权是逐表枚举的，固定的失配点是「Flyway 加了表、模板没跟上」。
# 它不会让任何进程起不来，只在运行时以 ERROR 1142 → SQLState 42000 →
# BadSqlGrammarException 的形式出现，日志只剩一行异常类型名。
# audit_relay_cursor 漏授权时，网关 outbox relay 就按 5s 一次的节奏这样空转。
# 所以这里当场对账：库里的每张业务表都必须在 ss_app 的授权面上。
$gapSql = @"
SELECT t.TABLE_NAME
FROM information_schema.TABLES t
LEFT JOIN information_schema.TABLE_PRIVILEGES p
       ON p.TABLE_SCHEMA = t.TABLE_SCHEMA
      AND p.TABLE_NAME = t.TABLE_NAME
      AND p.GRANTEE = '''ss_app''@''$accountHost'''
WHERE t.TABLE_SCHEMA = 'docqa'
  AND t.TABLE_TYPE = 'BASE TABLE'
  -- flyway_schema_history 是迁移账本；reminder / reminder_trigger 是 v3.0.0 退役表，
  -- 运行期无服务读写，模板刻意不授 ss_app（见 least-privilege.sql.tmpl 与
  -- apply-least-privilege.ps1 的 $retiredTables），对账必须同样放行。
  AND t.TABLE_NAME NOT IN ('flyway_schema_history', 'reminder', 'reminder_trigger')
  AND p.TABLE_NAME IS NULL
ORDER BY t.TABLE_NAME;
"@
$gaps = @(($gapSql | docker exec -i docqa-mysql sh -c 'export MYSQL_PWD=$MYSQL_ROOT_PASSWORD; exec mysql -N -B -uroot docqa' 2>$null |
    ForEach-Object { "$_".Trim() }) | Where-Object { $_ -ne '' -and $_ -notmatch '^mysql: ' })
if ($gaps.Count -gt 0) {
    throw ("未授给 ss_app 的表：{0}；把表名补进 ops/sql/least-privilege.sql.tmpl 与 ops/sql/apply-least-privilege.ps1 的 `$businessTables 后重跑。" -f ($gaps -join ', '))
}

# -----------------------------------------------------------------------------
# 4.5 pgvector 结构：MySQL 侧有 Flyway 账本，PG 侧没有，只能在这里幂等重放。
#     现象：docqa_vec 是空库时数据面 /health/ready 依旧报 pg: ok（它只做 SELECT 1），
#     问答要等检索撞上「表不存在」才塌成 AGT-UPSTREAM-001，日志只留一行 RETRIEVAL_FAILED。
#     WSL → Docker 迁移只恢复了 MySQL 卷，PG 卷是空的，这一步补的就是那次遗漏。
#     005 不必单独重放：006 已包含去默认值与 NOT NULL，并在空租户行存在时 fail-closed；
#     存量环境若因此中止，先用 backfill_tenant_id --mapping ... --apply 自动回填并收紧。
#     SQL 走 docker cp + psql -f，不走管道：002 把 CJK 正则字符类直接写进语句，
#     PowerShell 的编码转换会把字节改掉。迁移脚本本身带 IF NOT EXISTS / COMMENT ON，可重复执行。
#     -U/-d 写死对齐 compose 的 POSTGRES_USER/DB；容器内 psql 走 unix socket，
#     镜像 initdb 默认 trust local，所以这条链路不需要 PG 口令。
# -----------------------------------------------------------------------------
Write-Host '==> [4.5/8] 幂等重放 pgvector 结构（001-004 + 006 回填闸门 + 007 CJK 索引）'
$deadline = (Get-Date).AddMinutes(3)
do {
    Start-Sleep -Seconds 3
    $pgHealth = docker inspect -f '{{.State.Health.Status}}' docqa-pg 2>$null
} until ($pgHealth -eq 'healthy' -or (Get-Date) -ge $deadline)
if ($pgHealth -ne 'healthy') { throw 'docqa-pg 未在 3 分钟内就绪；docker logs docqa-pg 查看。' }

$migrations = Join-Path $root 'ai-python\migrations'
foreach ($f in @('001_chunk_embedding_1024.sql', '002_chunk_lexical_index.sql',
                 '003_chunk_embedding_1024_text_embedding_v4.sql', '004_add_tenant_id.sql',
                 '006_tenant_backfill_finalize.sql', '007_cjk_extended_lexical_index.sql',
                 '008_vector_reindex_job.sql')) {
    $src = Join-Path $migrations $f
    if (-not (Test-Path -LiteralPath $src)) { throw "缺少迁移文件 ai-python\migrations\$f" }
    docker cp $src "docqa-pg:/tmp/$f" 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "docker cp 失败：$f" }
    # 重复执行时 psql 会刷一串 "already exists, skipping" NOTICE，成功时不提；
    # 只有真失败才把原文倒出来，否则启动日志里全是噪音。
    $psql = docker exec docqa-pg sh -c "exec psql -U docqa -d docqa_vec -v ON_ERROR_STOP=1 -q -f /tmp/$f" 2>&1
    if ($LASTEXITCODE -ne 0) {
        $psql | ForEach-Object { Write-Host ("   " + $_) }
        throw "pgvector 迁移失败：$f"
    }
}
$vecTables = docker exec docqa-pg psql -U docqa -d docqa_vec -tA -c "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';" 2>$null
Write-Host ("   public schema 现有 {0} 张表" -f ($vecTables -join '').Trim())

# 结构在位 ≠ 向量在位：写入走 parse / vector worker，而 worker 依赖 librocketmq 的 Linux 绑定，
# Windows 侧起不来。空表只会让检索返回 0 条，不会报错，所以这里显式提示一次。
Write-Host '   提示：本步不重建向量。文档向量需由 Linux 侧 worker 写入，否则问答检索恒为 0 条。'

# -----------------------------------------------------------------------------
# 4.6 LangFuse 初始化（仅 -WithLangfuse）：复用 postgres-vector 与 minio，
#     这里只补「新库 langfuse + bucket langfuse」两个幂等前置。
#     建库先查 pg_database：CREATE DATABASE 不可重复执行，也不能进事务块。
#     MinIO 顶层目录即 bucket，mkdir -p 就是幂等建桶，免 mc 依赖。
# -----------------------------------------------------------------------------
if ($WithLangfuse) {
    Write-Host '==> [4.6/8] LangFuse 初始化（幂等：建库 + bucket）'
    $lfDb = docker exec docqa-pg psql -U docqa -d docqa_vec -tA -c "SELECT 1 FROM pg_database WHERE datname='langfuse';" 2>$null
    if (($lfDb -join '').Trim() -ne '1') {
        docker exec docqa-pg psql -U docqa -d docqa_vec -v ON_ERROR_STOP=1 -c 'CREATE DATABASE langfuse;' 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { throw '创建 PG 库 langfuse 失败；docker logs docqa-pg 查看。' }
        Write-Host '   已创建 PG 库 langfuse'
    }
    $bucketOk = $false
    foreach ($i in 1..10) {
        docker exec docqa-minio mkdir -p /data/langfuse *> $null
        if ($LASTEXITCODE -eq 0) { $bucketOk = $true; break }
        Start-Sleep -Seconds 3
    }
    if (-not $bucketOk) { throw '创建 minio bucket langfuse 失败；docker logs docqa-minio 查看。' }
    # compose 无 restart 键：web/worker 可能在建库完成前已退出，这里再收敛一次把退出的容器拉起。
    docker compose -f $compose --profile langfuse up -d *> $null
    if ($LASTEXITCODE -ne 0) { throw 'LangFuse 容器收敛失败；查看上面的输出。' }
    Write-Host '   minio bucket langfuse 就绪；组织/项目/密钥对由容器首启 bootstrap 完成'
}

if ($Containers) {
    Write-Host '==> [5/8] -Containers：全栈 compose 起应用层（含 parse/vector worker 容器）'
    # compose 侧该开关默认 false，而非容器分支在 [7/8] 会显式设为 true。
    # 不在容器分支对齐的话，管理页的模型连接能力会被静默关掉，问答只会走离线抽取式 planner。
    $env:DOCQA_AI_MODEL_CONNECTIONS_ENABLED = 'true'
    if ($llmOfflineFallback) { $env:DOCQA_AI_LLM_PROVIDER = 'offline' }
    docker compose -f (Join-Path $root 'ops/docker-compose.infra.yml') `
                   -f (Join-Path $root 'ops/docker-compose.app.yml') up -d
    if ($LASTEXITCODE -ne 0) { throw 'compose 应用层启动失败；查看上面的输出。' }
    $gwPort = Get-Conf 'DOCQA_GATEWAY_PORT'; if (-not $gwPort) { $gwPort = '18080' }
    $webPort = Get-Conf 'DOCQA_WEB_PORT'; if (-not $webPort) { $webPort = '18090' }
    Write-Host ("  网关 http://127.0.0.1:{0} / 前端 http://127.0.0.1:{1}" -f $gwPort, $webPort)
    if ($llmDerivedFromEnv) {
        Write-Host ("  生成模型      {0}（密钥从 DASHSCOPE_API_KEY 派生，未写 local.env）" -f (Get-Conf 'DOCQA_AI_LLM_MODEL'))
    }
    Write-Host '  推迟授权由 compose 的 grants-finalize 在 document-service 就绪后补齐。'
    return
}

if ($InfraOnly) {
    if ($deferredTables -and $deferredTables.Count -gt 0) {
        Write-Host ''
        Write-Host ("注意：{0} 的授权尚未下发（表要等 document-service 的 Flyway 创建）。" -f ($deferredTables -join ', '))
        Write-Host '      只起中间件不会补授权；下次完整启动会在服务就绪后补齐并对账。'
    }
    Write-Host ''
    Write-Host 'DocQA 基础设施已启动（127.0.0.1 专属端口段，可与其他本地项目并行）：'
    Write-Host ("  MySQL {0} / PG {1} / Redis {2} / MinIO {3} / RMQ {4},{5}" -f `
        (Get-Conf 'DOCQA_DB_PORT'), (Get-Conf 'DOCQA_PG_PORT'), (Get-Conf 'DOCQA_REDIS_PORT'), `
        (Get-Conf 'DOCQA_MINIO_PORT'), (Get-Conf 'DOCQA_ROCKETMQ_NAMESRV_PORT'), (Get-Conf 'DOCQA_ROCKETMQ_BROKER_PORT'))
    if ($WithLangfuse) {
        Write-Host ("  LangFuse {0} / ClickHouse {1} / 队列 Redis {2}" -f `
            (Get-Conf 'DOCQA_LANGFUSE_PORT'), (Get-Conf 'DOCQA_CLICKHOUSE_HTTP_PORT'), (Get-Conf 'DOCQA_LANGFUSE_REDIS_PORT'))
    }
    return
}

# -----------------------------------------------------------------------------
# 5. 停旧进程 + 构建
# -----------------------------------------------------------------------------
Write-Host '==> [5/8] 停掉在跑的 DocQA 服务并构建'
& (Join-Path $PSScriptRoot 'stop-dev.ps1') -Quiet
Get-ChildItem -Path (Join-Path $backend '*/target') -Filter '*.jar.original' -Recurse -ErrorAction SilentlyContinue |
    ForEach-Object { try { [System.IO.File]::Delete($_.FullName) } catch { } }

if (-not $NoBuild) {
    Push-Location $backend
    mvn -q '-DskipTests' '-Dcheckstyle.skip=true' package
    $rc = $LASTEXITCODE
    Pop-Location
    if ($rc -ne 0) { throw 'mvn package 失败。' }
} else {
    Write-Host '   跳过构建（-NoBuild）'
}

# -----------------------------------------------------------------------------
# 6. 起 Java 服务（保持 Windows 原生进程）
# -----------------------------------------------------------------------------
# 网关只把 LangFuse 入口地址下发给管理面（空 = 禁用）；仅本次运行注入，不写 local.env。
if ($WithLangfuse) {
    $env:DOCQA_LANGFUSE_BASE_URL = ('http://127.0.0.1:{0}' -f (Get-Conf 'DOCQA_LANGFUSE_PORT'))
}
if (-not $env:DOCQA_ADMIN_SERVICE_URI) { $env:DOCQA_ADMIN_SERVICE_URI = 'http://127.0.0.1:18083' }
$javaServices = @(
    @{ Name = 'user-service';     Port = 18081 },
    @{ Name = 'document-service'; Port = 18082 },
    @{ Name = 'admin-service';    Port = 18083 },
    @{ Name = 'audit-service';    Port = 0 },
    @{ Name = 'agent-gateway';    Port = 18080 }
)
foreach ($svc in $javaServices) {
    $dir = Join-Path $backend (Join-Path $svc.Name 'target')
    $jar = Get-ChildItem -Path $dir -Filter ($svc.Name + '-*.jar') -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -notmatch 'sources|tests|original' } | Select-Object -First 1
    if (-not $jar) { throw ("未找到 {0} 的 jar；请先构建。" -f $svc.Name) }
    $argList = @('-jar', $jar.FullName)
    if ($svc.Port -gt 0) { $argList += ('--server.port={0}' -f $svc.Port) }
    $label = if ($svc.Port -gt 0) { ':' + $svc.Port } else { '(no web port)' }
    Write-Host ("==> [6/8] 启动 {0} {1}" -f $svc.Name, $label)
    Start-Process -FilePath 'java' -WorkingDirectory $backend -ArgumentList $argList `
        -RedirectStandardOutput (Join-Path $logs ($svc.Name + '.out.log')) `
        -RedirectStandardError  (Join-Path $logs ($svc.Name + '.err.log')) -WindowStyle Hidden
}
if ($WithLangfuse) { $env:DOCQA_LANGFUSE_BASE_URL = $null }

if ($deferredTables -and $deferredTables.Count -gt 0 -and -not $SkipGrants) {
    Write-Host '==> [6b] 补齐新表授权并对账'
    $waitDeadline = (Get-Date).AddSeconds(180)
    $pending = @($deferredTables)
    while ($pending.Count -gt 0 -and (Get-Date) -lt $waitDeadline) {
        Start-Sleep -Seconds 5
        $nowTables = @(
            ("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA='docqa';" |
                docker exec -i docqa-mysql sh -c 'export MYSQL_PWD=$MYSQL_ROOT_PASSWORD; exec mysql -N -B -uroot' 2>$null) |
                ForEach-Object { "$_".Trim() } | Where-Object { $_ -ne '' -and $_ -notmatch '^mysql: ' }
        )
        $pending = @($pending | Where-Object { $nowTables -notcontains $_ })
    }
    if ($pending.Count -gt 0) {
        throw ("等待 180s 后这些表仍未创建：{0}；document-service 的 Flyway 没跑成功，先看 logs/document-service.err.log。" -f ($pending -join ', '))
    }
    $sql | docker exec -i docqa-mysql sh -c 'export MYSQL_PWD=$MYSQL_ROOT_PASSWORD; exec mysql --default-character-set=utf8mb4 -N -B -uroot docqa' 2>&1 |
        Select-Object -Last 2 | ForEach-Object { Write-Host "   $_" }
    if ($LASTEXITCODE -ne 0) { throw '补齐授权失败。' }

    # 覆盖率对账：缺 GRANT 在运行期只表现为 ERROR 1142 → SQLState 42000 →
    # BadSqlGrammarException（日志里只剩异常类名），所以在启动期就把它拦下来。
    $gapSql = @"
SELECT t.TABLE_NAME
  FROM information_schema.TABLES t
  LEFT JOIN information_schema.TABLE_PRIVILEGES p
    ON p.TABLE_SCHEMA = t.TABLE_SCHEMA AND p.TABLE_NAME = t.TABLE_NAME
   AND p.GRANTEE = '''ss_app''@''%'''
 WHERE t.TABLE_SCHEMA = 'docqa' AND t.TABLE_TYPE = 'BASE TABLE'
   AND t.TABLE_NAME <> 'flyway_schema_history' AND p.TABLE_NAME IS NULL
 ORDER BY t.TABLE_NAME;
"@
    $gaps = @(
        ($gapSql | docker exec -i docqa-mysql sh -c 'export MYSQL_PWD=$MYSQL_ROOT_PASSWORD; exec mysql -N -B -uroot docqa' 2>$null) |
            ForEach-Object { "$_".Trim() } | Where-Object { $_ -ne '' -and $_ -notmatch '^mysql: ' }
    )
    if ($gaps.Count -gt 0) {
        throw ("未授给 ss_app 的表：{0}；把表名补进 ops/sql/least-privilege.sql.tmpl 与 ops/sql/apply-least-privilege.ps1 的 `$businessTables 后重跑。" -f ($gaps -join ', '))
    }
    Write-Host '   覆盖率对账通过：所有业务表都已授给 ss_app'
}

$svcPort = @{}
foreach ($svc in $javaServices) { $svcPort[$svc.Name] = $svc.Port }

# -----------------------------------------------------------------------------
# 7. Python 数据面 API
#    入口用 `python -m docqa_ai.api.main`，不是 `-m uvicorn docqa_ai.api.main:app`：
#    前者的 main() 会切 WindowsSelectorEventLoopPolicy，后者绕过它，psycopg 异步连接
#    在 Proactor 循环上直接被拒，PGVector 检索恒定 503。
#    解析 / 向量 Worker 不在这里起：rocketmq-client-python 只有 Linux 的 librocketmq C 绑定。
# -----------------------------------------------------------------------------
Write-Host ("==> [7/8] 启动 Python 数据面 API :{0}" -f $aiPort)
$ai = Join-Path $root 'ai-python'
$py = Join-Path $ai '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
    throw ("未找到 {0}；请先在 ai-python 下执行 python -m venv .venv 并按 README.md 安装依赖。" -f $py)
}
# 数据面的生产判定「默认最严」：没有任何环境信号就要求 DOCQA_AI_INTERNAL_TOKEN，缺失即 fail-fast。
# 本地 dev 形态是两端都不启用这层内部鉴权（见 agent-gateway 的 WebClientConfiguration），
# 所以只给这个子进程声明 dev，且取值必须是 dev/test/prod 之一（Settings 用 Literal 校验）。
$env:DOCQA_AI_ENVIRONMENT = 'dev'
if ($llmOfflineFallback) { $env:DOCQA_AI_LLM_PROVIDER = 'offline' }
# 本地 dev 默认打开界面模型连接解析：没有生效连接时回退 env provider（行为不变），
# 有连接则按请求用界面配置的模型。额度前置由 local.env 的正值保证。
$env:DOCQA_AI_MODEL_CONNECTIONS_ENABLED = 'true'
# 第二路 OTLP 导出只在显式 -WithLangfuse 时打开；pk/sk/endpoint 由 local.env 注入。
if ($WithLangfuse) { $env:DOCQA_AI_LANGFUSE_TRACING_ENABLED = 'true' }
Start-Process -FilePath $py -ArgumentList @('-u', '-m', 'docqa_ai.api.main') -WorkingDirectory $ai `
    -RedirectStandardOutput (Join-Path $logs 'ai-api.out.log') `
    -RedirectStandardError  (Join-Path $logs 'ai-api.err.log') -WindowStyle Hidden
$env:DOCQA_AI_ENVIRONMENT = $null
if ($llmOfflineFallback) { $env:DOCQA_AI_LLM_PROVIDER = $null }
$env:DOCQA_AI_MODEL_CONNECTIONS_ENABLED = $null
if ($WithLangfuse) { $env:DOCQA_AI_LANGFUSE_TRACING_ENABLED = $null }

$deadline = (Get-Date).AddSeconds(90)
while ((Get-Date) -lt $deadline -and -not (Test-Port $aiPort)) { Start-Sleep -Milliseconds 700 }
if (-not (Test-Port $aiPort)) { throw "Python 数据面 :$aiPort 未在 90s 内监听；查看 logs\ai-api.err.log。" }

# -----------------------------------------------------------------------------
# 8. 前端 dev server
#    代理目标必须显式覆盖：vite.config.ts 的兜底是 WSL 旧路线的 808x，这里按上面
#    同一张 $javaServices 表生成，两处不会漂移；漏一条前缀不是报错而是静默降级成 SPA fallback。
#    直接 node 跑仓库内的 vite.js 而不是 npm run dev：命令行里带仓库绝对路径，
#    stop-dev.ps1 才能按归属证据收掉它（cmd/npm 包装层的命令行里没有这个路径）。
# -----------------------------------------------------------------------------
Write-Host ("==> [8/8] 启动前端 dev server :{0}" -f $webPort)
$web = Join-Path $root 'frontend-vue'
$viteJs = Join-Path $web 'node_modules\vite\bin\vite.js'
if (-not (Test-Path -LiteralPath $viteJs)) {
    Write-Host '   首次运行：npm install（可能需要几分钟）'
    Push-Location $web
    npm install --no-audit --no-fund 2>&1 | Select-Object -Last 3 | ForEach-Object { Write-Host "   $_" }
    $rc = $LASTEXITCODE
    Pop-Location
    if ($rc -ne 0 -or -not (Test-Path -LiteralPath $viteJs)) { throw 'npm install 失败；查看上面的输出。' }
}
$node = (Get-Command node -ErrorAction SilentlyContinue).Source
if (-not $node) { throw '未找到 node；请安装 Node.js 22+ 并确保它在 PATH 中。' }
$env:VITE_PROXY_AUTH_URL     = ('http://127.0.0.1:{0}' -f $svcPort['user-service'])
$env:VITE_PROXY_DOCUMENT_URL = ('http://127.0.0.1:{0}' -f $svcPort['document-service'])
$env:VITE_PROXY_GATEWAY_URL  = ('http://127.0.0.1:{0}' -f $svcPort['agent-gateway'])
$env:VITE_MINIO_URL          = ('http://127.0.0.1:{0}' -f (Get-Conf 'DOCQA_MINIO_PORT'))
Start-Process -FilePath $node -ArgumentList @($viteJs, '--host', '127.0.0.1') -WorkingDirectory $web `
    -RedirectStandardOutput (Join-Path $logs 'frontend.out.log') `
    -RedirectStandardError  (Join-Path $logs 'frontend.err.log') -WindowStyle Hidden

$deadline = (Get-Date).AddSeconds(60)
while ((Get-Date) -lt $deadline -and -not (Test-Port $webPort)) { Start-Sleep -Milliseconds 500 }
if (-not (Test-Port $webPort)) { throw "前端 :$webPort 未在 60s 内监听；查看 logs\frontend.out.log。" }

Write-Host ''
Write-Host 'DocQA 已启动：'
Write-Host ("  前端          http://127.0.0.1:{0}" -f $webPort)
Write-Host ("  网关          http://127.0.0.1:{0}" -f $svcPort['agent-gateway'])
Write-Host ("  Python 数据面 http://127.0.0.1:{0}" -f $aiPort)
Write-Host ("  MinIO 控制台  http://127.0.0.1:{0}" -f (Get-Conf 'DOCQA_MINIO_CONSOLE_PORT'))
if ($WithLangfuse) {
    Write-Host ("  LangFuse      http://127.0.0.1:{0}（首启账号 admin@docqa.local，口令在 local.env，未回显）" -f (Get-Conf 'DOCQA_LANGFUSE_PORT'))
}
Write-Host ("  基础设施      MySQL {0} / PG {1} / Redis {2} / RMQ {3},{4},{5}" -f `
    (Get-Conf 'DOCQA_DB_PORT'), (Get-Conf 'DOCQA_PG_PORT'), (Get-Conf 'DOCQA_REDIS_PORT'), `
    (Get-Conf 'DOCQA_ROCKETMQ_NAMESRV_PORT'), (Get-Conf 'DOCQA_ROCKETMQ_BROKER_PORT'), `
    (Get-Conf 'DOCQA_ROCKETMQ_VIP_PORT'))
Write-Host '  停止          scripts/stop-dev.ps1         （只停应用进程）'
Write-Host '                scripts/stop-dev.ps1 -Infra （连容器一起停，卷保留）'
if ($llmDerivedFromEnv) {
    Write-Host ("  生成模型      {0}（密钥从 DASHSCOPE_API_KEY 派生，未写 local.env）" -f (Get-Conf 'DOCQA_AI_LLM_MODEL'))
} elseif ($llmOfflineFallback) {
    Write-Host '  生成模型      offline-extractive（LLM key 是占位符且本机无 DASHSCOPE_API_KEY，本次不调外部模型）'
}
Write-Host '  解析 / 向量 Worker 依赖 librocketmq 的 Linux 绑定，不在 Windows 侧启动；'
Write-Host '                因此本步之后新上传的文档不会写入向量，检索命中数为 0。'
