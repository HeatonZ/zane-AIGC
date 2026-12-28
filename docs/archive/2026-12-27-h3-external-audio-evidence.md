# H3 none 与 audio.cpp 外轨：CPU 证据及未完成项

## 状态

**Draft / C 级交付未完成。** 首轮独立评审已完成（BLOCK：流程基线）；本次返工的 delta 复审由上级安排，不 merge/deploy、不发布场景。按要求 rebase 到指定基线 `041478f5eec6ed4194eb8e35fc3e4926081f5624` / 0.15.54，分支版本为 0.15.55。原阶段基线 `753e47f94f76baa6c595b6a9f1a829dd94db1409` / 0.15.47，保留 #352 上游契约校验；不是原 brief 的 eba890f / 0.15.46。

计划见 [实施计划](../superpowers/plans/2026-12-27-h3-external-audiocpp.md)，fixture 与发布边界见 [runbook](../guides/h3-external-audio-rollout.md)。最终测试提交 SHA 与本次全量结果记录在 PR 描述/Conversation，不用本页的中间结果冒充最终验证。

> 2026-12-28 独立评审返工后，分支已 rebase 到指定 `origin/main` 提交 `041478f5eec6ed4194eb8e35fc3e4926081f5624`（0.15.54），仅升分支版本为 `0.15.55`。R1–R3、R5、R8 的处理见文末「独立评审返工」；下文保留各历史阶段的原始结论。

> 2026-12-28 最终纯基线适配：在上条 `18702588afd73f05152ac12389a0625e079ff511` 全量证据保留的前提下，只将提交基线 rebase 到 `8a621584e10d145aca3973509cd3015e87037f81`（main `0.15.55`），根版本升至 `0.15.56`，未改 R1–R3 业务代码；新 head 的完整门禁结果以 PR Tested SHA 记录为准。

> 2026-12-28 合并前最后一次基线适配（用户授权）：保留 `4d2587727ad548f2465b4c2e109e699eb884e5b7` 的全量与 delta 证据，rebase 到指定 `838c454902e22854ab75123fa155ffc88098a819`（main `0.15.56`），根版本仅升至 `0.15.57`。唯一人工冲突为 drama extension 导入，同时保留上游 `InputCompatibilityPolicy` 与本 PR `export_segment_audio`；R1–R3 不改。合并后 schema 重新生成/校验；新 head 全量绿且 main 未推进才按授权 Ready 与 head-guard squash merge，否则停止，不继续追 main。仍不授权部署、重启或生产场景迁移。

## 红 → 绿证据

日志保存在本 worktree git-ignored `.superpowers/sdd/2026-12-27-h3-external-audiocpp/`，包含真实命令退出码；本页只记录可公开的结果，不提交本机日志、私有路径或凭据。

| 行为 | 红测 | 绿测与实物断言 |
| --- | --- | --- |
| H3 最终默认 none / 显式发声 / reproduce / raw / 缓存 | `provider-red.log`：缺省 payload 缺 audio、generate 被接受、含音轨 raw/缓存被接受 | `provider-green.log` 6/6；真实 CPU 静音/有声 MP4，实际 ffprobe；既有 provider 21/21 |
| 完整外轨、长轨、dub、取消、来源 | `host-red.log`：新 export kind 未支持、长 dub 未拒、dub 输出 PCM 为0 | `host-green.log` 32/32（包含既有 provider/episode）；`host-final-green.log` 10/10（含 PCM/AAC 后续扩展） |
| TTS 实际模型来源 | `source-red.log`：后端 sidecar 缺失 | 后端 audio.cpp 真实模型文件名、run/step、音频 hash、完整文本 hash；51项定向最终集合内验证 |
| produce external / silent / 长轨先拒 / 空对白 / 自动 SFX | `package-red.log`：5项业务断言红 | `package-final.log` 7/7，完整两说话人文本仅发送 voice、H3 无音色引用，mixed 替换主结果，历史 take 保留 |
| mixed 分段重复拼原 raw | `assemble-red.log`：选择历史 `/old-raw.mp4` | 保留已混对白主 files，不展开历史 raw，重复段对白拒 |
| 空对白失败回魂 | `retry-red.log`：旧对白回执被自动恢复 | 显式空对白失败保留 failed 当前 take，轨/指纹清空，旧 take 仅历史 |
| 后处理回链 | `postproc-red.log`：后处理文件没有 H3 sidecar 被拒 | 回链原始 H3 侧车与实际字节、原始/后处理均测无声 |
| 无损完整混音与 AAC | `pcm-red.log`：没有无损混音参考资产 | 独立重建 PCM 逐样本相等；AAC ±64样本对齐、相关性>0.995、归一残差<0.01 |
| BGM / 用户 SFX / 自动 SFX | `music-source-red.log`、`sfx-red.log`：音乐无后端凭证、来源未返回、自动请求被忽略 | 用户 SFX 实际非静音、标 user_supplied；伪 source=audio.cpp 拒；自动 SFX 拒；音乐实际 core.music/model/hash 侧车 |

