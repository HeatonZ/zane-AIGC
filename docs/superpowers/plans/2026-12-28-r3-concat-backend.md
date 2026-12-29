# R3 Concat 导出收口 Implementation Plan

> 2026-12-29 后继变更：默认 `export_backend` 改为 `concat`，默认 `auto_j_cut_sec` 改为 `0`；本文保留 2026-12-28 的设计与历史验收基线，当前契约见 `2026-12-29-r3-concat-defaults.md`。

> **For agentic workers:** Use `executing-plans` inline with red/green gates, then one independent whole-branch/delta review. Continue the existing R3 branch; do not open a separate feature.

**Goal:** 保持默认 J-cut=0.2 与 FFmpeg 不变，完成宿主 Concat 原生裁剪、可发现输入、有效音频参数、R3 文档与 Draft PR。

**Architecture:** Concat 继续只在宿主 PackageRuntime 启动。对完整 media sequence 按真实 clipId 原生尾剪再头剪，校验 timeline；J/L cut、limiter 等 v1 未表达特性显式回退。所有媒体/进程仍受独立 job、专用锁、截止时间和单向提交边界管理。

**Tech Stack:** Python/asyncio、Bun ESM、stdio MCP 2025-06-18、ffprobe、GitHub CLI；不新增 Node 专属依赖。

**Spec:** [R3 宿主 Concat 规格](../specs/2026-12-28-r3-concat-backend.md)。

## 开工前 3 分钟自检

- 风险 **C**：跨 JS/MCP/宿主进程、时间线、发布回执和取消/回滚路径。
- 当前 main：`9fd29f9cb845baa91417cc16272c84cf59760fd9`，产品 0.15.59；本 PR 下一 patch 为 0.15.60。
- 本轮 rebase 后 R3 起始 head：`3aa368a`；旧候选 `ef817c9`、`29a67a7` 的 CI/评审/smoke/变异不代替本轮 Tested SHA。
- 明确不做：改 J-cut 默认、改 FFmpeg 编码/filtergraph、真实业务生成、合并、部署、升级别的产品/场景包版本。
- 最可能 BLOCK：裁剪 delta/ripple 方向错；历史默认 J-cut 被 concat 偷偷消掉；结果回执只反映请求值而非实际音频时间线。分别用原生 MCP smoke、默认/0/显式覆盖 JS 测试、FFmpeg 边界有效秒数测试抓错。
- 环境：独立 linked worktree，测试用临时 run/端口和合成音视频，Python 由 `ZANE_PYTHON` 显式指定。
- 开工未知已验证：隔离 0.2.14 tools/list + 两素材尾/头裁剪 timeline 实测确认 delta/ripple；中间 clip 实测也确认前片不移动、后片闭合跟随。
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
- 历史验收基线：auto_j absent/null 当时默认 0.2；number 0 关闭，0.2 保持，>2 按旧 action 夹取，显式 clips J/L 规则不变；2026-12-29 起默认值改为 0，见新计划。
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
- [x] 提交计划/规格，push同一分支并创建 Draft PR #363；最终 Tested SHA 留给精确候选检查，不冒用旧证据。

## Task 2：可发现输入、有效音频回执与原生裁剪

**Files:** `scene-packages/drama_studio/{package.json,lib/actions/assemble.mjs,test/export-backend.test.mjs}`、`backend/domains/packages/{concat_backend.py,runtime.py,episode_compose.py}`、`scripts/{fixtures/fake_concat_mcp.py,test_backend_concat_backend.py,test_episode_compose.py,test_backend_package_mcp_contract_surface.py}`。

**Interfaces:** 输入为既有 compose plan 与已解析 clips；输出添加有效 J/L 秒数数组及实际 audioLimiter；MCP `clip_trim {path,clipId,edge,delta,ripple}`。

- [x] 真实 tools/list/原生尾剪再头剪实测；未验证前不实现 guessed delta。
- [x] JS 红测：auto_j manifest/stage/MCP，默认0.2首段/后段/subclips与0关闭，有效数组/limiter透传。
- [x] Python 红测：合法trim native顺序/ripple/IDs/timeline、原生失败回退、持久计划trim、有效音频秒数与limiter。
- [x] 最小实现：保持FFmpeg指令；原生trim并校验timeline，effective回执与owner同源下载。
- [x] 早期 head 定向测试全绿：148 Python / 60 JS；19 既有 + 12 原生/effective Python + 7 JS 单站点变异均 KILLED，源码恢复不变（历史证据，须在本轮 rebase head 重跑）。

## Task 3：文档、版本与最终验收

**Files:** `docs/guides/drama-concat-export.md`、`docs/README.md`、root `package.json`；AI生成物只由 `bun run docs:ai` 更新。

- [x] 文档写明默认J-cut=0.2、第二段起、0关闭、v1不表达J/L/limiter、明确回退和native trim步骤；无固定+0.2补偿。
- [x] 按当前main升下一patch 0.15.60（base `9fd29f9c`，产品 0.15.59），不升场景包或无关版本；无 tracked lock 文件需同步。
- [x] 真实隔离trim smoke：两段 3s 合成音视频，尾剪 -0.75 / 头剪 +0.5、ripple=true，输出 4.75s（视频+音轨）、原生 text caption、匹配 SHA、无 job/backup 残留、无 FFmpeg 合成。
- 最终候选门禁（提交后执行，结果记录在 PR #363 的 Tested SHA / Conversation，避免计划提交自引用）：独立精确head整体/delta评审；`ZANE_PYTHON=... bun run ci:local`；push精确候选并核验Draft/remote head/干净worktree。不合并、不部署。

## 记录

