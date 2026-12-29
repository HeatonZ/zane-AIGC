# H3 声音模式与 audio.cpp 外轨：发布 runbook（本轮不执行）

本分支只提交代码、CPU 测试及 Draft PR。**禁止合并、部署或发布场景**。下列生产动作必须在独立评审与最终门禁通过后，由另行授权的发布者执行；本轮没有运行 GPU、Tela 或 audio.cpp 实际模型，也没有读取或修改生产系列/会话。

H3 支持两种声音模式：

- `none`：H3 只出无声画面，对白/音效由 audio.cpp 外轨在后期提供（默认）。
- `native`：H3 原生音画同出，保留 `<d>` 对白原声，跳过 audio.cpp 配音与混音；产物必须 ffprobe 实测含音轨才交付。

场景工作流输入 `audio` 为 `none|native`，默认 `none`。历史 H3 提交值 `generate` 在 provider 内归一为 `native`，但仍拒绝任何参考音频。

## 外轨契约

- `produce_segment` / `run_segment` 默认 `audio_mode=external`，按说话人使用绑定的 `voice_audiocpp_tts` 子 run；音色参考只给 voice executor，不再给 H3。`silent` 只允许空对白。`script` 保留台词/口型但不自动 TTS。`native` 由 H3 直接出对白原声，不调用 voice 场景、`segment-audio/prepare` 或 `mix`；`per_panel` 逐格路线暂不支持 native（`NATIVE_AUDIO_PANEL_UNSUPPORTED`）。
- `native` 的 `segmentInputs.audio="native"`，提示词保留 `<d>` 与 soundscape，不追加「外轨无声拍摄」。回执为 `audioMode:"native"`、`audioRefCount:0`、`audioReceipt.mode="native"`（能取到实测值时带 `rawAudioStreamCount`）。
- `long_audio_policy=reject` 默认在 H3 调用前拒绝过长完整轨。显式 `atempo` 记录因子及真实前后时长；最多 8 倍，压缩后仍过长则报错，绝不截断。native 不经过 prepare，因此该策略只作用于 external/silent/script 的 audio.cpp 路径。
- H3 参数为 `audio=none` 或 `audio=native`（legacy `generate` 归一 native）。缺省输入视为 `none`；`forced`、空串、布尔值及大小写变体一律 `H3_NATIVE_AUDIO_FORBIDDEN`。任何非空 `audio_reference` 仍拒绝。
- native 提交给 Tela serve 时序列化为 `fields.audio="generate"`；none 仍为 `none`。native 渲染后 ffprobe 必须同时有 video 与 ≥1 audio 流，否则 `H3_NATIVE_AUDIO_MISSING`，不写完成回执、不交付。none 仍要求 0 音轨，否则 `H3_RAW_AUDIO_PRESENT`。
- 生产 H3 checkpoint 可能不带 `minimax-h3` 名称（如 `10Eros_*_hybrid_nvfp4`）；native 不依赖名称识别，以 ffprobe 实测兜底。模型不支持原生音轨时返回 `H3_NATIVE_AUDIO_MISSING`，不会静默交付无声视频。
- 产物 `.meta.json`：native 写 `audio:"native"` 与实测 `audioStreamCount`；none 写 `audio:"none"` 与 0。缓存重放要求请求模式与 meta 一致，并重跑对应 ffprobe；模式不符或篡改按失败处理，不重放。
- 显式 `audio:"native"` 对任意 video role 有效，不依赖 checkpoint 名称；非 H3 的旧 `generate`（尤其带 `audio_reference`）保持原生成语义，不做 native 探针。非 H3 `none` 行为不变。
- localExport `segment-audio/prepare` 验证 audio.cpp 的后端字节/模型/文本回执，回存完整 WAV 与本段票据。`mix` 验证 child H3 raw 及后处理产物无音轨，完整轨补静音并限幅，存无损轨、raw 与 mixed 视频。native 不进入该链路。
- `assemble_episode` 对 native 段输出 `audioMode:"native"`、`keepOriginalAudio:true`、`requiresDialogue:false`；后端 ffmpeg/concat 两条路径都要求该段 ffprobe 实测有声，缺失即 `H3_NATIVE_AUDIO_MISSING`，不静音、不回退。
- `assemble_episode.dub_tracks` 传到真实 ffmpeg 混音，声明 duration 不得缩短真实台词；已混对白段不再展开历史 raw subClips 或重复叠段对白。
- BGM 继续默认禁用。显式允许后的自动音乐必须 `core.music`/ACE-Step/audio.cpp 后端回执；素材来源为 `user_supplied`，未知为 `unknown`，client `source=audio.cpp` 不构成认证。无独立 SFX provider，自动生成 SFX 明确报错；明确用户音效可经 `produce_segment.sfx_tracks` 或 `assemble_episode.sfx_tracks` 混入，记录来源、真实时长、起点、音量与滤镜，不截断越界素材。