组合定向命令：

```bash
"$ZANE_PYTHON" -m unittest scripts.test_segment_external_mix scripts.test_h3_external_audio.H3NoneTests scripts.test_backend_music_provider.MusicProviderTest scripts.test_backend_audiocpp_tts.AudioCppTtsTest scripts.test_episode_compose -q
bun test scripts/h3-none-publication.test.mjs scene-packages/drama_studio/test/external-audio.test.mjs
```

保存中间最终集合结果为 Python **51/51**，Bun **9/9**；这不是整个仓库全绿。`bun run lint` 退出0，有两条既有 frontend no-useless-fallback-in-spread warning；未改 UI。文档结构检查退出0。

## 六组承重变异（初版历史证据；最新精确 HEAD 另记 PR）

命令：`"$ZANE_PYTHON" scripts/check_h3_audio_mutations.py`。每组都因业务断言失败，非编译/导入失败；脚本备份原始字节，finally 还原并比 SHA256，绝不 git checkout 覆盖未提交实现。完整记录 `mutations.json`。

| 变异 | 红测试 | 还原前/后 SHA256（两者相同） |
| --- | --- | --- |
| 删除 provider 入口门禁 | default_final_serialized_payload_none_and_replay | `14980510e13fe81fe35928a8a1b331afc55c2931c57f3fcc1e0366e2b03404dd` |
| 删除 dub_tracks 透传 | real_dub_tracks_non_silent_onset_and_tail | `729d46f3d8ba160881444fca92aed53f0c0232183d1a28d8b3b6e4b27ba3cc58` |
| 恢复 H3 音色引用 | default external 完整动作 | `50bd68a588e0ca4f7c8db7daef76cdb589b699606bca7fb0b316a64903308e03` |
| 允许长轨默认压缩 | long_before_h3_rejected_and_atempo_explicit | `437b1386577dce60202f688a7bd3b2bb0ad6419d99431140cab304dab5f3c17a` |
| 跳过音源身份 | client_source_is_not_authentication | `437b1386577dce60202f688a7bd3b2bb0ad6419d99431140cab304dab5f3c17a` |
| 取消不传 ffmpeg | episode_ffmpeg_receives_this_execution_cancel_signal | `729d46f3d8ba160881444fca92aed53f0c0232183d1a28d8b3b6e4b27ba3cc58` |

## 全量门禁：真实失败，不能送审

中间工作树首次 `bun run ci:local`：Python 1071项，**4 failures + 2 errors**，static/worktree/docs 门禁先通过，check:fast 在 Python 失败处停止，未进入 Bun。另执行完整 Bun：**322 pass / 1 skip / 54 fail**（377项，43文件）。日志分别 `ci-first.log`、`bun-first.log`。

Python 失败：

