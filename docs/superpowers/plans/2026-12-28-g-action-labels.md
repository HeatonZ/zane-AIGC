# G/A2 Action Labels Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 只完成 G/A2：把 service 的短剧/故事动作标签迁到已有 `ExtensionContract.action_labels`，保持所有既有标题输出。

**Architecture:** 短剧与故事扩展各持有原始标签，共享 action 使用相同旧值；registry 仍按贡献顺序全局聚合。`manage_assets` 也只有业务包动作路由，随业务扩展迁移；当前词典没有已证实的独立平台动作，完整迁出 29 项。扩展组合入口提供旧词典兼容聚合，供无 labels helper 和自定义 registry 的旧回退使用；不把已有 `create_story_video` 标签扩展到此前不认识它的无 labels helper。业务模块 import 只留在 extension 组合层，service 不硬编码具体业务模块名。内置贡献重复旧值时只作底值，不覆盖注册表中位于其前的自定义旧键；识别以 package_ids 与默认贡献的完整 action_labels 同时相等为准，不只看包 ID。自定义之间及新标签仍按最后声明覆盖；自定义 registry 使用默认包 ID 也不丢弃显式旧键覆盖。

**Tech Stack:** Python unittest / AST、现有 extension registry、Bun 本地门禁；不新增依赖。

**Spec:** 本任务 G/A2 要求及 PR 描述；参考《架构底座 G：业务 / 平台分离只读盘点》的 A2 与 PR2 验收。

## Global Constraints

- 固定 base：`041478f5eec6ed4194eb8e35fc3e4926081f5624` / `0.15.54`；官方 setup-worktree 脚本已创建 `feat/g-action-labels`。
- 先提交计划并创建以 `main` 为目标的 Draft PR，再红测与实现。
- 只改内部标签归属与兼容解析；不改标题拼接、200 字符上限、显式 title 优先、HTTP/MCP 或 registry 查找优先级。
- 不做 A1/A3/B 系列；不改 runtime、输入校验、创建/写入围栏、前端或场景包。
- 按用户本次限制：不升版本、不合并、不部署；不访问 8799/8800，不使用生产数据。
- 验证用临时数据与进程内 HTTP；临时目录设置在 worktree 内，解释器使用已配置的 Python venv。

## 开工前 3 分钟自检

- **解决 / 不做：** 解决业务标签归属；不改业务算法或准入、安全、计费、导出与标题算法。
- **风险等级：B。** 同一后端包领域内的局部机械重构，有现成标题与 MCP 契约测试；无数据迁移或跨层变更。
- **base / 开工 head：** `041478f5eec6ed4194eb8e35fc3e4926081f5624`；开工时 worktree 干净，主工作树未跟踪的 `tmp/` 不读取、不改动。
- **可能 BLOCK 1：** 只删表，遗漏无 labels helper / 空自定义 registry 的旧标签 → 对全旧词典断言完整标题。
- **可能 BLOCK 2：** 共用动作按新文案覆盖、改为按包查找 → 对两业务包、冲突贡献与第三包断言旧值/最后贡献覆盖。
- **可能 BLOCK 3：** 旧 title 为缺失或 package id，fast path 漏透传 → 对 get/list/admin/cancel 分别断言，并逐入口单点变异。
- **红测：** service AST 无迁移标签及业务 contribution 持有完整旧标签在改前应失败；输出等价用例在改前应通过。
- **环境约束：** 只在官方 worktree 操作；不新建项目外目录，不碰生产端口/数据；不新增 Node 专属依赖。
- **未知 / 验证：** 尚未实跑本候选门禁、变异和独立评审；必须记录实际 exit、测试数字与精确 head，不沿用历史证据。

## 验收契约（输入 → 可观察结果）

1. service AST 与默认业务贡献 → 29 个迁移业务标签不在 service 字面量里，业务贡献旧值完整（含 `manage_assets`）；无标签或协议变化。
2. 默认 / 空 registry / 自定义 labels / 重名 action / 自定义前置内置后置 → 完整旧标签输出等价，自定义覆盖旧标签（前置或后置均保留旧键覆盖），贡献间仍最后声明覆盖；不声明 labels 的包不报错。
3. 旧 snapshot（无 title、title=package id、已保存中文 title）与 helper 未传/传空 labels → 29 个旧标签标题、snapshot 原值与显式 labels 语义保持；无 labels helper 与空 registry 不新增 `create_story_video` 翻译，但 29 个旧标签都从兼容聚合回退。
4. start / get / list / admin / cancel fast path → 原完整标题与关键响应、状态、revision 等价；空白/未知 action、非法 snapshot、199/200/201 字符和超长输入遵循原算法。
5. tools/list 与现有 MCP digest → 未修改 digest 常量，纯函数和进程内 HTTP 基线通过；无外部服务或生产调用。

## 边界矩阵与 Review Focus

本次不改变哪些请求被拦/放；required、alias、可选字段空白与授权守卫探针不适用。下表覆盖标签解析入口及其输入态；现状与目标完全一致。