## 部署前硬性前置（R5 / R8）

部署本分支后端到工作台主机前，发布者必须逐项确认；未满足时不得部署。

- **R5 · 部署机器必须有 ffprobe。** H3 视频在最终回执前由 provider 调用 ffprobe 实测音轨：none 必须无音轨，native 必须至少 1 条音轨。查找顺序是 `FFPROBE_PATH`，否则 `PATH` 中的 `ffprobe`。缺 ffprobe 时 H3 视频明确返回 HTTP 503 `H3_RAW_PROBE_UNAVAILABLE`，不会跳过实测或回落到“相信参数”。部署前在目标主机用实际运行服务的用户执行 `ffprobe -version`；若配置了 `FFPROBE_PATH`，核对该文件存在且可执行。audio.cpp 外轨的 prepare/mix/整集合成同样依赖 ffprobe，缺配置时返回 503 `PACKAGE_COMPOSITION_UNAVAILABLE`。
- **R8 · 部署前核对所有有效 H3 发布的声音模式。** 新 provider 接受 `audio=none`、`audio=native`，并把历史 `audio=generate` 归一为 native；仍拒绝 `forced`、空串/布尔值等非法值与任何 `audio_reference`。部署前逐条核对有效 H3 发布：none 段不得要求参考音频或强制发声；native 段必须已确认目标 Tela 版本真实输出音轨（当前轮未做 GPU 验证）。若旧发布仍传 `audio_reference` 或非法值，其 H3 调用会返回 HTTP 400 `H3_NATIVE_AUDIO_FORBIDDEN`；不得通过关闭门禁绕过。场景侧还需迁移为带 `audio` 输入的版本（见下节），未迁移的旧发布继续按自身参数运行。

## 本地只读代码 fixture

`examples/scenes/h3-none-publication.mjs` 以仓库脱敏样例 `video-prompt-text.json` 的真实 `tela_video_parameters` 为基础，只将唯一 `audio:"generate"` 改为 `audio:"none"` 并拒绝音色引用。源代码漂移或已迁移状态不匹配时拒绝，不可整体覆盖生产 workflow。它还导出 `postprocessFixture={keepAudio:false}` 和默认零算力的 `dryRunPackageRequest`。

`examples/scenes/h3-native-audio-publication.mjs` 提供纯函数 `transformH3NativeAudioScene(snapshot)`：只接受含唯一 `seed:-1, audio:"none", request:` 锚点、`audio_references` 拒绝守卫和 `postproc_video` 唯一 `keepAudio: false` 的 live 快照；漂移或已迁移一律拒绝。它新增可见 workflow 输入 `audio`（`none|native`，默认 `none`）、参数步骤 `audio → input.audio` 绑定、`postproc_video` 的 `audio_mode → step.tela_video_parameters.outputs.audio` 绑定，并把后处理改为 `keepAudio: String(inputs.audio_mode ?? "none") === "native"`。

在本 worktree 打印 fixture（不写文件、不发布）：

```bash
bun -e 'import {parameterCodeFixture, dryRunPackageRequest} from "./examples/scenes/h3-none-publication.mjs"; console.log(parameterCodeFixture); console.log(JSON.stringify(dryRunPackageRequest, null, 2));'
```

`scripts/h3-native-audio-rollout.mjs` 默认 dry-run：读取 `--snapshot <本地场景导出 JSON>`，只打印变换后的 workflow，不调用管理端。显式 `--apply` 才 GET/PATCH；`--apply --publish --publication-id <UUID>` 才发布，且必须显式提供 `--expected-revision`。PATCH/POST 均做 revision-CAS 与回执正文比对，409/断连/回执不符停止，不重试。**本任务禁止对生产运行。**

此请求需要先在隔离测试工程创建示例剧集/分集。正式模型测试还需要为甲/乙绑定已授权的固定版本角色音色；不得把示例名或任意文件路径当作生产素材。

## 后续发布步骤（待另行授权）

以下 1–8 是 R8 要求的迁移前置，必须在部署本分支后端前完成；第 6 步起的 GPU 验收及真正部署仍需另行授权。

