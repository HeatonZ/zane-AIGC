# scripts/ 脚本说明

`scripts/` 里的生产/构建/运维脚本平铺在 `scripts/` 根；自动化单元测试与测试夹具统一放在仓库根的 `tests/` 目录。运行时入口是 `scripts/start.py`（Python 主后端）；前端由 `frontend/source.mjs`（Bun 1.3.14）从源码在内存编译，没有 `dist-server/`。

## 三类脚本

- **单元测试**：Bun 侧用 `*.test.ts` / `*.test.mjs`，由 `run-tests.mjs` 扫描 `src/`、`scripts/`、`tests/`、`scene-packages/` 发现并调用 `bun test`；Python 侧用 `test_*.py`，由 `run-python-tests.mjs` 在 `tests/` 下发现。各目录的自动化测试只保留快速纯单元测试，单文件可用 `bun run test:file -- <path>`，`test:file` / `test:changed` 同样覆盖这三个目录。
- **运维/生命周期（语义名）**：`start.py`、`runtime_config.py`、`start-hidden.vbs`、`install-autostart-task.ps1`、`hot_update.py`、`cutover_control.py`、`setup_backend_venv.py`、`backup_pg.py`、`install-pg-backup-task.ps1` 等。不参与自动发现，由显式命令或登录自启单次调用；业务状态归 Python + PostgreSQL，脚本不承担第二份业务状态。
- **构建/检查**：`lint.mjs`、`check.mjs`、`check-docs-structure.mjs`、`architecture-boundaries.mjs`、`export-ai-contract.mjs`、`check-ai-access.mjs`、`run-tests.mjs`、`run-python-tests.mjs`。经 `bun run lint`、`bun run check`、`bun run docs:structure:check`、`bun run docs:ai`、`bun run ai:doctor` 等命令调用。`check-ai-access.mjs` 调用的 `backend/contracts/ai_doctor.py` 只读核对生成物与后端 OperationRegistry，不启动服务。

## Tela 显式生命周期集成

`test_*.py` 自动发现仅运行快速单元回归；`tela_lease_lifecycle.py` 不参与自动发现。显式运行：

```bash
<python> -B -m unittest scripts.tela_lease_lifecycle -v
```

该集成不启动 Tela/GPU/生产服务，只生成轻量 Python 子进程；覆盖系统租约争用、不同 name 隔离、释放重获和 Windows 父进程死亡（包括 CreateProcess 已创建但尚未返回的窗口）。事件文件同步全部带单调时钟截止，kill/wait/清理在 finally 中且有界。Windows Job 用例在其他平台跳过。

## 为什么不建物理子目录

`package.json` 的命令直接写死 `scripts/<文件名>`，`run-tests.mjs` 与 `run-python-tests.mjs` 依赖固定扫描路径。把脚本按类移入子目录会打断这些入口，收益低于成本，因此维持平铺。

## 新增脚本

按上面的命名约定命名，生产/构建/运维脚本本体落到 `scripts/` 根，单元测试与测试夹具统一放 `tests/`（夹具在 `tests/fixtures/`）。若改变扫描位置，必须同步修改对应的 `run-*.mjs` 与 `package.json` 命令；新增 AI 契约字段应改 `backend/contracts/` 的生成源并重跑 `bun run docs:ai`，不要手改 `docs/ai-*`。