| 入口 | 输入态 | 现状 → 目标 / 覆盖 |
| --- | --- | --- |
| 无 labels 的三种 helper | 全旧词典、未知/缺省/空白 action、无效 snapshot、显式 title、长度边界 | 旧全局回退与拼接 → 相同；定向用例 |
| 显式 labels helper | 空字典、部分/冲突自定义、未映射 action | 空字典不回退，未映射显示 action → 相同；定向用例 |
| 默认 service / 两业务包 | 全旧词典、已有 story-video 标签、共享 action | 默认全局贡献与中文值 → 相同；定向用例 |
| 自定义 service / 无 labels 包 | 空 registry、空贡献、部分覆盖、贡献冲突 | 旧词典补齐，自定义最后覆盖 → 相同；定向用例 |
| start | 同步完成、异步返回/重复请求、已有 title | 完整响应与持久化标题 → 相同；定向用例 |
| get / list / self get/list | 无 title、title=package id、旧中文 title | 读取投影不改 snapshot → 相同；逐路径用例 |
| admin list/detail/projection | 不支持、抛错、缺少/空/自定义 view | fallback 和自定义 title 优先 → 相同；定向用例 |
| cancel | completed、failed、running 已请求、真实请求/重入 | 原状态与标题 → 相同；逐 fast path 用例 |
| root/package tools/list | 实际目录与合成 fixture，既有 digest | 工具/schema/响应不变 → 相同；现有契约 suite |
| CLI / deny fallback / 创建与写入守卫 | 与本次标签修改无调用接线变化 | 不修改；完整门禁覆盖既有测试，不新增准入断言 |

重点反例：缺 title 与 title=package id；空 labels 不等于缺省 labels；贡献共享键值一致但自定义最后覆盖；自定义 contribution 排在默认内置之前仍保留旧键覆盖而后置新标签仍最后覆盖；custom registry 不能丢失旧回退；无 labels helper 不新增 `create_story_video` 翻译，未知 action 仍显示原值。每项落实到下列定向测试。

## Task 1: 计划与 Draft PR

**Files:** Create 本计划；Modify `docs/README.md` 增加入口。

- [x] 运行 `bun run docs:structure:check`，exit 0 后仅提交计划与入口。
- [ ] push `feat/g-action-labels`，创建 Draft PR（base `main`）；描述写风险、自检、验收、反例、当前未验证项与 tested SHA。

## Task 2: 红测、机械迁移与等价回归

**Files:** Modify `backend/domains/packages/service.py`、`extensions/drama.py`、`extensions/story_video.py`、`extensions/__init__.py`；Test `scripts/test_backend_platform_business_names.py`。

**Interfaces:** `ExtensionContract.action_labels: Mapping[str, str]` / `ExtensionRegistry.action_labels() -> dict[str, str]` 不变；扩展组合入口新增旧标签兼容聚合。`_derive_package_run_title`、`_to_run_response`、`_default_admin_run_view` 的签名、显式 labels 语义与拼接算法不变。

- [ ] 先运行现有标题/扩展/MCP suite，记录基线 exit 与数量。
- [ ] 增加 AST/贡献归属红测，以及完整旧表、两包/第三包、空/冲突 labels、旧记录、各 fast path 与标题边界的行为测试。
- [ ] 运行定向 unittest：归属/AST 用例因旧实现失败，其他等价断言通过；记录真实失败断言。
- [ ] 把原 29 个业务标签原样声明在 drama / story_video 贡献；共享键复制原中文值，不采用 JS 管理视图的不同文案。
- [ ] 通过扩展组合入口合并旧业务映射，保留 helper/custom registry 旧回退；平台资产管理标签不变。
- [ ] 重跑 `scripts.test_backend_platform_business_names`、`scripts.test_backend_package_extensions`、`scripts.test_backend_package_mcp_contract_surface` 与定向 scene-packages helper 测试，exit 0；运行 lint / docs 检查。
- [ ] 提交实现与测试并 push Draft PR，固定候选 head。

## Task 3: 精确 head 门禁、变异与交付

**Files:** 不新增生产文件；验证与评审结果写 PR 描述和 Conversation。

- [ ] 精确 head 上运行 `bun run ci:local`，保存实际 exit、Python 与 Bun 测试数字；不因日志截断猜数量。
- [ ] 每次只变异一处：业务标签改错、custom overlay 断开、无 labels helper 回退断开，以及 get/list/admin/cancel 单入口 labels 透传断开（其他入口保留）。每组指定业务断言失败，至少 4 组 KILLED；语法/导入/digest-only 失败不计。
- [ ] 每组用内存保存原始 bytes，finally 逐字节还原并核对 SHA-256；还原后绿测。候选 head 推进必须重跑证据。
- [ ] 在 Draft PR 精确 head 上独立评审本范围、实际 diff 与验证证据；不修改全局超时，不轮询 reviewer。当前 harness 若无 ACP wait 工具，使用后台完成通知并如实注明。
- [ ] 更新 PR 描述/Conversation：命令、exit、数字、红测、逐点变异、还原、独立评审、tested SHA 与未验证项；保留 Draft、不合并。
- [ ] 核对远端 PR head/base、工作树无变异残留，交付 PR 号、完整 SHA、文件和实际结果；版本保持 `0.15.54`。
