# 从同一份源码启动工作台切片

工作台由 Python 主持业务状态，Bun 只从同一份源码在内存编译 React；不使用 `dist/` 或 `dist-server/`。`scripts/start.py` 是进程编排入口，不安装依赖、不建库、不授予权限，也不承载第二套业务服务。

## 前置条件

- 项目 Python 环境（验证版本 3.13.12）与 `backend/requirements.txt`；包含 Psycopg 3.3.10 / libpq。
- PostgreSQL：数据库与受限账号由宿主离线准备；连接串只通过 `ZANE_DATABASE_DSN` 或 `--database-dsn` 交给 Python，不写入仓库、前端或日志。需要应用待执行迁移时显式加 `--auto-migrate`。
- Bun 1.3.14；不在 PATH 时设置 `ZANE_SOURCE_BUN`。前端依赖须预置；`package-lock.json` 为宿主本地锁文件（不纳入 Git/快照），其锁定的前端版本须与预置依赖一致。
- 运行数据目录（`--data-dir`）与资产根目录（`--assets-root`）位于源码树之外；源码树保持只读干净。
- 代码场景包默认从源码根 `scene-packages/` 读取（只扫描直接子目录）；`scene-packages/legacy/` 仅保留不被加载的历史 v2 材料。需要其他目录时显式传 `--packages-root`。

## 管理端与前端

从源码目录用项目 Python 运行：

```powershell
& $env:ZANE_PYTHON -B scripts/start.py --backend-v2-preview --with-frontend --host 127.0.0.1 --port 8799
```

也可以用 `--port 0` 让系统分配回环端口；成功输出 `backend-v2-listening` 回执，`frontendReady=true` 表示受控 Bun 前端已就绪。打开回执中的 `http://127.0.0.1:<port>/`。管理端默认只绑定回环；需要非回环绑定必须显式 `--allow-lan-ingress`。公共用户入口通过 `--public-host` / `--public-port` 显式开启，仍复用同一权威服务与数据库，不建立第二份场景库。

生产模式另加 `--production --secure-cookies`；`--release-id` 设置不含秘密的源码版本标识。监听回执只证明监听/静态就绪，不代表数据库握手、业务认证或生成能力已通过验收。

## 停止与边界

Ctrl+C 正常停止；进程监督者可用 `--control-stdin`，写 `stop` 加换行或关闭管道。热更新用 `--hot-update-enabled`、`--update-root` 等参数，候选校验失败时保留最后有效处理器，稳定监听端口、连接池与在途任务不随处理器切换重建，见 [production-updates.md](production-updates.md)。

Bun 前端进程不接收 Cookie、Authorization、`PG*`、`ZANE_*` 后端凭据或代理变量；只响应登记的 HTML 入口、`/frontend/ready`、固定 SVG 与带哈希的 `/assets/*`。生产模式不提供 HMR、source map、磁盘回退或任意源码读取。所有业务状态在 PostgreSQL，浏览器存储只用于白名单防丢恢复入口。

## 有界验证

- 快速验证：`bun run ci:local`（静态门禁 + Bun 单测）与 `bun run test:python`。
- 契约核对：`bun run docs:ai:check`、`bun run ai:doctor`；只读检查 AI 文档、HTTP 路径、MCP 工具与指南资源是否同源。
- 启动烟测：使用临时端口、独立数据目录与测试数据库；不要连接现役数据。真实生成或生产切换需要授权，按 [production-updates.md](production-updates.md) 执行。
