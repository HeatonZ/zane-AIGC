# 平台内核业务包名参数化（第一层）：EpisodeChildAdmission 准入包 id 由调用方声明

## 范围
- 仅消除 `backend/core/` 与 `backend/engine/` 中与分集准入绑定的 `drama_studio` 字面量比较（Python 常量比较）：
  - `backend/core/security.py`：`EpisodeChildAdmission.verify()` 检查归属者 `package_ids`。
  - `backend/engine/queue.py`：`MemoryRunStore.submit_run()` 检查卡密 `active_package_for_code_id`；`PostgresRunStore.submit_run()` 同事务 `FOR SHARE` SQL 中的 `b.package_id` / `package_id` 过滤同步改为参数绑定（避免第二条分支绕过参数判断继续写死）。
- 不在本次范围：`service.py` / `runtime.py` 其余业务分支、MCP 入口解耦（第二层）、动作判定下沉（第三层）。不改 HTTP/MCP 契约与 `docs/ai-*` 生成物。

## 做法
1. 给 `EpisodeChildAdmission` 增加必填无默认值字段 `package_id: str`（docstring 说明为「调用方声明的业务包 id」，缺参直接抛 `TypeError`，不偷偷回退）。当前代码库不存在 `EpisodeScope` 类，实际只有 `EpisodeChildAdmission`。
2. `verify()` 改用 `self.package_id not in subject.package_ids`；`MemoryRunStore` 比较 `!= episode_admission.package_id`；`PostgresRunStore` SQL 改为 `b.package_id = %s` 与 `package_id = %s`，参数传 `episode_admission.package_id`。错误码 `EPISODE_OWNER_AUTH_CHANGED` / `EPISODE_SCOPE_REQUIRED`、文案、触发条件顺序不变。
3. 调用链传参：
   - `EpisodeWriteFence` 增加可选字段 `package_id: str | None = None`（默认 None 不猜业务包）。
   - `operator_episode.py` 构造 `EpisodeWriteFence(..., package_id=PACKAGE)`。
   - `service.py` 构造 `EpisodeChildAdmission` 时要求 `episode_fence.package_id` 非空（缺失则抛 `ApiError(403, "EPISODE_SCOPE_REQUIRED", ...)` 或 ValueError，不默认回退 `drama_studio`），并传入 `package_id=episode_fence.package_id`。
   - 既有测试 `scripts/test_admin_owner_episodes.py` 两处直接构造显式补 `PACKAGE`。
4. `package.json` 版本 `0.15.11` → `0.15.12`（仓库无 package-lock 跟踪文件）。

## 验证方式
- 先写红测：新测试用 `demo_pack` 作为声明包 id——归属者拥有 `demo_pack` 通过、仅有 `drama_studio` 时 403 `EPISODE_OWNER_AUTH_CHANGED`；覆盖 `EpisodeChildAdmission.verify`、`MemoryRunStore.submit_run` 与 `PostgresRunStore.submit_run` SQL 参数化。红测先确认失败，再实现转绿。
- 变异验证：把比较临时改回 `"drama_studio"`，确认新测试变红；恢复后文件哈希字节一致。
- 门禁：定向测试、`ZANE_PYTHON=... bun run test:python`、`bunx tsc -b --force`、`bun run lint`、`bun run ci:local`、`bun run docs:structure:check`。
- grep 实测 `backend/core/` 与 `backend/engine/` 中 `drama_studio` 命中（Python 常量与 SQL 字面量均应为 0）以及 `backend/` 总命中变化。

## 风险
- `PostgresRunStore` 事务内查询顺序和 `fetchone` 次数保持不变（仅把 SQL 字面量改为参数占位），现有 mock cursor 顺序测试不受影响。
- `EpisodeWriteFence` 默认 `package_id=None` 时不会生成 admission；现有唯一构造点在 `operator_episode.py` 显式传 `PACKAGE`。
