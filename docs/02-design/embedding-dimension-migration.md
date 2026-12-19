# Embedding 维度 / 模型切换迁移方案（DQ 运维设计）

> 背景：当前 `pgvector` 表结构、HNSW 索引、写入路径与启动守卫都绑定 **1024 维**；
> 更换 embedding 模型（维度或语义空间变化）不能只改一个配置值，也不能把新旧向量混写。
> 本方案描述从旧空间切换到新空间的零混写、可回滚流程。

## 1. 原则

- **新模型 = 新向量空间**：新表/新列族（或新 `index_version`）独立建索引，旧向量原地保留可回滚。
- **哈希空间与语义空间不可混用**：离线特征哈希向量与线上模型向量不在同一空间；README 已声明须重建索引。
- **启动期强制检查已记录模型**：API 数据面与 parse worker 启动时都会只读查询向量表
  `metadata->>'embedding_model'`；只要发现任何一条已记录模型与当前
  `DOCQA_AI_EMBEDDING_MODEL` 不一致，进程直接拒绝启动（`EmbeddingSpaceMismatch`），
  错误信息包含表名、旧模型名与新模型名。
  - 修复方式只有一种：**新建向量空间（新的向量表，通过 `DOCQA_AI_PG_TABLE` 指向它）
    并使用当前模型重建索引**；不要试图把两种模型的向量写进同一张表。
  - 检查是只读、有界的 `SELECT ... WHERE metadata->>'embedding_model' <> %s LIMIT 5`，
    不接受用高成本全表聚合作为启动前置条件。
- **切换以“读路径可验证”为准**：双写阶段只做影子读写对比，不直接对外切换回答。

## 2. 步骤

1. **创建新向量空间**
   - 新增迁移 `Vxxx__embedding_space_v2.sql`：新表 `document_chunk_vectors_v2`（维度 `D2`）
     与匹配维度的 HNSW 索引（`vector_cosine_ops`），带 `tenant_id`、`document_id`、
     `index_version`、`embedding_model` 列与联合索引；同租户/同文档授权谓词与现表逐字同形。
   - 配置新增 `DOCQA_AI_EMBEDDING_DIMENSIONS=D2` 与 `DOCQA_AI_EMBEDDING_MODEL=<new-model>`；
     启动守卫校验 D2 与表定义一致，不一致拒绝启动（fail-fast，不留到查询期）。
2. **离线回填**
   - `vector-worker` 以旧 `chunk` 文本为源，按新模型重新 embedding 写入 v2；
     记录 `embedding_model` 与 `content_hash`，重复消费幂等（唯一键 `(document_id, index_version, chunk_index, embedding_model)`）。
   - 回填期间新上传文档同时写 v1 与 v2（双写），写失败只告警并重试，不阻塞上传。
3. **影子检索校验**
   - 读路径新增影子模式：正式检索仍走 v1；同时对 v2 发一次异步影子检索，仅记录指标
     （召回重合率、R@1/R@5 差异、耗时）不改变答案。
   - 用现有 56 题人工核验集在 v2 上跑 `eval`，与 v1 baseline 对比；误拒答率不得上升。
4. **切流**
   - 配置 `DOCQA_AI_VECTOR_SPACE=v2`（或等价开关）灰度：按租户/百分比切读路径；
     切流期间 v1 停止新写入但保留只读；任何异常一键切回 v1（配置回滚，无数据回滚成本）。
5. **下线旧空间**
   - 切流稳定一个保留周期（建议 ≥ 30 天且覆盖全部租户）后：
     停止 v1 双写 → 归档/删除 v1 表与索引 → 清理配置项。

## 3. 回滚

- 切流阶段：把 `VECTOR_SPACE` 改回 `v1`，重启/热加载即可，旧数据未被删除。
- 回填阶段：v1 完全不受影响，丢弃 v2 表即可重新开始。

## 4. 启动期拒绝与排障

- 现象：启动日志/进程退出信息出现 `vector table ... contains vectors built with embedding_model=...,
  but the configured model is ...`，随后 API 或 parse worker 拒绝启动。
- 原因：同一张向量表里已存在另一模型的向量；同维度并不意味着同一个向量空间，混合后相似度排序会
  静默失真。
- 处理：
  1. 确认当前配置的 `DOCQA_AI_EMBEDDING_MODEL` 是目标模型；
  2. 新建一张目标维度的向量表（迁移脚本 + HNSW 索引，保持 tenant/document/index_version 授权列与
     现有表同形），把 `DOCQA_AI_PG_TABLE` 指向新表；
  3. 重新解析/重建全部文档索引，使新表只包含当前模型的向量；
  4. 确认新表 `metadata->>'embedding_model'` 只有当前模型后重启服务。
- 不接受「跳过检查」「只清空部分行」等临时绕过：残留旧模型向量会继续参与检索。

## 5. 验收清单

- [ ] v2 维度与 HNSW 索引与启动守卫一致（错误配置启动失败）。
- [ ] 双写幂等、不混写（每次查询只命中单一空间的表）。
- [ ] 56 题核验集 v2 指标不劣于 v1，误拒答不上升。
- [ ] 灰度切流可回滚且不回写旧空间。
- [ ] 旧空间下线流程与保留期有记录。