- `test_retake_real_bun_and_asset_resolver_keep_original_segment_and_owner`、`test_revoking_during_real_child_workflow_lookup_creates_no_child_or_child_charge`：旧 operator fixtures 无新 prepare 回执，等待原 video callback 超时。
- `test_native_generation_and_assembly_bind_only_target`：旧 export mock 只返回 url，无音轨票据。
- `test_retake_stored_foreign_pointer_cannot_bypass_real_asset_owner`：旧 fixture 未装 export host，先得到 LOCAL_EXPORT_DISABLED；原跨 owner 断言未删。
- `test_default_directory_discovers_business_contracts_and_singleton`：旧断言要求 drama_studio 与 drama_episode export_kinds 全等，与本次只给 drama_studio 新 kind 的要求冲突；断言未篡改。
- `test_runtime_outputs_json_nested_media_save_asset_and_archive_media_input`：旧假 MP4 不能通过真实 ffprobe；需要换真实 CPU fixture，不放松 probe。

Bun 主要缺口：旧 mock-framework 没有 voice handler 或 segment-audio ticket，新 prepare/mix 前置触发失败；其它既有断言仍要求 H3 audio_references/Audio N。必须逐条适配新契约并保留原本的内容/时序/权限断言，不能为了绿测回落 H3发声或绕过 host。

## 2026-12-28 返工阶段：回归根因与阶段验证

从 `e822b148c8736925707ac9e5d7ea41f1cabe7ae6` 继续，保留 `576fad3822958c100b93eaf3ff1e40ae0294ca2f` 的 CPU 测量产物与报告。本阶段代码与测试尚不是最终 C 级候选；以下结果来自阶段工作树，不替代最终精确 HEAD 的 `ci:local`。

- Bun 全量 `bun-rework-green.log`：**383 项 / 44 文件，382 pass、1 skip、0 fail**。原内容、权限、失败隔离、CAS、审片与时序负例保留；只有与新契约冲突的 H3 音色断言迁移为「voice 子 run 完整台词/本人参考音色，H3 audio=none 且无 Audio N」。
- 默认宿主 mock 明确支持 prepare/mix/cleanup 与 mixed 后抽帧；取消会保留历史。移除动态 getter 导致的递归，不以缺票据的返回值伪造绿测。
- 新抓到的真实缺陷：空对白 external 成片的 null 指纹被误认成「已有对白」，包层与 host 都拒绝后来提供的 dub。`empty-mixed-red.log` 红 → `rework-host-green.log` **9/9**（包含原有 mixed 重复配音拒绝）；只对真实非空对白指纹禁止重叠。
- 音色预览和回执独立为 `voiceBindings`/`voiceRefs`，H3 `audioRefCount=0`。`voice-binding-red.log`、`voice-preview-red.log` → `voice-bindings-green.log` **3/3**；缺音色告警仍保留，明确使用 audio.cpp voice_design。
- Python 全量 `python-resume-red.log`：**1087 项，5 failures + 2 errors**，未全部归为 mock。两个 operator 等待错误发生在新增 prepare 前置（原 video/lookup 尚未执行）；native generation 的旧 export 仅返回 url；foreign-pointer 用例未装 export host，先报 LOCAL_EXPORT_DISABLED；extension export kind 的旧相等断言与包限定范围冲突；pure digest 仅 projected_actions/combined 随新公开入参变化；scene package 假视频/假 provider 不满足真实 host H3 回执和 ffprobe，需换 CPU fixture。
- lint 与文档结构检查退出0；lint 保留两条既有前端 warning，未改 UI。Python 7 项根因的定向修复、nested/取消完整矩阵、最终精确候选全量与六组变异仍继续，不停止于本阶段。

## 2026-12-28 本轮实现与阶段验证

保留原 PR #357、原 worktree 与既有 `576fad3` CPU 产物，不改 UI，不升版、不 merge/deploy/发布场景，不运行生产模型。独立评审和 delta 复审仍由上级安排。以下是已执行的阶段证据；最终精确 HEAD 的全量、测量与变异以 PR 的 Tested SHA 为准。

