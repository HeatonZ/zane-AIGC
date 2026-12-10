# Python + PostgreSQL 新后端总架构与分期重构设计计划

本提交仅包含计划，不修改运行代码、依赖锁、数据库、部署或 CI。

## 范围与交付物

- 交付中文总架构设计文档 `docs/backend-redesign.md`，对照基线 `origin/main`（`ab9cf58`）给出可落地的目标架构、数据模型与分期迁移方案。
- 同步增量更新 `docs/source-architecture.md`（补充基线至 `ab9cf58`、标注 PR #46 `--private-source-admin` 已合入状态，并增加指向 `docs/backend-redesign.md` 的导航链接）。
- 最终提交前删除本临时计划文件，净差异只保留上述两份文档。

## 四项核心架构决策

1. **后端底座**：`FastAPI + Uvicorn (ASGI) + Pydantic v2 + psycopg v3 (AsyncConnectionPool) + 显式 SQL 迁移`。
2. **JS 代码包与 `core.code`**：Python 主后端 + 独立受限 Bun Worker 专跑存量 JS 代码包和 `core.code`，新场景包逐步转向 Python。
3. **历史包袱清理**：新后端仅建设干净新模型（7 核心能力 + 规范化 PG 表），11 个退役兼容能力与已下线配置型包仅做一次性历史只读归档迁移。
4. **演进方式**：建立统一 `backend/` 底座，收编现有零散 Python 试点中有价值的模式（事务内有序加锁鉴权、预生成幂等 ID、Bun 内存前端），摒弃手写 `wsgiref`、每请求新建连接与单表 JSONB 套壳。

## 验证与风险

- 验证方式：在最终候选提交上运行 `npm run ci:local`，并由独立只读评审核对所有文件路径、表名、集合名、不变量红线及无敏感信息。
- 主要风险：文档对现役约束描述不准确或遗漏历史不变量（通过逐项对照 `ab9cf58` 源码及独立只读评审控制）；本 PR 保持 Draft 供人工确认后再合入并启动 M0 底座搭建。
