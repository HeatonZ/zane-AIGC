# 三个归档场景包适配实施计划

**Goal:** 将 PR #108 的 ai_image、drama_episode、story_video 从 legacy 迁至默认发现目录，在当前 Python/Bun 架构真实执行并保留 ID、发布版本绑定、输入输出及状态行为。

**Architecture:** 包仅通过受控 RPC 请求场景、资产和编排；Python 组合根将包桥接到既有 SceneService/RunService/AssetService。子运行必须使用声明的固定已发布版本，从同一运行读取终态和归档产物；缺服务明确失败，禁止 placeholder 成功。包不得读写任意主机文件或启动进程。

**依据:** 用户本次明确实现授权、AGENTS.md、PR #108 归档计划及当前 backend/runtime/build.py。

## 约束与方案选择

- 基于最新 origin/main d8d5654（产品 0.2.14），官方 setup-worktree.ps1 创建 codex/restore-scene-packages。
- 全部编辑、测试仅在独立项目工作树完成；不部署到生产。用户未要求“不合并”；合并按 AGENTS.md 由交付 agent 执行，具体由主代理安排。
- 不启用项目全盘文件访问，不把系统路径交给包；保留既有包/场景/发布版本 ID。
- 不恢复旧 Node 服务。优先现有运行队列、归档媒体、资产及受控导出/后处理；无实际依赖时明确失败并报告。
- 升产品至 0.2.15；锁文件已忽略，不重新跟踪。
- 方案：受控宿主桥接（选用，复用唯一状态与生命周期）；拒绝恢复旧环境/裸路径（越权）；拒绝只搬包或 mock runner（假成功）。

## 任务

- [x] 1. 提交仅含本计划的 Draft PR，目标 main；确认远端草稿后实施。
- [x] 2. 加回归：真实 Bun worker 的包输入、默认发现、未装配失败、固定发布版本执行、真实终态/归档输出；通过正常包入口验证而非只测回调。
- [x] 3. 实现包运行桥接并在 backend/runtime/build.py 装配。场景回调校验声明绑定、使用 SceneService 发布快照提交 RunService，轮询同一运行，终态/失败/取消/超时不能伪造成功；用户范围与积分边界由宿主保证。
- [x] 4. 改写三包入口，清除 Node 文件/进程直接访问，保留业务动作和状态；必要导出/拼片由受控资产/编排能力代办，非法路径与跨用户/跨包来源拒绝。迁到 scene-packages 默认发现。
- [x] 5. 隔离内存仓库 + 真实执行器/worker + fake provider，无 GPU 验证各动作、用户状态隔离、输出、失败/缺依赖和受控导出。保留必要回归，清理自建临时文件。
- [x] 6. 升版并更新文档索引/使用边界，运行局部测试、worktree:check、docs:structure:check 和最终候选 ci:local。PR 记录 SHA/命令/结果/未验证功能，推送；不部署生产，合并由主代理按 AGENTS.md 安排。

## 实测与遗留（候选提交见 PR）

- 三个包已迁回 `scene-packages/` 根目录，`CodePackageService.reload_all()` 默认发现 3 个包；真实 Bun worker 经既有 `WorkflowExecutor`/队列执行子运行并归档产物。
- 已验证：ai_image 固定发布版执行/失败/空输出/单次结算/归档媒体与跨用户拒绝；story_video 项目-段落-配图-图生图-配乐-导出 ZIP 与跨用户拒绝；drama_episode 建集/分段出片/历史 take 选择/失败落账与跨用户隔离。
- 短剧整集合片（`rebuild_episode` 的 `episode-video` 计划）当前宿主没有受控合成能力，明确返回 503 `PACKAGE_COMPOSITION_UNAVAILABLE` 并保持 `settledCreditsUnits=0`，不伪装成功；分段视频仍可下载。后续需单独接受控合成。
- 生产库只读核对：7 个原绑定只有 `story_video/music` 的 sceneId+publicationId 仍存在，其余 6 个缺失；不改生产，运行会按 `SCENE_VERSION_NOT_FOUND` 明确失败，需要通过后台配置替绑。
- 修复：`runner.mjs` 日志回调在包退出前 flush（避免日志被截断/交错）；`drama_episode` 的 `snapshotTake` 不再用 take 的 undefined `segment` 覆盖段记录导致段列表变空。

## Review Focus / 风险

- 长时生成、等待人工审核或缺发布版本：需要真实失败/取消与可诊断结果，不能以空 outputs 当成功。
- 用户 KV 与历史状态：保持键、revision 冲突行为，不把不同用户状态混在一起。
- 输出 URL/资产/拼片：仅授权来源，不能将任意字符串解释为本机路径。
- 子运行积分：避免重复预扣/重复结算，按现有账本实测。
- 没有外部 TTS/模型/发布场景/编辑器时：fake provider 验证架构，不声称真实模型与编辑器端验收通过。