- **原 54 Bun / 7 Python 回归**：旧音色断言迁移到 voice 子 run；host double 补 prepare/mix/cleanup，但保留原内容、权限、CAS、计费、失败隔离与时序负例。Python 的七类原因分别是 workflow 三元组/新音轨票据前置、缺 export host、扩展包范围、公开 MCP schema 漂移，以及假 MP4/假 H3 provider。实际 CPU H3 fixture 保留 ffprobe 与后端 sidecar 门禁，不用 production 旁路凑绿。Bun 阶段全量 `bun-full-candidate.log` 为 **385 pass / 1 skip / 0 fail，386 项、44 文件**。
- **A 整集 host 门禁**：mixed 票据核对 owner/package、对白指纹、成片 sha256 和音轨数；全局 mute 不能静音可信 mixed clip，raw 逐 clip 关闭原声并要求 dub。空指纹不误认已有对白；有声 mixed 仍拒重复 dub。真实 PCM 验证起音/尾音，不靠 dubCount。
- **B nested / 后处理回链**：真实 WorkflowExecutor → core.scene → TelaProvider → CPU 后处理宿主 → segment-audio。仅替代 GPU 推理；CPU ffmpeg/probe/归档与宿主回链真实执行。H3 sidecar 增加 run/scoped step，后处理 sidecar 逐跳验证 run/step、source/output sha256；不同 run、错误 scoped step、换字节和越界路径均拒。最终 HTTP JSON 仍 `audio=none`；旧发布/其它包/reproduce/cache 门禁保留。
- **C 取消/超时**：真实 executor/store 的 TTS/H3 六个运行中停止分支保留无关 queued run；真实 CPU ffmpeg 的 request/task cancel 与 timeout 均检查进程已退出，临时目录回收、子 run 原 WAV 不删。上传途中取消和已写入 DB 后取消都通过真实 AssetService/MemoryAssetRepo；仅回收本次未提交资产/票据。取消期间的抽帧上传也跟随同一 attempt，历史 mixed 字节和票据保持不变。prepare 返回后 JS signal 取消会先清票据；同票据并发 mix 只允许一个成功，重复提交报 `AUDIO_TICKET_COMMITTED`。
- **资产回收边界**：内部 attempt 记录放在不可由 HTTP/MCP 上传参数设置的首版本记录中，不用客户可编辑的 category/group/description 认证，正常 material 分类保持不变。回收核对 owner/project/revision=1/精确 blob path/hash/run/attempt；已修改版本和客户端标签伪装拒绝。没有执行生产删除。
- **D 审片终结**：host 对派生 QC 返回值只取 frames/sheets/qc，主 asset/ref/audioReceipt 不能被替换成 raw；receipt 在派生处理和取消检查后提交。Bun 保留 completed 只能在自动审片运行后写入的断言；切换有声/无声历史 take 恢复对应 files/receipt，不触发重复 mix。
- **E / SFX**：多 speaker 完整 WAV、固定 48k/stereo/gain/delay、73 帧/3s 帧格、pad/limiter 与末尾台词继续有 CPU PCM/AAC 证据。段内和整集都支持明确用户 SFX，实际 PCM 非静音并标 `user_supplied`；`before/afterDurationSec` 仍是对白真实时长，另记完整对白+SFX 的 `preparedAudioDurationSec` 和 `sfxMixFilter`。自动 SFX/伪 audio.cpp 来源/外部 URL/绝对路径明确拒绝。BGM 默认禁止及 core.music 认证不变。
- **AI 契约**：`sfx_tracks` 加入 produce_segment 的同源 action schema。只变化 drama_studio run_segment 的 allowed_fields/input_schema 与 assemble_episode 的 SFX 描述；其它 pure/HTTP 基线未改变。已运行 `docs:ai`；生成物无漂移，不手编契约。

