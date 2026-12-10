# M2 执行计划：工作区拆分与场景/素材核心域

## 1. 变更范围
在统一 `backend/` 底座上落地 M2（路径 B 第 2 期），拆解旧版单行 `workspace` JSON 快照读写争用，实现以下两个规范化领域并接入单源契约引擎与 `backend/app.py`：
- `backend/core/security.py`、`backend/contracts/registry.py`、`backend/app.py`：补充 `UploadQuotaLimiter`、规范化 JSON 哈希原语，以及原生二进制上传（`accept_raw_body` + `max_body_bytes`）与 HTTP `Range`/`HEAD`/`media_type` 响应支持。
- `backend/domains/scenes/`：对齐 `0001_foundation.sql` 中 `scenes`、`scene_versions`、`option_presets`、`user_drafts`、`task_drafts` 5 张表，实现行级 `revision` 乐观锁、不可变发布快照与 `publication_id` 幂等、选项预设引用保护、`diff` 对比及用户门户发布版目录。
- `backend/domains/assets/`：对齐 `0001_foundation.sql` 中 `assets`、`clip_selections` 2 张表，实现 `data_dir` 受限路径含根检查、用户上传配额限流、本人鉴权隔离、HTTP `Range`（`206`/`304`/`416`/`HEAD`）媒体读取及选片清单 `1..360` 顺序校验。
- `scripts/test_backend_m2_scenes_assets.py`：覆盖多场景并发无跨行锁冲突、不可变发布快照、`publication_id` 幂等、上传配额与范围读、双端口隔离与同进程 `/mcp` 校验及 PG SQL 契约断言。

## 2. 验证方式与风险
- 运行 `unittest`（M0 + M1 + M2 全套内存与 SQL 契约用例）、完整 `npm run ci:local` 与独立 AI 复核；清理临时计划文档后经评审通过合入 `main`。
- 风险与约束：本机环境无运行态 PostgreSQL 19 / `psycopg` 驱动，PG 仓库将通过查询录制契约测试与 `0001_foundation.sql` 约束核验，并在 PR 中明确标为未端到端实连项。
