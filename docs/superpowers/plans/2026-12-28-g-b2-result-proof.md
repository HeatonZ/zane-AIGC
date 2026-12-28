# G/B2 结果确认回调外移（PR5）

- 基线：`origin/main` `838c454902e22854ab75123fa155ffc88098a819`（0.15.56）
- 分支/worktree：`feat/g-b2-result-proof` / `.worktrees/g-b2-result-proof`
- 风险等级：**C**。改动跨平台 service 与业务扩展契约，触及结果证明、成功回执与撤权/修订门禁；不做 DB、依赖、受保护模块、外部 manifest 变更。

## 范围

把 `backend/domains/packages/service.py` 中短剧专用的结果证明（`select_take` / `produce_segment` / 合片 `mergedFile`）迁移到 `ExtensionContract` 可选 `confirm_outcome` 回调：

- 平台继续负责：重新授权、权威读取 `episode_fence.shard`、revision 必须推进、失败标 failed、取消/撤权重放路径不变。
- 平台只把可信值（`package_id`、`action`、`package_run_id`、`inputs`、权威 `ledger`）与受限的 `reported_file`（仅结果 `outputs.file` 的非空字符串，其他结果形态归一为 `None`）交给回调。
- 未声明回调 / 默认空策略 / 非短剧 fence：fail-closed，返回 `EPISODE_OUTCOME_UNCONFIRMED`。
- 业务回调只接受明确动作；未知动作、未知结果形态、缺失/非法 ledger 字段均返回未确认。
- 明确不做：不迁移 `EpisodeWriteFence` 的 `series_shard` / `episode_key` / `retake_segment` 投影，不改 scoped-store policy、repo、DB、migration、依赖、受保护模块和外部 manifest。

## 边界矩阵（入口 × 输入态）

入口：E1 管理 HTTP `/api/v1/admin/drama-episodes/actions`；E2 管理 MCP `admin_act_on_owner_episode`（与 E1 同源 service）；E3 `CodePackageService.start_run(episode_fence=EpisodeWriteFence, operator_audit=...)`（含自定义 fake contract / 直接 service 调用）；E4 `CreationFence` 新建路径（本次不动，回归保持）。

| 输入态 | E1/E2 管理 HTTP/MCP | E3 Service / 自定义契约 | E4 CreationFence |
| --- | --- | --- | --- |
| action 缺失/空 | Pydantic `EpisodeInput.action` Literal/validator 拒绝（现有行为） | 新增：空 action 走回调，回调拒绝，无 completed | 不适用（独立 creation 分支） |
| action 未知（含非三动作） | Pydantic Literal 拒绝（现有） | 新增：未知 action fail-closed，不落 completed | 现有 contract gate 拒绝 |
| 已知 action 但 segment/takeId 缺失/空/错类型 | 现有 Pydantic validator/404（`test_denials_happen_before_writes` 等） | 新增：回调对缺失/空/非字符串字段返回 False | 不适用 |
| ledger 缺失/空/旧状态（segments 非字典、takes 空、activeTakeId 不匹配、status 非 completed、packageRunId 不匹配、files 空） | 现有 `test_provider_reply_without_persisted_action_is_not_success`；新增 service 三动作错配用例 | 新增：动作逐一错配但 revision 已推进仍拒绝；权威读取/重新授权由平台负责 | 不适用 |
| `mergedFile` 缺失/不匹配 / 保存冲突仍返回电影 | 新增 service/HTTP 回归：revision 未推进或 `mergedFile` 不等于结果文件均不 completed | 新增：回调之外平台 revision 门禁仍拒绝 | 不适用 |
| revision 未推进 / 外部变更 | 现有 expectedRevision 409；新增计时窗口内外部改写/不推进拒绝 | 新增：自定义回调恒真但未写 ledger 也必须拒绝；fence revision 不匹配 `checked_row` 拒绝 | 现有 creation CAS 不变 |
| assemble 结果形态未知（缺 outputs/非字典/file 缺失/空/非字符串） | 新增 service 形态矩阵拒绝 | 新增：`reported_file` 归一为 None，回调拒绝 | 不适用 |
| 不可信 result 伪造 action/ledger/inputs | 新增：结果额外字段不能覆盖可信 action/ledger/inputs，未知 action 仍拒绝 | 新增：同上，自定义 callback 收到平台证据 | 不适用 |
| 空/缺失 `confirm_outcome` / 非短剧 fence | 新增：即使 ledger/revision 已变、结果返回电影也 fail-closed | 新增：无 contract、contract 无回调均拒绝；第三个自定义可信 contract 可工作 | 现有 creation fence 路径不变 |
| 取消 / 撤权 / 同请求重放 | 现有 `test_revoking...`、`test_revoked...`、`test_pending_duplicate...`、native replay 用例保持通过 | 现有 service 取消/重放路径不变 | 现有 creation 用例保持通过 |

## 改动文件

- `backend/domains/packages/extensions/contract.py`：新增 `OutcomeEvidence` 与 `ExtensionContract.confirm_outcome`。
- `backend/domains/packages/extensions/drama.py`：声明短剧结果确认回调（仅三动作，fail-closed）。
- `backend/domains/packages/service.py`：删除结果证明业务分支，改为平台读权威 ledger / 检查 revision / 调可信回调。
- `scripts/test_backend_package_extensions.py`、`scripts/test_admin_owner_episodes.py`：红测→绿测、结果形态、未知动作、不可信 result、revision、空策略/自定义契约回归。
- 本计划文档。

## 验证

1. 红测：先运行新增定向用例确认失败。
2. 实现后定向绿：`test_backend_package_extensions`、`test_admin_owner_episodes`。
3. 单点变异（≥4，逐点还原并 sha256 校验）：删 `select_take` ledger 检查、删 `produce_segment` ledger 检查、未知 action 放行、result 字段覆盖可信值、删 revision 推进拒绝、删空 policy fail-closed。
4. 最终候选 `bun run ci:local` exit 0，并记录真实 Python/Bun 测试数字。
5. 独立 reviewer 子代理对精确 head 评审，评论标注 reviewed head；BLOCK 修到 reviewed。