仍未验证：真实 audio.cpp/H3/GPU 质量、真人实听/ASR、生产发布；新资产回收未连接真实 PostgreSQL。CPU 音调是可复验声学代理，不冒充真实音色或语义正确性。全量通过也不等于独立评审通过，不自动转 Ready 或合并。

## 最终候选（2026-12-28）

代码候选 `b7ab25186e6f4d3296a5c547c2dc2ac666bad685`（基线 `753e47f94f76baa6c595b6a9f1a829dd94db1409`）。

- `bun run ci:local` **通过**：typecheck/lint/worktree/docs:ai/docs:structure 全绿；Python **1110 项 OK**（独立 `python-full-b7ab251.log`）；Bun **386 pass / 0 fail，386 项 / 44 文件**（`ci-b7ab251.log`）。本页随后只追加文档，代码树未变。
- 六组承重变异 `mutations-b7ab251/mutations.json`：provider 入口门禁、dub 透传、恢复 H3 音色引用、允许长轨、跳过音源身份、取消不传 ffmpeg 全部因业务断言变红；每条还原前后 SHA256 相同，脚本不使用 `git checkout` 覆盖未提交实现。
- CPU PCM/AAC（`measured-b7ab251/measurement.json`）：73 帧、raw audio streams **0**、mixed audio streams **1**、raw 与 mixed 容器时长均 **3.041667s**；无损 PCM `pcmEqual=true`、**292000 samples**、sha256 `85f2eaec…df129`；AAC 延迟 **0 samples**、相关性 **0.9999209432158179**、归一残差 **0.00016300081130674287**；末尾对白窗口 RMS **1025.4044**、末尾补静音窗口 RMS **0.0**。固定阈值 ±64 samples / >0.995 / <0.01。
- 真实 nested core.scene + CPU 后处理回链、真实 executor/store 的 TTS/H3 运行中 cancel/timeout、真实 ffmpeg 进程 cancel/timeout、上传与派生 QC 取消回收、同票据并发 mix、用户 SFX 实际 PCM 与来源分类均有定向测试（`precommit-target.log` 49/49，含既有测试）。

## 初版仍未完成 / 尚未自动验证（历史清单，后续以返工与最终 PR 证据为准）

1. **全量回归适配未完成。** 上述 Python fixtures 与54项 Bun旧模拟尚未逐项修正；最终候选必须重跑 ci:local，结果在PR中更新。
2. **整集 mixed/raw 的 host 级来源与去重硬门禁尚不完整。** 包层已避免展开已混段与同段 dub，但后端还须验证既有 mixed clip 的本段票据与音源指纹、按 clip 强制 raw 关原声/完整dub，不能信客户 mixedAudioVerified。不得将本轮包层校验称为完整后端认证。
3. **生产后处理/嵌套场景真实结构尚未端到端验证。** CPU回链测试只覆盖直接 child outputs.meta；真实 nested core.scene/最终后处理包装可能需展开可信原始回执。H3参数真实序列化HTTP传输与全scene执行应再用当前WorkflowExecutor/受限worker做集成，不只看fields。
4. **取消/超时矩阵仍有缺口。** 已验证预取消和整集ffmpeg本次信号透传/临时目录回收；TTS/H3运行中取消、超时、上传期间取消、取消后本次票据与已回存资产回收、重试/切take无重复mix尚未全覆盖。未证明无孤儿票据，未删除历史。
5. **完成状态时序仍需收敛。** 混音和host抽帧在completed之前；既有produce把completed写入后再做自动视听审片，尚未调整为审片后最终completed。
6. **更丰富时序尚待测。** 多speaker在包层验证；真实多speaker WAV、显式gain/delay、帧格边界、末尾台词、多镜长轨分配需扩大CPU测试。当前统一串接完整轨、zero-delay/unity gain；未声称额外gain/delay公开入参已实现。
7. **音源分类剩余边界。** 未验证跨包归档/跨owner/外URL/绝对路径全矩阵；现有解析器仍限制本人同包归档及固定版本素材。用户SFX支持整集，不支持produce段内SFX；此边界需明确拒绝/文档接口完善，不能静默忽略。
8. **未做 GPU/真人实听/生产发布。** 没有调用生产GPU/Tela/audio.cpp，不证实真实模型音色/口型/质量；无独立评审/delta复审。不因CPU测试或变异成功降低验收标准。

