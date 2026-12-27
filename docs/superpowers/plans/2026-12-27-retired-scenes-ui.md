# 场景选择器隐藏退役能力场景

风险等级：B。仅 UI 候选列表，不改后端/存储/生产。

## 验收
- 读取当前能力目录，以工作流步骤的 capabilityId（兼容 capabilitySystem）判断，不硬编码场景名。任一能力缺失，或嵌套依赖不可执行，就不进入新建/运行的选择器。
- flows、嵌套子场景、场景包执行绑定复用同一候选集合；可用场景保留，空列表/现有退役选择显示可读禁用提示。
- 完整 workspace、历史运行/草稿列表、直接详情读取不变；无 API 写入/删除。

## 实施/验证
1. 红测：缺失能力、混合步骤、空目录、嵌套依赖、非能力步骤与合法场景；SSR 选项数量和空态；AST 绑定真实调用，保留历史列表。
2. 最小过滤 helper 与展示组件，仅在运行/新建选择器入口使用。
3. 定向测试 → lint/typecheck → Bun 测试；针对过滤与 UI 绑定做定向变异。
4. Draft PR 交 lead 独立评审，不合并、不部署。版本仅在合并前升至最新 origin/main 之上。

## 接手自检与验收细化（2026-12-27）
- 范围：保留当前 worktree / Draft PR #355，仅收尾 UI 投影与测试；不改 speed、后端 API、历史数据或生产，不升版、不合并、不部署、不写 PR 评论；独立评审由 lead 安排。
- 正常输入：目录完整且含 core.audiocpp_tts / 普通能力 → flows、嵌套、包新绑定真实 option 保留可用项，退役 voice_qwen3_tts 为 0；同名场景改用合法能力仍保留，不硬编码名称。
- 发布/草稿邻域：flows 按当前草稿，嵌套/包按最新发布工作流；父场景嵌套依赖按子场景发布工作流判断，不因子场景未发布的草稿变化误隐藏。
- 最坏输入（最终修正）：目录加载中、失败、分页未完成 → 三类选择器保留原 scenes，包括原 Qwen 与正常场景，并明确提示“尚未过滤”，不得以清空候选声称退役；完整目录确认后才过滤，Qwen option 0、audio.cpp option 1。空目录已确认、缺失工作流、混合缺失能力、缺失/循环嵌套 → 无非法候选；manual/control/空步骤保留。
- 保持不变：历史列表仍收到原 scenes，原 workspace 未被过滤；历史 run / scene detail GET 可读取退役场景；选择器不自动写回或删除旧选择。
- 最可能 BLOCK：漏传过滤列表（AST 执行真实 JSX 并 SSR）；draft/publication 混用（相反发布/草稿夹具）；场景 API 第一页误当完整候选（嵌套候选直接使用完整 UI 投影，不另读分页列表）。
- 红测证据：交接报告初始 0 pass / 9 fail；本次接手初版已实际 9 pass / 0 fail，新增缺口用例先红再修。
- 变异：临时去掉 helper 过滤 / 断掉 App 过滤透传 → 承重 SSR option 断言必须红；try/finally 原字节恢复并核对 SHA256，不用 git checkout，不动共享 node_modules/junction。
- 基线：计划提交 a8a0968；精确交付 HEAD、命令结果与未验证项在最终报告交给 lead。

## 接手执行记录
- 本次新增红测：14 项中 11 pass / 3 fail；失败分别为子场景第一页面遗漏 audiocpp、父 draft 错用子 draft 判退役、capability kind 的 core.scene 未递归检查缺失/循环引用。
- 修复后定向测试（helper、option SSR、AST/真实 JSX 集成、历史/API）：38 pass / 0 fail；typecheck 通过。lint 通过且仅有未改文件 McpToolStepConfig.tsx / UserPortal.tsx 的既有 no-useless-fallback-in-spread 警告。
- Ruling：嵌套选择器复用 App 的完整发布投影，不再单独读场景列表第一页；详情与历史版本仍走现有 GET，失败保留已读取详情并提示错误。若工作区遗漏了合法场景，此投影也无法展示，需由 lead 在真实工作区检查。
- Ruling：草稿父场景按已发布子工作流检查依赖；没有发布记录时保留既有 draft fallback，不增加“必须已发布”的新门禁。固定历史版本的能力兼容性不在本次版本校验范围内。
- docs:structure:check 通过；docs:ai:check 首次因 PATH 无 Python 失败，ci:local 使用交接指定 ZANE_PYTHON 解释器重新验证并通过（Bun 389 pass / 0 fail；Python 与静态门禁全部通过）。
- 变异 remove-retired-filter：helper 直接返回原 scenes，真实 flows / 嵌套 / 包 option 断言红，3 pass / 3 fail，退出 1。try/finally 恢复前后 SHA256 均为 `9f42b6f6567ccc5d7c5483ed943ece2d7f2cbdc7664b1a2d83d6ccf248b7193d`。
- 变异 disconnect-flow-projection：App 给 flows 透传原 scenes，真实 flows option 与加载状态断言红，4 pass / 2 fail，退出 1。try/finally 恢复前后 SHA256 均为 `bd741014bc3d6517a01c40b753e80d1079574876d3b8234cf375ded928eff42b`。
- 未验证：未启动浏览器/真实工作区链路，GET 证据为真实客户端加受控 HTTP 回执；独立评审由 lead 另派。当前不升版/merge/deploy，PR 保持 Draft 且不写评论。

## 反例/风险
- 缺失工作流不能当作可执行；空步骤合法（可编辑新场景）。嵌套引用缺失/循环 fail closed。
- 能力目录读取失败不以旧 builtin 目录冒充已确认目录；保留原始场景候选并显示“尚未过滤”，不得把未知状态假装成退役。

