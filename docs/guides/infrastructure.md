# 运行基建与数据边界

当前工作台只有一套业务状态：Python 主后端 + PostgreSQL 单写 + Bun 纯前端。没有 Node 服务、SQLite 镜像、`dist-server/` 或浏览器业务库。完整进程拓扑见 [source-architecture.md](../design/source-architecture.md)。

## 权威存储

- PostgreSQL 保存工作区、场景草稿与发布版本、资产目录、运行/步骤/事件、积分账本、身份与会话。终态、回执和事务性副作用在同一次事务中提交。
- 媒体、输入/输出归档、运行日志和临时文件落在源码树之外的独立数据目录（由 `--data-dir` / `--assets-root` 指定）。源码树保持只读干净。
- 迁移由宿主离线准备、显式 `--auto-migrate` 执行；不要把连接串写入仓库、前端或日志。

## 服务与执行边界

- `backend/app.py` 的 FastAPI 应用由 `OperationRegistry` 同时生成 HTTP 路由、OpenAPI、MCP 工具与 TypeScript 类型；AI 文档由 `bun run docs:ai` 生成，`bun run docs:ai:check` 与 `bun run ai:doctor` 核对同源。
- `backend/engine/queue.py` 用 PostgreSQL 承载队列、租约、回执与 Outbox；`backend/engine/scheduler.py` 控制 GPU / general / ComfyUI 并发；取消事件跨 generation 共享。
- `backend/js_worker/` 是受限 Bun 沙箱，只执行 `core.code` 与存量通用 JS 步骤；不接数据库、环境变量、网络凭据或业务写权限。
- `frontend/source.mjs` 用固定 Bun 1.3.14 在内存编译 `src/`，只提供登记页、就绪检查、固定 SVG 与哈希 `/assets/*`；不接收 `PG*`、`ZANE_*` 后端凭据或代理变量，不提供 HMR/source map/磁盘回退。
- 浏览器只经 `src/lib/contracts` 调用后端 HTTP；白名单恢复入口之外不使用浏览器存储，不保存第二份待提交业务状态。

## 启动与升级

```powershell
& $env:ZANE_PYTHON -B scripts/start.py --backend-v2-preview --with-frontend `
  --host 127.0.0.1 --port 8799 --data-dir <独立数据目录> --assets-root <独立资产目录>
```

`backend-v2-listening` 回执证明监听与静态前端就绪，不代表业务验收完成。生产使用 RuntimeHost 热更新，监听端口、连接池、队列与 worker 不随版本切换重建；准备、验证、应用与回退步骤见 [production-updates.md](production-updates.md)。

## 验证

- `bun run ci:local`：静态门禁 + Bun 单测；`bun run check` 另含前端构建。
- `bun run test:python`：Python 单测；`bun run docs:structure:check`：文档归属。
- `bun run docs:ai:check` 与 `bun run ai:doctor`：契约同源与漂移检查。
- 隔离验收使用临时端口、独立数据目录与测试数据库；不要连接正式数据，不调用真实模型生成。
