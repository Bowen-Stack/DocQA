# 安全策略

## 支持版本

| 版本 | 安全更新 |
|---|---|
| 2.x | ✅ 支持 |
| 1.x | ❌ 不再维护（2.0.0 含 BREAKING 变更，升级方式见 [CHANGELOG](CHANGELOG.md)「升级指引」） |
| < 1.0 | ❌ 不再维护 |

## 报告漏洞

**请勿在公开 Issue、Pull Request 或讨论区披露安全漏洞。**

推荐使用 GitHub 的私密漏洞报告功能：

1. 打开 <https://github.com/Bowen-Stack/DocQA/security/advisories/new>
2. 填写受影响版本、复现步骤、影响范围与可能的修复建议
3. 如需加密沟通，可在报告中说明，维护者会提供进一步联系方式

也可以发送邮件至 **1448943162@qq.com**，标题以 `[SECURITY]` 开头。

### 报告中请包含

- 受影响的组件（前端 / Java 控制面 / Python 数据面 / 中间件）
- 受影响的版本或提交 SHA
- 复现步骤或最小 PoC
- 影响评估（信息泄露、越权、拒绝服务、RCE 等）
- 你希望的处理方式与可公开时间

### 响应时间

- 48 小时内确认收到报告
- 7 天内给出初步评估与修复计划
- 修复发布后，经报告者同意会在 `CHANGELOG.md` 中致谢

## 范围

以下问题属于安全范围：

- 认证与授权绕过（JWT、刷新令牌、RBAC、越权访问）
- 文件上传/解析链路中的路径穿越、SSRF、XXE、反序列化
- 注入类问题（SQL、命令、模板、Prompt 注入导致的数据越权）
- 敏感信息泄露（密钥、PII、日志中的凭据）
- 依赖组件的已知高危漏洞
- 审计日志被绕过或被篡改

以下问题通常不属于安全范围：

- 需要物理接触设备或已获取本机管理员权限的攻击
- 仅影响本机开发环境的配置问题（如未启用 TLS 的本地回环）
- 社会工程、钓鱼、拒绝服务中的资源耗尽类问题（除非可稳定复现且影响显著）
- 第三方依赖的 0day（请同时上报上游）

## 安全基线

本项目在设计与实现中遵循以下基线：

- 仓库内不存放任何真实凭据；所有连接串与口令通过 `DOCQA_*` 环境变量注入
- 密码使用 BCrypt 哈希；访问令牌短期有效，刷新令牌使用 HttpOnly Cookie 并轮换
- 数据库按最小权限拆分为 `ss_migrator` / `ss_app` / `ss_audit` 三类账号
- 审计表 `audit_event` 对运行时账号只允许 `SELECT` / `INSERT`
- 前端禁止内联脚本与 `v-html` 渲染用户内容，CSP 由网关下发
- 上传文件在解析前做类型与大小校验，解析 worker 运行在独立进程

## 已知限制

- 本地开发默认使用 HTTP 回环地址，生产部署必须启用 TLS
- `main` 已启用 GitHub Branch Protection（必须走 PR、三端 CI required status checks 全绿、
  管理员同受约束、线性历史），见 [git-workflow.md](docs/00-infra/git-workflow.md)。
  但当前 `required_approving_review_count=0`、`require_code_owner_reviews=false`，
  即 0 审批即可合并、CODEOWNERS 不强制；补强步骤见 [CONTRIBUTING.md](CONTRIBUTING.md) 第 10 节
- 代码扫描：仓库内已新增 `.github/workflows/security.yml`（CodeQL / dependency-review / npm audit），
  **合并推送到 `main` 后才开始运行**，本轮尚未在远端生效；仓库级 `secret scanning` /
  `push protection` / 有效性检查仍需在 Settings → Code security and analysis 手动开启
