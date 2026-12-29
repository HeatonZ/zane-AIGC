# 视频描述单次整理为完整 H3 提示词

AI 视频生成场景使用单个视频描述；`h3_rewrite` 单次返回完整 H3 六段式自然语言提示词。模型输出不再经 `normalized_prompt` 脚本校验或拼装。通用 LLM 默认 JSON 模式、其他 ComfyUI 长文分镜场景不变。

## 当前步骤链（8 → 6 步）

1. `tela_video_parameters`（`core.code`）：校验用户描述、3–30 秒时长、画幅和素材编号，输出 `request`（`mode/refs/total_seconds/items`）和 `size/frames/audio/seed`。只有一个 item；帧数使用 `5 + Math.ceil((Math.ceil(totalSeconds * 24) - 5) / 17) * 17`。工作流输入 `audio` 为 `none|native`（默认 `none`）；参数步骤读取 `input.audio`，拒绝 `audio_references`，非法值抛 `INVALID_AUDIO_MODE`，历史 `generate` 归一为 `native` 后由 `audio` 输出透传。`postproc_video`（若该场景含后处理）绑定 `step.tela_video_parameters.outputs.audio`，仅 native 时 `keepAudio:true`。
2. `h3_rewrite`（`core.llm`）：无 `for_each`，输入完整 `request`，输出唯一 `text` 端口 `prompt`。
3. `tela_first_last_video`：`reference_count==0`，读取共享 prompt 与参数。未提供媒体可文生视频；带首尾帧目前被 provider 在启动/发送前拒绝。
4. `tela_reference_video`：`reference_count>0 && audio_count<=1`，仅 `ref2va` 的 image 类型 `references` 按当前 tela serve `/v1/videos` JSON `refs[]` 契约绑定为 data URI 并提交；这只证明字段映射，不声称真实生成质量已实测。引导视频、音频、首尾帧及其他角色的参考媒体仍在启动/提交前返回 `TELA_MEDIA_UNVERIFIED`，不忽略媒体、不自动转其他能力。
5. `step_mul09e0j_3`（`core.comfyui`）：`audio_count>1` 时使用既有多音频绑定；输入和 `comfyui.bindings` 的 prompt 同指 `step.h3_rewrite.outputs.prompt`。工程、节点、模型、采样参数不变。
6. `select_video_output`：收集三个分支的结果；已删除 storyboard 收集分支。

`normalized_prompt` 与 `tela_storyboard_video` 整步删除，生成步骤均不再绑定 shots。工作流外部 `normalized_prompt` key 保持兼容，只改标签和来源为 `h3_rewrite.outputs.prompt`。

## 旧客户端与 fail-closed 边界

`workflow.inputs.shots` 保留为 **hidden、非必填、默认空数组** 的拒绝专用兼容字段；参数步骤显式绑定 `input.shots`。网页不展示，但旧 HTTP/MCP 客户端提交的非空 shots 仍穿过实际绑定，在 LLM/生成前失败，即使 prompt 有效也不静默忽略。这不是恢复 storyboard 能力，也不对通用 ComfyUI 禁止 shots。

Tela 仅使用受管 serve。关闭 serve、管理器缺失、启动失败、视频缺 frames 都明确失败；不存在 one-shot CLI、`--shots` 或发送失败后的回退。仅 `ref2va` 的参考图按当前官方 serve 契约放行，这不代表真实生成能力或质量已实测；引导视频、音频、首尾帧及其他角色的参考媒体 data URI 生成接口尚未有可信真实验证，因此在启动/提交前拒绝。mock 成功、二进制存在 data URI 解析代码均不能确认能力。独立超分的 multipart 契约见 [视频后处理](video-postproc-runner.md)。

## 文件与迁移工具

- `scripts/video-prompt-text.mjs`：纯快照变换、H3 提示词常量和悬空引用检查。只接受完整旧态或完整新态；半迁移、重复端口/步骤、代码漂移、自有 legacy config 均拒绝。
- `examples/scenes/video-prompt-source.json`：脱敏迁移前 8 步基线。
- `examples/scenes/video-prompt-text.json`：同源生成的 6 步样例，不含私有 provider 绑定；不可整体覆盖生产场景。
- `scripts/video-prompt-rollout.mjs`：默认 dry-run；按确定性变换结果和步骤身份做严格白名单核对（允许场景描述和 prompt 标签/placeholder 独立编辑），不授予任意工作流修改权限。
- `examples/scenes/h3-native-audio-publication.mjs` + `scripts/h3-native-audio-rollout.mjs`：H3 原生音画同出（native）场景迁移纯函数与 revision-CAS 发布工具；默认只读本地快照 dry-run，不调用管理端。
- 本人作品兼容读取新 `h3_rewrite` 与旧 `normalized_prompt` 快照，仍使用固定白名单。

迁移允许整步删除上述两步骤、隐藏拒绝专用 shots 输入、移除 Tela startCondition 的 `input.shots` 条件和 select 的 storyboard 绑定；其余 providerId、模型、ComfyUI 工程/节点/采样配置及相对顺序必须保留。

## 发布与回滚（本轮不执行）

独立审查通过后，另行授权才可发布场景。读取当前 revision 和发布版本，保存旧快照/hash，再运行 dry-run：

```bash
bun scripts/video-prompt-rollout.mjs --scene-id <场景ID> --expected-revision <刚读取的revision>
```

显式 `--apply` 只更新草稿；`--apply --publish --publication-id <预先保存的新UUID>` 才发布。PATCH/POST 是两个非原子请求；409、断连或回执不符停止并对账，不重试、不撤回并发修改。核对发布 ID、固定版本快照及本人作品的新旧提示词显示；回滚需基于保存快照和当前 CAS revision 发布新唯一 ID，不能覆盖其他修改。

## 风险与验证

`outputMode=text` 只硬性阻断空模型文本。拒绝话术、JSON、围栏和异常非空文本可能原样进入生成；对白、字幕、素材编号、首尾帧对齐等语义只靠提示词，不能声称机械保真或已完成真实模型验收。

```bash
bun test scripts/video-prompt-text.test.mjs scripts/video-prompt-rollout.test.mjs
<python> -B -m unittest scripts.test_video_prompt_text scripts.test_backend_tela_serve -v
bun run ci:local
```

实际 `WorkflowExecutor` + 受限 Bun worker 回归覆盖有效 prompt + 非空 shots 在真实输入绑定后失败且 LLM/Tela/ComfyUI 均不调用；合法单描述只有一次 LLM 和一个分支。fixture 只证明编排与拒绝契约，不证明 LLM/GPU 质量。本轮不合并或部署生产。
