# 隔离 Tela serve 单测进程租约，避免与本机运行中的生产实例冲突

## 范围
- `backend/engine/tela_serve.py`：将 `_TelaProcessLease` 默认命名互斥锁名称提取为模块常量 `DEFAULT_LEASE_NAME = "Local\\ZaneAIGC-TelaServe-Singleton"`，生产默认行为不变。
- `scripts/test_backend_tela_serve.py`：在 `TelaServeManagerTests.setUp` 与 `TelaProviderServeTests.setUp` 中为每个测试用例隔离独立的 `DEFAULT_LEASE_NAME`，并补充租约隔离单测。
- `package.json`：按合入前升版约定升至 `0.3.11`。

## 做法
1. 保持生产环境的单例互斥锁名称不变，仅支持在运行时通过 `DEFAULT_LEASE_NAME` 覆盖默认租约名。
2. 每个测试用例共享同一测试专属互斥锁名，从而既保留用例内多 `TelaServeManager` 争用真实 OS 租约的验证，又不会与宿主机上正在运行的生产 Tela 服务发生 `TELA_SERVE_BUSY` 冲突。

## 验证方式
- 在本机存在生产服务的情况下运行 `bun run ci:local`（`typecheck | lint | worktree:check | docs:ai:check | docs:structure:check | test:python` + Bun 单测），确认全部 471 项 Python 单测与 146 项 Bun 单测全绿。

## 风险
- 极低：未改变生产环境互斥锁名、获取/释放逻辑或进程隔离策略。
