# 热更新模块全面升级：一键部署、前端跟随热更、兼容契约与接单闸排空切换

基线：`origin/main`（创建独立 worktree 时的最新主线）。本 PR 补齐热更新链路的 4 大短板并大幅简化日常操作。

## 范围

- `backend/hotupdate/contracts.py`、`scripts/test_backend_hotupdate_contracts.py`：向后兼容契约门禁（输入/输出方向、`$ref` 展开与环检测、纯文档键忽略）。
- `frontend/source.mjs`、`backend/hotupdate/frontend.py`、`backend/runtime/build.py`、`backend/hotupdate/host.py`、`scripts/start.py`、`scripts/test_backend_hotupdate_frontend.py`：前端跟随热更新（`ZANE_DEPS_ROOT` + ESM 外部依赖解析、引用计数 `ManagedFrontend`、仅前端改动时重编并随 generation 切换/回滚、`/api/v1/self/runtime-release` 同步）。
- `backend/hotupdate/admission.py`、`backend/hotupdate/production_admission.py`、`backend/hotupdate/control.py`、`backend/hotupdate/host.py`、`scripts/start.py`、`scripts/watch_production_v2.py`、`scripts/test_backend_hotupdate_release_switch.py`：新增 `allow_release_switch` / `--admission-release-switch`（JSON 键 `admissionReleaseSwitch`），打通 `open → draining → seal → switch → reopen` 自动排空切换与超时恢复。
- `backend/hotupdate/snapshot.py`、`backend/hotupdate/preflight.py`、`scripts/cutover_control.py`、`scripts/hot_update.py`、`scripts/test_backend_hotupdate_cli.py`：去重 `verify_snapshot_from_git` 重复哈希扫盘；统一接入 `--config-file`；`prepare` 支持自动命名；新增 `hot_update.py check` 与 `hot_update.py deploy` 一键流程。
- `docs/guides/production-updates.md`、`docs/README.md`、`package.json`（`0.14.3` → `0.15.0`）。

## 做法

1. **契约门禁（P1）**：保留端点不可删改、`access` 不变、已有 `mcpTool` 不变和 public 防泄露规则；参数与请求体走 input 方向兼容性（可新增可选字段/参数、放宽必填、扩大 enum），响应走 output 方向兼容性（可新增字段、收窄 enum、不可将必填变可选），未知 JSON Schema 组合键仍严格相等。
2. **前端跟随热更（P1）**：`frontend/source.mjs` 支持 `ZANE_DEPS_ROOT` 从宿主工作树解析依赖，快照目录零写入且保留 ESM tree-shaking；`ManagedFrontend` 通过线程安全引用计数控制隔离 Bun 进程生命周期，后端纯改动时复用现有前端，前端改动时启动新进程并在旧代排空后释放。
3. **接单闸与切换打通（P2）**：保留现有 `pause_only` 默认行为不变；显式启用 `--admission-release-switch` 后，候选校验在 `open` 态完成，切换时原子编排 `begin(draining)` → 轮询 `seal` → 切换指针 → `reopen`；超时自动 `reopen` 恢复旧版接单并返回阻塞摘要；崩溃后若库内处于 `draining`/`sealed` 仍保持 `uncertain=True`。
4. **运维一键化与性能优化（P0）**：`hot_update.py` 与 `cutover_control.py` 共享源码外 `--config-file` 解析；`preflight.py` 在不构建快照的情况下通过 `git diff` 与 `package.json` 版本剔除比对判定能否热更；`deploy` 一键串联 `status → check → preflight → backup → prepare → validate → apply(+drain) → verify → gc`；`verify_snapshot_from_git` 移除重复的二次磁盘校验。

## 验证方式

- 新增专项单元测试与隔离集成测试：
  - `scripts/test_backend_hotupdate_contracts.py`
  - `scripts/test_backend_hotupdate_frontend.py`（含真实 Bun `frontend/source.mjs` 无 `node_modules` 快照启动验证）
  - `scripts/test_backend_hotupdate_release_switch.py`
  - `scripts/test_backend_hotupdate_cli.py`
- 合并前运行 `bun run worktree:check` 与 `bun run ci:local`（覆盖 `typecheck`、`lint`、`docs:ai:check`、`docs:structure:check`、`test:python`、Bun 单测）。

## 风险与边界

- 不修改 7 个 `PROTECTED_BACKEND_FILES`（`db.py`、`config.py`、`errors.py`、`queue.py`、`scheduler.py`、`contracts.py`、`units.py`）和数据库迁移策略。
- 首次启用 `--admission-release-switch` 或新增宿主能力仍需一次常规重启安装新宿主；不触碰生产进程或生产数据目录。
- 所有新增子进程在 Windows 上显式携带 `CREATE_NO_WINDOW`。