## 2026-12-28 独立评审返工（R1 / R2 / R3 / R5 / R8）

- **基线与升版**：按评审要求 rebase 到 `041478f5eec6ed4194eb8e35fc3e4926081f5624`（main 版本 `0.15.54`），根版本仅改为 `0.15.55`，无跟踪锁文件需同步。三处冲突分别保留 README 的两个 main 计划入口与 H3 入口、manifest 的 `emit_editing_plan` 与本 PR 音轨/SFX 字段，以及合并 schema 上重新生成的 pure digest。`docs:ai` 不选任一侧旧 hash；最终 `projected_actions=a377e1084b589d168902755bcf6b112ed15c1758c38977a63eb5823ae7ac36ef`、`combined=c21a30b91e523a0c02e401c367a931553f4fab67e18d8be7b151cd1b4e118138`。
- **R1 审片取消窗口**：审片 helper 接收/透传本次 AbortSignal，经 `runBoundScene` 执行；取消不被 graceful skip 吞掉。`produce` 在最终 completed 写入前再检查信号。`review-R1-red.log` 五项失败 → `review-R1-green.log` **5 pass / 0 fail**；邻域 **92 pass / 0 fail**。视觉审片中、声音审片中、审片完成后取消均不成功、不写 completed；原顺序与普通审片失败退化断言保留。
- **R2 完整 dub 覆盖**：`requiresDialogue=true` 的未验证 raw clip 要求正增益且实测时长的 dub 区间并集覆盖整个 trimmed clip；所有缺口之和最多一个输出帧、上限 50ms（另加 `1/48000s` 数值容差）。缺轨报 `DIALOGUE_AUDIO_MISSING`，短/断裂/静音轨报 `DIALOGUE_AUDIO_INCOMPLETE`。0.1s / 1s / 2.9s / 内部缺口 / volume=0 五个反例在 `review-R2-red.log` 为红；修复后 `review-R2-neighbors-green.log` **46/46 OK**。完整/容差内/相邻轨可通过；原 1s-at-0.5s 输入保留为拒绝，原 PCM 起音/静音断言保留在不要求对白的合法邻域。这里证明时间轴覆盖，不证明 ASR 语义。
- **R3 回收顺序**：仅本次可回收 blob 先隔离、保留字节、unlink 成功，再删 DB 行。rename 或 unlink 占用失败均报 `ASSET_CLEANUP_BLOCKED`，DB 可查询且恢复原路径；DB 拒绝/异常恢复原字节，不覆盖新出现的文件。`review-R3-red.log` 的 locked-rename 反例为红；`review-R3-unlink-red.log` 的 unlink 失败反例为红；最终 `review-R3-green.log` **26/26 OK**（含 host 邻域）。历史/foreign/revision=2/客户标签不能认证回收的原反例全部保留；没有执行真实数据删除。
- **R5 / R8 部署前置**：runbook 明确目标主机必须有 ffprobe（缺失 H3 返回 503 `H3_RAW_PROBE_UNAVAILABLE`）；部署代码前必须迁移全部有效 H3 publication 为 `audio=none`，旧 `audio=generate` 会硬失败 400 `H3_NATIVE_AUDIO_FORBIDDEN`，无 fallback。本轮没有执行迁移/发布/部署。
- **最终门禁**：新 head 的完整 `ci:local`、六组变异与精确 Tested SHA 将记录在 PR 描述/Conversation；以上定向结果不替代最终候选全量结果。继续 Draft，不标 Ready、不合并、不部署；真实 GPU/TTS/ASR/生产与 PostgreSQL 多进程回收仍未验证。
