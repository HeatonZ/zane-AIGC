# 商业化上线检查清单

生产更新是单向、影响全部用户的操作，必须逐条确认并完成只读核验后才执行。正式数据、账号和模型调用都需要授权；本地验证只能用临时端口、独立数据目录与测试数据库。

## 部署前

- [ ] 目标提交已由 PR 合入 `main`；当前分支为 `main`，工作树干净，`HEAD` 与目标提交一致。
- [ ] PostgreSQL 数据库、受限账号、必要迁移与备份由宿主准备；连接串只通过 `ZANE_DATABASE_DSN` 或 `--database-dsn` 交给 Python。
- [ ] Bun 1.3.14 与宿主本地 `package-lock.json`（不纳入 Git/快照）锁定的前端依赖已预置；源码树保持干净。
- [ ] 数据目录与资产根目录位于源码树之外，且已有可恢复备份。
- [ ] 管理监听默认回环；非回环绑定显式 `--allow-lan-ingress`，公网入口显式 `--public-host` / `--public-port`，并由防火墙限制来源。
- [ ] 生产模式加 `--production --secure-cookies`，发布标识使用不含秘密的 `--release-id`。

## 本地验收（必须记录提交 SHA）

```powershell
bun run ci:local
bun run test:python
bun run docs:ai:check
bun run ai:doctor
bun run docs:structure:check
```

`bun run ci:local` 包含静态门禁与 Bun 单测；`bun run docs:ai:check` 与 `bun run ai:doctor` 检查 5 个 AI 生成物、HTTP 路径、MCP 工具与指南资源同源。任何结果必须标注实际验证的提交 SHA，不用历史结果代替。

## 切换前只读核验

- 用 `ZANE_ADMIN_TOKEN` 或 MCP 读取 `/api/health`、`/api/ready`、`get_workbench`、`get_current_user`，核对发布标识、worker 就绪、项目和身份。
- 核验当前进程身份、实际监听端口、待审核/在途/准备中的任务；非空时不得升级。
- 核对 RuntimeHost `/status` 的 current generation、来源提交、最近一次校验结果与快照引用。
- 确认快照备份可读；不要直接改生产库或源码目录。

## 切换与回退

按 [production-updates.md](production-updates.md) 用 `scripts/hot_update.py prepare / validate / apply / status` 执行；端口不变，连接池、队列、调度器和 worker loop 不重建。只有 status 的 current `sourceSha` 与候选 manifest 一致且校验通过才算成功。

失败或回执未知时保持当前 generation，不自动恢复数据库、不重复启动；用 `status` 返回的 generation id 执行 `rollback`。`needs_attention` 状态必须人工处理并记录原因。

## 切换后

- 再次只读核验 `/api/health`、`get_workbench`、`get_current_user` 与 MCP 工具目录。
- 检查日志中的错误类别与 `requestId`，不要输出凭据、用户数据或敏感日志。
- 记录部署提交 SHA、操作标识、验证结果与未验证项；在一个工作日后复核备份保留和快照 `gc` 状态。
