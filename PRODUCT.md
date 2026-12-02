# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

首要读者是面试官 / 技术评审（作品集场景，2026-11-30 确认）：界面要体现工程深度与可信度，评测数据与治理能力应当可感知。产品的叙事终端用户是大学生：上传课件与文档、基于文档问答、导入课表与接收作业截止提醒。另有 ADMIN 角色使用治理后台（用户、配额、审计、模型连接、租户开关、用量、记忆）。

## Product Purpose

DocQA 是文档 RAG Agent 平台：上传 PDF / Word / PPTX / TXT，异步解析、分块、向量索引，混合检索（向量 + 词法）+ rerank，生成带引用溯源的回答（同步 + SSE 流式）；辅以课表导入、作业截止与自定义提醒，构成面向大学生的本地智能学习工作台。作为面试作品集项目，成功意味着评审者能通过界面与文档确认其工程能力是真实、完整、可复现的。

## Positioning

- 控制面（Java：认证、路由、治理、业务状态）与数据面（Python：解析、向量化、RAG）分离；前端只访问 Java 网关，AI 依赖收敛到唯一入口。
- LangGraph 决策循环 + Postgres checkpoint 断点续跑 + 高风险工具人在回路审批 + 按用户命名空间的长期记忆（默认关）。
- MCP 工具接入带白名单 / 掩码 / 预算 / 限流 / 审计治理；每用户配额 fail-closed、Kill Switch、PII 掩码前置、提示注入围栏。
- 租户隔离三层：网关授权 + pgvector 谓词纵深过滤 + 网络边界；跨租户 404。
- 本地优先：中间件、模型适配与数据都在本机或自己的服务器，课件不上传第三方。
- 真实模型评测公开且带完整口径与局限声明（见 Evidence on Hand）。

## Operating Context

- 本地 Docker 部署（`scripts/start-dev.ps1 -Containers` 全容器；网关 18080 / 前端 18090）；开发模式前端 Vite 5173（只绑 127.0.0.1）。
- Windows 开发机：解析 / 向量 worker 依赖 librocketmq Linux 绑定，必须容器承载，否则检索命中恒为 0。
- 开箱默认 offline provider（特征哈希 + 抽取式回答 + noop rerank，零外呼）；切真需 `DOCQA_AI_*` provider 环境变量 + 预算 > 0，且已有文档需重建索引。
- 全新库默认无账号；种子演示账号或自助注册二选一。管理页「模型」可界面换模型（凭据 AES-256-GCM 落库、不回显、免重启）。
- 生产边界：Python 数据面端口不得对不可信网络可达，必须配 `DOCQA_AI_INTERNAL_TOKEN`。

## Capabilities and Constraints

- 前端 Vue 3.5 + Pinia + TypeScript + Vite，无 UI 组件库，样式自持（tokens / base / components / utilities）；light / dark / auto 三态主题，auto 跟随 prefers-color-scheme。
- 用户端视图：Home / Ask / Documents / Reminders / Login / NotFound；管理端 8 个视图（Users / Quotas / Audit / Controls / TenantControls / ModelConnections / Usage / Memories）。
- 硬约束：RAG 回答正文按纯文本插值渲染、不解析 markdown（零 XSS 面）；引入富文本必须同步 `frontend-vue/tests/redlines.spec.ts` 注入白名单并配 DOMPurify。
- 硬约束：localStorage 只允许主题偏好一个键（`docqa_theme`），由 redlines 测试三重白名单守护。
- 不支持扫描件 / 图片型 PDF（无 OCR）；断点续传依赖分片会话有效期。
- 文档不一致待留意：`docs/product-guide.md` 的「真实请求一次也未发出」警告块已过时，README（2026-11-25 真实评测）为准。
- 未决：视觉方向尚未确立（无 DESIGN.md）；作品集叙事在界面上的具体呈现方式未决。

## Brand Commitments

- 名称 DocQA；Apache-2.0 © 2026 ybw0405-study；GitHub `ybw0405-study/DocQA`；产品版本 v2.2.0（与 OpenAPI 契约版本 2.6.0 是两条独立编号线）。
- 用户的 dark-matter 设计哲学**不适用于本项目**（2026-11-30 明确确认）；视觉方向由后续 new-work 决定，不受该哲学约束。
- 现有 light / dark / auto 主题机制是产品事实，后续视觉工作应保留三态能力。

## Evidence on Hand

- 真实模型评测（2026-11-25，DashScope，`text-embedding-v3` + `gte-rerank-v2`）：recall@1 0.929、recall@3/5 1.0、MRR 0.976、nDCG@5 0.979、faithfulness 均分 1.0（门禁 ≥ 0.8）；离线基线 recall@1 0.786。复现命令 `python -m docqa_ai.eval --suite all`。
- 必须随数字保留的口径：21 题自建标注集 + 2 份跨文档干扰 + 3 条负例，样本小不代表泛化；recall 系列未启用词法通道；faithfulness judge 与生成模型同源（qwen-plus），self-judging 有系统性宽容偏差；真实 PDF 黄金集（30~50 条）扩充中。
- CI / eval-nightly GitHub Actions 徽章、Release v2.2.0、CHANGELOG、三端门禁与真库契约测试。
- 无用户证言、客户案例、生产部署或性能基准数据——未来工作不得虚构。

## Product Principles

1. 可信优先：任何能力宣称与指标必须带口径与边界，宁可展示局限也不夸大。
2. 工程深度可感知：治理、审计、隔离、评测不是纯后端事实，界面应让评审者看见它们。
3. 引用溯源是回答体验的核心：答案必须能定位到具体文档与片段。
4. 安全边界是产品事实：纯文本渲染、存储白名单、网络边界等约束不得为视觉效果让路。
5. 本地优先：课件与数据不出本机，是产品对用户的真实承诺。
