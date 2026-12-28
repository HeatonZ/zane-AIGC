# H3 none 与 audio.cpp 外轨成片 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. 本任务唯一实现者，独立评审由上级安排；不 merge/deploy，保持 Draft。

**Goal:** H3 只生成无声画面；完整对白由绑定的 audio.cpp voice executor 生成，经 host 验证、混音、归档后才交付。

**Architecture:** core.tela 在 reproduce 合并与 checkpoint 解析后执行 H3 none 门禁；包只给视频视觉/口型指令。受限 localExport 将子 run 的 WAV 与 raw 视频验证并回存本段 package run；整集合成传递真实 dub tracks，绝不截断对白。

**Tech Stack:** Python、Bun、现有 CPU ffmpeg/ffprobe、owner-scoped assets。无新依赖。

**Spec:** 本次交付 brief（验收契约以下逐项固化）。

## Global Constraints / 开工前 3 分钟自检

- C 级：跨 provider、package、host、回执与媒体归属。基线 `753e47f94f76baa6c595b6a9f1a829dd94db1409` / 0.15.47，比原 brief 多 #352，保留上游。
- 独立 worktree `feat/h3-external-audiocpp` 已由 setup-worktree.ps1 初始化；先计划提交、Draft PR，再红测实现。
- 不改 UI、speed、Ming3 basic；不发布生产场景、不访问生产 GPU/Tela、不重启、不删历史/生产数据、不读无关用户系列/会话。
- 首轮 Draft 不升版、不合并、不部署；独立评审、delta 复审留给上级。任何红门禁直接报告。2026-12-28 评审返工按指示 rebase 到指定基线 `041478f` / 0.15.54，仅将根版本升至 0.15.55，仍保持 Draft、不合并、不部署。
- 不开放 audio_input 媒体白名单；信后端 provider/receipt/实测，不信 client source 字段。无自动 SFX provider，自动 SFX 请求报错。

## Acceptance criteria

1. H3 缺省 / 旧发布 / 其它包 / reproduce → 最终序列化 audio=none；显式 generate/forced 提交前拒绝；image/非 H3 不变；缓存重放也须参数 none 且实测无音轨。
2. 默认 external、silent 只允许空对白 → 按说话人调用 voice 子 run 完整文本，音色仅给 audio.cpp；H3 不收 audio_references / Audio N 音色指令；长轨 H3 前拒绝，仅显式 atempo 可后处理，记录因子、真实前后时长。
3. raw 实测无音轨 → 完整 WAV pad/mix、raw/mixed/轨回存本段 package run，记录 child run/step、实际 provider/model、sha256、duration、fingerprint、mix 参数；主 files 替换后抽帧/QC/审片；不能伪称同 run。
4. 整集 mixed clips 保留原声、不重复叠对白；raw clips 关闭原声并混 dubTracks；真实 PCM 起音/尾音/片长证明传参；超出真实片长对白拒绝，禁止 atrim/shortest 偷截。
5. 空对白重拍清当前轨/指纹不复活旧台词；失败/取消不降级 H3 发声，不删历史；取消信号贯穿本次子任务/ffmpeg/上传/派生 QC；BGM core.music/audio.cpp，默认禁 BGM。段内和整集的明确用户 SFX 可混并标 user_supplied，自动 SFX/伪来源/越权/越界拒；同票据并发或重复 mix 不产生第二份混音。

## Review Focus / Boundary counterexamples

- 空对白、缺省、3s 最小与帧格 5+17n，目标秒数不等于真实片长。
- 多说话人、长轨上限前后、末尾台词、atempo 后时长；lossless PCM 同参数逐样本重建，AAC 用延迟对齐相关性/残差不比 hash。
- 绝对路径/外 URL/跨 owner/跨包归档/伪 source：host 只解析授权媒体与真实回执。
- cancel TTS/H3/ffmpeg/timeout、失败重试、切 take：局部回收，无历史删除、无重复 mix。
- 最可能 BLOCK：只改 manifest 被旧发布绕过；dubCount 假绿；目标秒数截断。分别以最终 payload、实际 PCM 与长轨反例捕获。

## Tasks

### 1. Provider final gate
- [ ] 写公共 execute/最终 payload 红测，覆盖 H3、非 H3、image、reproduce、缓存。
- [ ] 实现模型身份解析后、receipt 前门禁与最终提交断言；ffprobe 输出/重放无音轨。
- [ ] 定向测试绿，保留红/绿证据。

### 2. Host 外轨与实际合成
- [ ] 写真实 CPU ffmpeg + localExport 入口红测：归属、来源、完整时长、pad、atempo、cancel；dub 传参非静音。
- [ ] 新增包限定 segment 外轨导出，复用 owner-scoped resolver/资产归档/本次取消；episode dub 校验真实时长并传参。
- [ ] lossless PCM/AAC 与媒体 probe 验证。

### 3. Package orchestration
- [ ] produce 公共 action 红测：默认 external、silent/非法模式、voice 完整文本、无 H3 声音引用、空对白历史、SFX/BGM。
- [ ] 新包内音轨模块；produce 在 H3 前准备 TTS/验证轨，H3 后 host 混音替换主 files；assemble mixed 不重叠/raw 明确 dub；manifest 露 HTTP/MCP 入参。
- [ ] 定向 Bun 测试与现有回归绿；fixture + 发布 runbook（只生成代码，绝不发布生产）。

### 4. Verification / Delivery
- [ ] 至少五组业务变异：删 provider 门禁、删 dub 传参、恢复音色引用、允许长轨截断、跳过来源/取消；备份还原 sha256 一致。
- [ ] bun run ci:local，文档结构检查，记录最终 Tested SHA 与全部失败/未测项。
- [ ] 推送并更新 Draft PR：Risk level、Acceptance criteria、Boundary counterexamples+evidence、Unverified、Tested SHA；不转 Ready、不 merge，保留 worktree。

## Execution status (2026-12-27)

已保存 provider 与外轨 host/package 实现，Draft PR #357。定向 Python51项、Bun9项通过，六组承重变异均因业务断言红且字节还原sha一致；**不是 C 级完成**。中间全量 ci:local Python4失败+2错误，另跑Bun54失败，旧测试模拟与新外轨前置需要适配；最终候选全量结果在PR记录。整集host来源/去重、取消矩阵、completed与审片顺序及真实nestedscene链路仍缺验收，不自行删减需求。

详细证据与逐项剩余见 [验收记录](../../archive/2026-12-27-h3-external-audio-evidence.md)；[发布runbook](../../guides/h3-external-audio-rollout.md)仅提供代码fixture与待授权步骤，本轮未发布场景/未跑GPU。worktree保留，独立评审与delta复审由上级另派，保持Draft、不升版、不merge/deploy。

## Unverified at kickoff

真实 audio.cpp/GPU 输出、真实 H3 无声输出、生产发布链路均未运行。本地 CPU fixtures 可证明合成与门禁；不能代替 GPU 实测。独立评审由上级另派。当前文件实际位置已变化：`backend/domains/packages/{runtime.py,episode_compose.py,extensions/drama.py}`，不是 brief 的旧 js_worker 路径。
