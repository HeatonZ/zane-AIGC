# 精简测试为纯单元测试并新增 PostgreSQL 自动备份工具

## 范围与目标

1. **只保留快速单元测试**：移除会真实拉起 PostgreSQL 19、真实启动 uvicorn/Bun 服务、真实跑 `git archive`/快照校验及 `ffmpeg`/RIFE GPU 推理的重型集成/端到端测试，并将残留单测中的性能瓶颈（正则回溯、HTTPServer 停机轮询、真实 sleep 等）修复至秒级。
2. **新增 PostgreSQL 自动备份与上线前备份工具**：提供独立脚本 `scripts/backup_pg.py`（含纯单元测试 `scripts/test_backup_pg.py`）和 Windows 计划任务安装脚本 `scripts/install-pg-backup-task.ps1`，并更新文档说明。
3. **版本升级**：按仓库规范将 `package.json` 与 `package-lock.json` 的版本从 `0.2.6` 升级至 `0.2.7`。

## 具体改动

### 1. 移除重型集成 / 端到端测试
- 删除 `scripts/test_backend_pg19_integration.py`（真实 `initdb`/`pg_ctl`）
- 删除 `scripts/test_backend_hotupdate_launcher.py`（真实复制源码、git 快照与多进程 `start.py`）
- 删除 `scripts/test_video_postproc_runner.py`（真实 `ffmpeg` 与 PyTorch/RIFE GPU 推理）
- 清理 `scripts/test_backend_hotupdate_host.py` 中 2 个真实 git 快照/生成物加载集成用例，保留其余 20 个纯单元测试。

### 2. 修复单元测试性能瓶颈（保持完整单测覆盖）
- `backend/core/redaction.py`：修复 `_KV_RE` 在 Unicode 模式下 `\w` 匹配中文导致的多千字符长串 $O(N^2)$ 正则回溯问题，将 `test_backend_logging.py` 从 ~15.6s 降至 1s 内。
- `scripts/test_backend_comfyui_provider.py`：`ThreadingHTTPServer.serve_forever` 显式传入 `poll_interval=0.01` 并缩短取消测试中的等待时间，消除 40 个用例每次停机等待 0.5s 的开销。
- `scripts/test_backend_ai_docs_contract.py`：在 `setUpClass` 中复用单次 `render_ai_contracts()` 结果，避免重复构建完整 FastAPI 应用与契约文档。
- `scripts/test_backend_http_connect_retry.py` & `scripts/test_backend_m7_real_generation_providers.py`：mock 退避/轮询等待时间，保留重试次数、取消和回执语义断言。

### 3. PostgreSQL 自动备份与上线前备份
- 新增 `scripts/backup_pg.py`：复用 `watch_production_v2.py` 的外部配置与安全边界（拒绝源码目录内配置/备份路径；通过子进程环境变量传递连接凭据避免出现在命令行；原子写入 `.tmp` + 可选 `pg_restore --list` 校验 + `.sha256` 校验和；按 label 安全保留最近 N 份与 N 天内备份；错误输出脱敏）。
- 新增 `scripts/test_backup_pg.py`：纯单元测试覆盖 DSN 解析、源码边界拒绝、原子写入/失败清理与保留策略。
- 新增 `scripts/install-pg-backup-task.ps1`：一键注册/卸载 Windows 计划任务（支持定时与上线前 `-RunNow`）。
- 更新 `scripts/README.md` 与 `docs/guides/production-updates.md`。

## 验证方式

- `$env:ZANE_PYTHON = "F:\soft\python_embeded\python.exe"; bun run test:python`（期望 < 10s，全通过）
- `$env:ZANE_PYTHON = "F:\soft\python_embeded\python.exe"; bun run ci:local`
- `$env:ZANE_PYTHON = "F:\soft\python_embeded\python.exe"; bun run check`
- `$env:ZANE_PYTHON = "F:\soft\python_embeded\python.exe"; bun run ai:doctor`
- PowerShell AST 语法检查 `scripts/install-pg-backup-task.ps1`

## 风险与边界

- 移除 PG19、热更新启动器与视频后处理 runner 集成测试后，这些跨进程/真实二进制链路依赖上线前数据库备份与手工/隔离环境核验保障。
- 本 PR 不在未确认的情况下向本机生产任务调度器写入真实计划任务；合并后由操作者按文档命令一键注册。