- 本轮更改验收：上一候选trim明确回退，本次需求要求在经真实协议实测的前提下支持原生trim；默认J-cut与其他非表达特性不因此放宽。
- 结果、测试数、真实smoke、变异、评审与精确head记录在PR描述/Conversation；此计划不使用历史结果冒充最终验收。
- 裁决：真实 captions_add 会在同一 timeline 中产生 text clips；完整快照保留它们，视频顺序单独验证，字幕按计划内容/时长校验。不能把 caption 当多余视频拒绝，也不能忽略未知 clip。
- 早期 head 静态检查通过，lint 有两条既有 no-useless-fallback-in-spread 警告；144 组 FFmpeg 完整指令/filtergraph/估计片长与当时 origin/main 精确一致（历史证据，本轮 rebase 后重核）。

## 855d708 独立评审 BLOCK 二阶回归

- 原失败：新 number/select 声明在用户/管理 HTTP、MCP admission 拒绝历史 auto_j 字符串/null/空串及 backend null/空串；补真实三入口红测，不以 JS 单测代替入口证据。
- 条件修复：仅可选顶层 drama_studio 字段使用兼容白名单；保留原 payload 给 JS 的旧转换规则，其他包/嵌套/required/输出不放宽。原 optional null/空白拒绝测试保持不变。
- 合法邻域/新增风险：数字 0/0.2/1/2，旧数字/空白/非法数字字符串的默认语义，backend 精确 null/空串默认 vs 仅空白/大小写错拒绝；逐入口验证 worker payload 或拒绝无新 run/worker。
- 原 CI 失败：855d708 全量 Python 1230 项，1 error/1 skipped；cleanup 专项 0.8s deadline 覆盖准备/启动阶段，负载下未到待验证阶段就超时。改为阶段门控后的真实 asyncio.wait deadline，仍使用传入 0.8s，并以大于它的导出延时证明测试不依赖快启动；旧 post-publication/回滚/进程树断言全部保留，不改生产 timeout。
- 本次 delta 后重新提交并跑新精确 head 的 ci:local；855d708 失败不作为完成证据。最终 SHA/评审/检查结果仍记录在 PR #363。
- 历史 delta 定向验证（`855d708` 系）：181 Python / 60 JS 通过；7 个 admission/scope 单点变异 KILLED，包括用户 HTTP、管理 HTTP、包 MCP、根 MCP 各自断兼容接线；docs:ai:check/docs:structure:check 通过。不用于本轮 Tested SHA。

## 2026-12-28 二轮 rebase（`9fd29f9c` / 0.15.60）

- PR #363 在 `9fd29f9c`（产品 0.15.59，含 G/B1/B2/A2/tela 修复）上 rebase；冲突逐文件解决并保留上游 `execution_cancel`、audio.cpp 票据/audioReceipt、dub coverage、cancel_event 与 tela none-receipt 修复，同时保留 R3 的 auto_j_cut_sec 可发现性、原生 trim、effective J/L/limiter 回执与 host job 隔离。
- Concat 分支使用独立取消事件与 `with_deadline(..., commit=...)`：提交后的上游取消回调不能把已一致成片改成 `RUN_CANCELLED`；FFmpeg 分支继续使用上游 `execution_cancel`，filtergraph/编码不变。
- 产品版本只升到 0.15.60（`9fd29f9c` 的下一 patch），drama_studio 场景包版本不变。
- 旧 `ef817c9`/`29a67a7` 的 ci:local、真实 smoke、变异与评审证据不沿用；本轮精确 head 的定向测试、变异、真实 Concat trim smoke、ci:local 与 PR Tested SHA 随后记录在 PR #363。
- 本轮真实隔离 native trim smoke（与提交源码一致，仅测试文件差异不参与运行时）：两段 3s 合成 320x180/24fps H.264+AAC，尾剪 -0.75 / 头剪 +0.5、ripple=true，输出 4.75s（视频+音轨）、原生 text caption（0.2s 起 1.8s）、receipt SHA `7216d4f7…` 与成片一致、Concat 0.2.14（build `ef21b1520bb7` 文档来源）、无 FFmpeg 合成调用（仅 ffprobe 探测）、无 job/backup/临时残留。
- 提交后取消/截止回归不再假设 fake 导出快于固定 0.8s：改为按实测 compose 起点推导阻塞时长（3s deadline），同一断言保留。

## `3ed7d64` 独立评审 BLOCK 修复

- 保存重开：`project_save` 后 `project_close(save:false)` + `project_open` 从磁盘重开，再 `timeline_read` 校验并由重开项目 `export_start`；fake peer 维护 opened/needs_reopen 与持久 document，保存后未重开的读取按 `not_reopened` 拒绝。先红后绿：去掉 close 或 open 各自让宿主流回归失败。
- effective per-clip：`effective_episode_audio_cuts` 改用与渲染相同的 `has_audio and (keep_audio ?? global)` 谓词；verified mixed clip 在全局 `keepOriginalAudio=false` 时仍报告实际 J/L。单元测试同时断言渲染 filtergraph 的 atrim/adelay，runtime 混合场景回归断言输出数组。
- 回退取消：Concat 回退 FFmpeg 时重新进入 `execution_cancel`，不再使用无人驱动的空事件；callback-only 取消返回 409、及时中止且无成片/回执/临时残留。红测先超时，接线后通过。
- 非阻塞 residual 明确保留：默认 FFmpeg 路径仍在成片 `os.replace` 后写 `edit_result.json`，不宣称两文件崩溃原子配对；本轮不改。
- 旧 `3ed7d64` 的 CI/评审证据不用于本轮；新 head 重跑定向、变异、真实 smoke 与 ci:local 后更新 PR。
