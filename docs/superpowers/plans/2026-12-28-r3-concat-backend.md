# R3 Concat 导出收口 Implementation Plan

> **For agentic workers:** Use `executing-plans` inline with red/green gates, then one independent whole-branch/delta review. Continue the existing R3 branch; do not open a separate feature.

**Goal:** 保持默认 J-cut=0.2 与 FFmpeg 不变，完成宿主 Concat 原生裁剪、可发现输入、有效音频参数、R3 文档与 Draft PR。

**Architecture:** Concat 继续只在宿主 PackageRuntime 启动。对完整 media sequence 按真实 clipId 原生尾剪再头剪，校验 timeline；J/L cut、limiter 等 v1 未表达特性显式回退。所有媒体/进程仍受独立 job、专用锁、截止时间和单向提交边界管理。

**Tech Stack:** Python/asyncio、Bun ESM、stdio MCP 2025-06-18、ffprobe、GitHub CLI；不新增 Node 专属依赖。

**Spec:** [R3 宿主 Concat 规格](../specs/2026-12-28-r3-concat-backend.md)。

## 开工前 3 分钟自检

- 风险 **C**：跨 JS/MCP/宿主进程、时间线、发布回执和取消/回滚路径。
- 当前 main：`041478f5eec6ed4194eb8e35fc3e4926081f5624`，产品 0.15.54；本 PR 下一 patch 为 0.15.55。
- 已 rebase 的 R3 起始 head：`fa354e3`；原候选 `ef817c9` 的 CI/评审不代替本轮 Tested SHA。
- 明确不做：改 J-cut 默认、改 FFmpeg 编码/filtergraph、真实业务生成、合并、部署、升级别的产品/场景包版本。
- 最可能 BLOCK：裁剪 delta/ripple 方向错；默认 0.2 被 concat 偷偷消掉；结果回执只反映请求值而非实际音频时间线。分别用原生 MCP smoke、默认/0/显式覆盖 JS 测试、FFmpeg 边界有效秒数测试抓错。
- 环境：独立 linked worktree，测试用临时 run/端口和合成音视频，Python 由 `ZANE_PYTHON` 显式指定。
- 未知：真实 `clip_trim` 语义；最便宜验证为隔离 0.2.14 tools/list + 两素材尾/头裁剪 timeline 实测。
- 原失败/合法邻域/新增风险：保留旧 unsupported/fallback/cleanup 用例；裁剪由旧不支持改为经实测的支持，必须更新契约而非仅放宽断言；新增多 clip/ripple/持久 plan/原生工具失败测试。

## 边界矩阵（现在 → 应该）

所有格均为本次覆盖，生产调用和 CLI 业务入口明确不新增。

| 入口 | 缺省/空/合法值 | 非法/上限/非表达值 | 并发/取消/错误 |
| --- | --- | --- | --- |
| stage/UI 组装 action | auto_j 未声明 → 声明 default 0.2，0 可关闭 | 原 action 校验 → 不改变；backend 非法拒绝 | 委托宿主 → 不新增浏览器状态/进程 |
| 用户 HTTP 包运行 | global/MCP 投影缺 auto_j → 同源 inputs 可发现 | backend 原 gate → 同源 gate；非零 J/L 明确回退 | 共享 runtime → 专用锁/job/清理不变 |
| 管理 HTTP 包运行 | 与用户同源 → 相同输入/输出契约 | 与用户同源 → 相同错误/回退 | 与用户共享 runtime → 同样隔离 |
| 包 MCP / root dispatch | auto_j 缺 schema → number/default 0.2 | 非法 backend 拒绝；原生 trim 曾回退 → 支持 | 调用相同服务 → 不接 worker subprocess |
| JS canonical/legacy action | FFmpeg plan不加新键 → 保持；有效回执透传 | trim/J/L 使用旧解析 → 不重写默认与显式覆盖 | store revision 现有检查 → 不变 |
| 宿主 write_export | 完整 clips → 不裁；trim → 原生尾剪再头剪 | 未知 ID/错 timeline → bounded failure/fallback | 每 run job + lock；取消/超时树清理 |
| CLI / deny fallback | 无此业务入口 → 不新增 | 无此业务入口 → 不新增 | 真实工具 smoke仅在隔离目录，不部署 |

### 输入态补充