1. 保存当前场景 draft revision、当前已发布 publicationId 与完整快照 hash；核对实际步骤 `tela_video_parameters`、`postproc_video` 及两个 `core.tela` 生成分支，不覆盖其它线程改动。
2. 用 `h3-native-audio-publication.mjs` 的纯函数变换应用到**当前**场景快照；核对新增 `audio` 输入、参数步骤绑定和 `postproc_video` 的 `audio_mode` 绑定。禁止只改 manifest 或外部传入 audio 后指望旧参数脚本不覆盖。
3. 继续移除 H3 音色引用与 `<Audio N>` 音色保留指令：`audio_reference` 在 provider 与参数脚本两层都拒绝，音色只属于 audio.cpp。首尾帧及媒体白名单保持现有 fail-closed 边界，不开放 `audio_input`。
4. `postproc_video` 的 raw 后处理改为按 `audio_mode` 条件 `keepAudio`：none/silent 为 false，native 为 true；保留实际 H3 raw 和 `.meta.json`，以及宿主写入的 `.mp4.postproc-source.json`。逐跳核对本次 run/scoped step、源和输出 sha256；缺失来源记录时拒绝，不用 client 字段补认证。不要删历史产物。
5. 使用同源场景 HTTP/MCP 草稿入口和 revision-CAS 更新，先在隔离测试工程零算力预检。字段、发布调用及回执以当前 `docs/ai-openapi.json` / `docs/ai-tools.md` 为准，不复用旧 rollout 的白名单来发送本次新差异。此文不提供未经当前契约验证的生产 PATCH payload。
6. 独立审查草稿实际 diff 与以下 CPU 门禁；另行 GPU 授权后分别验收：none 路径 H3 raw 0 audio stream + audio.cpp 完整台词/mixed 实听；native 路径 H3 产物实测 ≥1 audio stream 且 `<d>` 对白原声可听。未知结果停止，不重试产生重复任务。
7. 经新一次授权用当前 revision 发布新的唯一 publicationId，核对固定版本快照与发布回执。409/断连/回执不符停止并对账，不自动重发；保留旧发布便于回退。**本轮没有执行这些步骤。**
8. 部署门禁：逐一核对全部有效 H3 publication 的声音模式：none 段无参考音频、无需强制发声；native 段已通过 GPU 实测含音轨；历史 `generate` 会按 native 处理，需确认其产物真实有声。非法值与 `audio_reference` 必须清除。同时在目标部署主机确认 R5 的 ffprobe 可用。两项都确认后才能按 [production-updates.md](production-updates.md) 部署新后端；否则停止部署并先完成迁移。

## CPU 验证命令

`ZANE_PYTHON` 必须指向有效 Python 环境，PATH 的 Store alias 不是本仓库的 Python。全部在本独立 worktree 执行：

```bash
"$ZANE_PYTHON" -m unittest tests.test_h3_external_audio tests.test_segment_external_mix tests.test_backend_audiocpp_tts tests.test_backend_music_provider tests.test_episode_compose -q
bun test tests/h3-none-publication.test.mjs tests/h3-native-audio-publication.test.mjs tests/h3-native-audio-rollout.test.mjs scene-packages/drama_studio/test/external-audio.test.mjs scene-packages/drama_studio/test/native-audio.test.mjs
"$ZANE_PYTHON" scripts/check_h3_audio_mutations.py
bun run ci:local
```

核心 PCM 测试独立重建 resample/格式量化/unity gain/zero delay/pad/latency-compensated limiter，逐样本比较无损输出；AAC 使用 ±64 样本对齐、相关性 >0.995、归一残差 <0.01，不比有损 hash。测试的声音为本地 CPU 合成信号，不冒充真实台词识别或真实模型质量。

## 当前阻塞与未测项

- **native 真实音轨未做 GPU 验证**：CPU 测试只证明接受/序列化/ffprobe 门禁/回执与组装逻辑；没有启动 Tela、没有证明目标 checkpoint 实际输出音轨、音画同步或对白可听性。
- **场景真实迁移未执行**：fixture 只覆盖参数代码、workflow 输入、参数绑定与 postproc 绑定/代码；没有读取或发布生产场景。
- **per_panel + native 明确不支持**：`NATIVE_AUDIO_PANEL_UNSUPPORTED`，需改用 first_panel/ref2va 单次生成。
- CPU 测试的声音为本地合成信号，不冒充真实台词识别或真实模型质量。生产切换遵守 [production-updates.md](production-updates.md)，本任务不授权部署。
