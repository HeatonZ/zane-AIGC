# Zane Drama 工作台

Zane Drama 是本地私有 AIGC 工作台：场景草稿与发布、运行队列、Results 审核、资产/素材库、积分与 AI 接口统一由 Python 后端 + PostgreSQL 提供；浏览器端由 Bun 从源码编译，经 `src/lib/` HTTP 客户端与 `src/lib/contracts` 协议定义调用后端。运行不依赖 `dist-server/`，也不存在第二套业务服务。

## 环境

- Python 3.13 与项目 Python 依赖（`backend/requirements.txt`），包含 Psycopg 3 与 libpq；项目脚本使用 `-B` 运行，不在源码树写 `.pyc`。
- Python 虚拟环境留在源码树外，开发沿用现有外部 dev venv；源码整理不创建源码内 venv、不搬生产解释器或外部配置。解释器选择见 [生产更新](docs/guides/production-updates.md#生产四入口与外部解释器)。
- PostgreSQL 19：数据库、账号与 schema 迁移由宿主离线准备；启动器不建库、不建账号、不授予权限。需要迁移时显式使用 `--auto-migrate`。
- Bun 1.3.14：源码前端固定版本。若 Bun 不在 PATH，设置 `ZANE_SOURCE_BUN` 为实际可执行文件。
- 前端依赖由宿主预置；`package-lock.json` 是宿主本地锁文件，不再由 Git 跟踪、不进入热更新快照。本地锁文件中 `react`、`react-dom`、`lucide-react`、`scheduler` 的锁定版本必须与预置依赖一致；`frontend/source.mjs` 会在启动时校验。新克隆或新 worktree 需由宿主按安装流程预置该本地文件。

启动器 `scripts/start.py` 只负责进程编排与配置校验，不安装依赖、不写源码目录。运行数据、日志、媒体与临时文件放在源码树外的独立数据目录。

## 开发与验证

```bash
bun install                # 准备前端依赖；本地生成 bun.lock（不提交）
bun run dev                # Vite 开发服务器
bun run test               # Bun 单测（src/ 与 scripts/）
bun run test:file -- src/lib/api.test.ts
bun run typecheck
bun run lint
bun run check:fast         # typecheck | lint | docs:ai:check | docs:structure:check | test:python
bun run ci:local           # 合并前检查（B/C 级必跑）：check:fast + Bun 单测
bun run check              # 完整验收：前端构建 + 静态门禁 + 单测
```

Python 单测可单独运行 `bun run test:python`。设置 `ZANE_PYTHON` 可指定解释器路径。AI 契约从 `backend/` 生成：`bun run docs:ai`、`bun run docs:ai:check`；只读核对运行 `bun run ai:doctor`。文档归属校验为 `bun run docs:structure:check`。

## 从源码启动工作台

```bash
export ZANE_DATABASE_DSN='<宿主提供的受控 DSN>'
python -B scripts/start.py --backend-v2-preview \
  --with-frontend \
  --host 127.0.0.1 --port 8799 \
  --data-dir /path/to/zane-data \
  --assets-root /path/to/zane-assets
```

- 缺省只监听回环地址；非回环绑定必须显式 `--allow-lan-ingress`。公共用户入口通过 `--public-host` / `--public-port` 显式开启，仍复用同一权威服务与数据库。
- 成功输出 `backend-v2-listening` 回执；加 `--with-frontend` 时 `frontendReady=true` 表示受控 Bun 前端进程就绪。回执只证明监听就绪，不代表数据库握手、业务认证或生成能力已通过验收。
- `--production` 开启生产错误脱敏，`--secure-cookies` 标记安全 Cookie；`--release-id` 设置不含秘密的版本标识。
- `--control-stdin` 允许监督者写 `stop` 或关闭管道来正常停止。热更新、快照与 provenance 参数见 `scripts/start.py --help` 与 [production-updates.md](docs/guides/production-updates.md)。

真实模型调用、生产切换与备份恢复须按授权流程执行，见 [production-updates.md](docs/guides/production-updates.md)、[run-details.md](docs/guides/run-details.md) 与 [stability.md](docs/guides/stability.md)。

## AI 与 MCP

HTTP 与 MCP 共用 `backend/contracts/registry.py` 的操作注册表；MCP 是后端进程内的 Streamable HTTP `/mcp`，不回打本机 HTTP，不绕过身份与授权。AI 可以创建、配置、校验、发布和恢复场景，使用固定发布版本完成预检、提交、等待、审核、局部重做、素材版本管理、选片与本地合成，并按输出/步骤/逐项读取结果。

- 连接示例：[HTTP JSON](examples/mcp/http.json)、[Codex TOML](examples/mcp/codex.toml)。客户端只需指向工作台 `/mcp` 并配置 `ZANE_API_TOKEN`。
- 只读核对：`bun run ai:doctor`；手动 HTTP/MCP 闭环验收见 [ai-development.md](docs/design/ai-development.md) 与 [ai-handover.md](docs/guides/ai-handover.md)。
- `docs/ai-*` 全部由 `bun run docs:ai` 生成，禁止手编；契约变更应改 `backend/contracts/` 生成源。

## 目录与架构

- `src/`：前端页面与交互；浏览器存储只用于白名单恢复入口，由 `scripts/architecture-boundaries.mjs` 守卫。
- `backend/`：Python + PostgreSQL 唯一主后端，含 `backend/js_worker/` 受限 Bun 沙箱。
- `frontend/source.mjs`：无构建 Bun 前端编译与白名单静态服务，不接收数据库/身份/代理凭据。
- `scripts/`：Bun/Python 校验、单测、迁移与运维脚本；`examples/` 放数据、模板与样例。
- `docs/`：全部文档从 [docs/README.md](docs/README.md) 进入；当前调用链、目录职责与兼容边界以 [source-architecture.md](docs/design/source-architecture.md) 为准，数据模型见 [backend-redesign.md](docs/design/backend-redesign.md)。

## 业务能力概览

- 场景由流程定义生成输入表单；草稿与发布版本分离，运行只引用固定版本。浏览器仅保留未确认写入的 outbox，服务端 revision 决定覆盖或冲突。
- `core.llm` 步骤通过“集成连接 → 直连模型提供商”注册表调用 OpenAI Chat / Anthropic 兼容协议；凭证只由服务端读取，不进入发布快照、运行归档或日志。
- 运行元数据、步骤与事件存 PostgreSQL，输入/输出文件归档到独立数据目录；积分与回执同事务提交。
- 管理端与公共用户入口共用同一权威服务；权限由服务端身份、会话版本与实时授权决定。AI token 由管理端创建，明文只显示一次。

文档索引见 [docs/README.md](docs/README.md)，脚本说明见 [scripts/README.md](scripts/README.md)。