- backend absent/null/empty/ffmpeg 保持旧 plan，concat 只添加两键；非法 object/array/空白/大小写错拒绝。
- auto_j absent/null 默认 0.2；number 0 关闭，0.2 保持，>2 按旧 action 夹取，显式 clips J/L 规则不变；不改变旧字符串转换行为。
- trim absent/0/full duration 不调用 clip_trim；head-only/tail-only/both/repeated media/native error/near limit 分别测试；非法 plan走已有校验。
- limiter absent/true/false 与 J/L=0/>0 各覆盖；多个不表达特性按稳定优先级给一个 fallbackReason，不静默清空请求。
- effective 秒数覆盖首段、末段、源头/源尾不足、音轨缺省/静音和 concat 成功；limiter为实际编码分支值。

## Review Focus

- 原生 head ripple 是否消除 leading gap、后续 clip 是否跟随正确；用真实 timeline 与两 clip测试确认。
- trim 后持久计划若再次裁剪 frozen media，会不会重复裁或错误的 sourceIn/sourceOut；验证 plan 与最终 timeline同一剪辑。
- 默认自动 J-cut 从第二业务分段起，只加其首 subclip，不影响首段/分段内部。
- 宿主 callback/取消在提交后不覆盖一致成片；保留本 R3 已有全套回滚/GC变异。
- 任何原生工具错误必须按 fallback开关分流，且不能把 plan构建错误升级成未分类500。

## Task 1：契约与 Draft PR

**Files:** 此计划、规格、`docs/README.md`。

- [x] 检查分支/清洁工作树，fetch 并 rebase 当前 origin/main。
- [x] 写验收、边界矩阵和范围；用户最新要求覆盖此前“不push/不PR/不升版”。
- [ ] 提交计划/规格，push同一分支并创建 Draft PR；描述标明当前尚未重跑的 Tested SHA。

## Task 2：可发现输入、有效音频回执与原生裁剪

**Files:** `scene-packages/drama_studio/{package.json,lib/actions/assemble.mjs,test/export-backend.test.mjs}`、`backend/domains/packages/{concat_backend.py,runtime.py,episode_compose.py}`、`scripts/{fixtures/fake_concat_mcp.py,test_backend_concat_backend.py,test_episode_compose.py,test_backend_package_mcp_contract_surface.py}`。

**Interfaces:** 输入为既有 compose plan 与已解析 clips；输出添加有效 J/L 秒数数组及实际 audioLimiter；MCP `clip_trim {path,clipId,edge,delta,ripple}`。

- [ ] 真实 tools/list/原生尾剪再头剪实测；未验证前不实现 guessed delta。
- [ ] JS 红测：auto_j manifest/stage/MCP，默认0.2首段/后段/subclips与0关闭，有效数组/limiter透传。
- [ ] Python 红测：合法trim native顺序/ripple/IDs/timeline、原生失败回退、持久计划trim、有效音频秒数与limiter。
- [ ] 最小实现：保持FFmpeg指令；原生trim并校验timeline，effective回执与owner同源下载。
- [ ] 定向测试全绿，单站点变异分别删除尾剪、头剪、ripple、ID顺序、effective透传和默认J-cut输入接线。

## Task 3：文档、版本与最终验收

**Files:** `docs/guides/drama-concat-export.md`、`docs/README.md`、root `package.json`；AI生成物只由 `bun run docs:ai` 更新。

- [ ] 文档写明默认J-cut=0.2、第二段起、0关闭、v1不表达J/L/limiter、明确回退和native trim步骤；无固定+0.2补偿。
- [ ] 按当前main升下一patch 0.15.55，不升场景包或无关版本；按仓库锁文件政策处理。
- [ ] 真实隔离trim smoke，视频/音轨/时长/原生MCP请求/timeline/SHA/无job残留证据。
- [ ] 提交最终候选，独立精确head评审与delta复审；运行 `ZANE_PYTHON=... bun run ci:local`。
- [ ] push精确候选，更新Draft PR模板Risk/Acceptance/Boundary/Unverified/Tested SHA与Conversation证据；核验isDraft=true、remote head一致、worktree干净；不合并/不部署。

## 记录

- 本轮更改验收：上一候选trim明确回退，本次需求要求在经真实协议实测的前提下支持原生trim；默认J-cut与其他非表达特性不因此放宽。
- 结果、测试数、真实smoke、变异、评审与精确head记录在PR描述/Conversation；此计划不使用历史结果冒充最终验收。