## 最终硬验收修正（2026-12-27）
- 根因：App 两处未知状态 fallback 为 []，导致加载中/失败/分页不全时清空所有下拉；旧集成断言把清空候选当作预期，与用户最终硬验收冲突，按新验收显式更新。
- 仅改两处 fallback 与目录 notice；SceneSelectionOptions 已优先展示 notice（非退役提示），其余过滤/发布/历史逻辑保持不变。
- 验收：三类真实 JSX 在未知/失败/分页不全时保留 Qwen、audio.cpp 和普通 scene option，并展示“尚未过滤”；完整目录后仍为 Qwen 0、audio.cpp 1。
- 用户提供的只读生产验收（非本 agent 本次执行）：17 个源场景 → 16 个过滤场景，Qwen 源 1 / option 0，audio.cpp option 1，历史未删。
- 本次按用户明确要求仅跑定向测试、lint/typecheck（文档改动另跑结构检查），不重跑 ci:local、不升版、不合并、不部署，不写 PR 评论。
- 红测：集成测试 4 pass / 2 fail（原 fallback 清空候选；第二页未完成时真实 Qwen option 0 而期望 1）。修复后四文件定向测试 38 pass / 0 fail，覆盖三类真实 JSX 的未知/失败保留与完整目录过滤；lint/typecheck/docs:structure:check 通过，lint 仅原有两条未改文件警告。
- 不能过滤原始 workspace 后保存，否则相当于删除历史数据。
- 目录存在但未配置的能力不算退役；不在本次范围内检查配置/版本。

## 独立评审 BLOCK 修复契约（2026-12-27）
- 基线：被评审 HEAD `9c65a5bc51ea9d52b3fcba3e8d9ab855cdbac338`，分支 base `753e47f94f76baa6c595b6a9f1a829dd94db1409`，版本 0.15.47，开工工作树干净。
- 根因 1：客户端 `!page.hasMore` 把缺失/非 boolean 值视为完整终页，且 false + 非空 nextCursor 的矛盾回执也被提交；其后 hook loaded=true，错误过滤正常候选。
- 契约：只有 hasMore === false 且无剩余 cursor 才提交完整目录；缺失/非 boolean/矛盾终页、分页未完成、首/次页失败 → 不 ready，三类真实选择器 Qwen/audio/ordinary 均为 1 并提示“尚未过滤”；完整目录 → Qwen 0、audio/ordinary 各 1。
- 根因 2：重复 ID 防线已有但测试未能抓住删除。补同页/跨页精确重复 200 回执 → ApiError INVALID_CAPABILITY_PAGE，hook 不 ready、原候选保留；core.llm 与 CORE.LLM 不是重复，目录和过滤均保持大小写精确匹配。
- 修 bug 三类邻域：保留原失败用例；合法完整单/多页与大小写不同 ID 可读；新增非 boolean/矛盾终页、第二页失败与重复回执作为新增风险用例，不修改历史/API/DB 数据。
- 三组变异：删退役过滤；回退 falsy 完成并删不完整拒绝；删重复拒绝。各组必须被业务断言 KILLED，try/finally 恢复原字节并记录 SHA256，不用 git checkout。
- 仅客户端最小修复与相关测试/记录；跑定向五文件 + lint/typecheck/docs/diff，不跑 ci:local、不扩 UI、不升版、不合并、不部署、不生产写、不写 PR 评论。
- 红测：api / 真实 hook SSR / helper 三文件 44 pass / 6 fail，缺失 hasMore、null/0/空串、false+cursor 均未拒绝，真实 hook loaded=true；同页/跨页重复 ID 用例在防线存在时通过。
- 修复：仅 api.ts 增加 boolean/终页 cursor 一致性检查、显式 false 完成与后续 cursor 字符串校验，保留已有精确重复 ID 拒绝。最终五文件定向测试 63 pass / 0 fail；lint/typecheck/docs:structure:check/docs:ai:check 通过，lint 仅两条未改文件既有警告。
- 变异 remove-retired-filter：KILLED，50 pass / 13 fail，退役 Qwen 被重新输出，三类真实 option 与 helper 断言红；src/lib/selectableScenes.ts 原字节恢复前后 SHA256 均为 `9f42b6f6567ccc5d7c5483ed943ece2d7f2cbdc7664b1a2d83d6ccf248b7193d`。
- 变异 falsy-completion-without-integrity-guard：KILLED，55 pass / 8 fail，缺失/非 boolean hasMore 与矛盾 cursor 被当成功、真实 hook ready；src/lib/api.ts 原字节恢复前后 SHA256 均为 `00588642753416853d903044b4d668fee6c00ab5b8b7a973698ee90d63ba59c7`。
- 变异 remove-duplicate-rejection：KILLED，60 pass / 3 fail，同页/跨页精确重复回执不再抛 ApiError、hook 变为 ready；src/lib/api.ts 原字节恢复前后 SHA256 均为 `00588642753416853d903044b4d668fee6c00ab5b8b7a973698ee90d63ba59c7`。三组均 try/finally 按原 Buffer 恢复，没有 git checkout。
- 真实三类选择器 SSR：未知/未加载/首或次页 HTTP/网络失败/缺 hasMore/非 boolean/矛盾终页/重复 ID 时 Qwen=1、audio=1、ordinary=1，均带“尚未过滤”，总 option flows=7 / nested=6 / packages=7；完整目录后分别 Qwen=0、audio=1、ordinary=1，总 option flows=4 / nested=4 / packages=5（嵌套排除自身，提示 option 计入总数）。
- 未执行：本次未访问生产、未启动浏览器 E2E、未复跑 ci:local；历史原快照 GET/原 workspace 保留测试仍绿，独立复审由 lead 安排，提交与推送精确 HEAD 在最终交付报告给出。
