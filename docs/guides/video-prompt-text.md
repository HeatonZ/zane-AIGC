# 视频描述单次整理为完整 H3 提示词，移除工作流分镜输入

本变更只更新 AI视频生成场景配置，不改变通用 LLM 的默认 JSON 模式，也不需要为了配置发布重启服务。`normalized_prompt` 与 `tela_storyboard_video` 都已整步删除：模型单次调用直接返回**整段** H3 六段式自然语言提示词，三路生成步骤和结果聚合步骤直接读取这段文本。`workflow.inputs.shots`、各步骤的 `shots` 绑定、两条 `shots_absent` 条件与 `select_video_output.storyboard` 端口也一并移除；H3 系统正文仍要求 `[Shot 1]` 开头的镜头描述与后续 `[Shot N]` 切镜块。

## 文件与边界

- `scripts/video-prompt-text.mjs`：纯快照变换（`transformVideoPromptSnapshot`）、`VIDEO_REWRITE_SYSTEM` 与 `VIDEO_REWRITE_PROMPT_TEMPLATE` 常量、悬空引用检查 `danglingReferences`。旧的 `validateVideoPromptText` / `normalizeVideoPrompts` 已删除，不再被序列化进任何 `core.code` 步骤。
- `examples/scenes/video-prompt-source.json`：现行脱敏快照（6 步），移除 `providerId` 与共享预设内容；`examples/scenes/video-prompt-text.json`：同源的公开变换样例（6 步）。两者都**不包含私有 provider 绑定**；不可拿样例覆盖整个生产场景，工具只变换当前草稿并保留绑定与其他步骤。
- `scripts/fixtures/video-prompt-v15.json`（8 步）与 `scripts/fixtures/video-prompt-v16.json`（7 步）：脱敏的旧版本测试基线，只供迁移测试使用，不作为公开样例或生产草稿发布。
- `scripts/video-prompt-rollout.mjs`：默认只读 dry-run，按 step id 身份做分段白名单校验；输出只有变更路径、revision 与发布回执摘要，不输出完整草稿或凭据。
- `src/lib/ownVideo.ts`、`src/components/OwnVideoResults.tsx`：「本人作品」读取提示词同时兼容新快照（`h3_rewrite`/`core.llm` 的 `prompt` 端口）与旧快照（`normalized_prompt`/`core.code` 的 `prompt` 端口），仍是固定白名单、不评估任意 `sourceRef`；展示标题为「H3 视频提示词」。

## 迁移后的步骤链（最终 6 步）

| 步骤 | 变更 |
| --- | --- |
| `tela_video_parameters` (`core.code`) | 保留 `request`（`{mode, refs, total_seconds, items}`，每项 `{index, seconds, start_seconds, end_seconds, source}`）；删除 `rewrite_items` 输出；删除 `inputs.shots`；代码里不再出现 `shots`/`board`/`storyboard` 标识或分镜分支，非分镜校验行为与 v16 逐字一致 |
| `h3_rewrite` (`core.llm`) | 删除整个 `execution`（不再 `for_each`，按单次执行）；输入只留 `request`；输出只留单个 `text` 端口 `prompt`；顶层与 `capabilityConfig` 的 `promptTemplate` 同步替换；系统正文删除 storyboard 专属段落，但保留六段式、`[Shot 1]`/`[Shot N]`、参考标签与全局切点说明 |
| `normalized_prompt` (`core.code`) | **整步删除**（前一轮已做） |
| `tela_storyboard_video` | **整步删除**（本轮删除） |
| `tela_reference_video` / `tela_first_last_video` | `prompt.sourceRef` 指向 `step.h3_rewrite.outputs.prompt`；`shots` 输入与 `shots_absent` 条件删除；其余输入、`reference_count_*`/`audio_count_tela` 条件、`role` 与采样配置不变 |
| `step_mul09e0j_3` (`core.comfyui`) | `inputs[prompt].sourceRef` 与 `comfyui.bindings[prompt,direction=input].sourceRef` 指向 `step.h3_rewrite.outputs.prompt`；`nodeId`/`property`/`workflowFile` 不变；`audio_count_comfy` 条件不变 |
| `select_video_output` (`core.code`) | 删除 `storyboard` 输入端口；代码只允许 `return { result: [...(inputs.tela ?? []), ...(inputs.comfy ?? []), ...(inputs.firstLast ?? [])] };` |
| `workflow.inputs` | 删除 `shots`；`prompt.placeholder` 删除「与分镜列表二选一；」提示，其余输入不变 |
| `workflow.outputs[key=normalized_prompt]` | 外部 key 保持不变以免破坏调用方；`label` 为「H3 视频提示词」、`sourceRef` 指向 `step.h3_rewrite.outputs.prompt`；`result` 输出不变 |

现行分支条件只剩三条：`reference_count==0` → 首尾帧；`reference_count>0` 且 `audio_count<=1` → Tela 参考；`audio_count>1` → ComfyUI。参数脚本不再提供 storyboard 模式，也不再要求同时填写 `time`；每个请求只有一个时长 `time`（3–30 秒）和一条带累计切点的 `items`。

### 参数脚本的关键修正

1. **帧数按完整时长计算**：`frames = 5 + Math.ceil((Math.ceil(totalSeconds * 24) - 5) / 17) * 17`，由累计的镜头总时长（`total_seconds`）计算并覆盖 `base.frames`；非分镜时 `total_seconds` 就是 `time`，行为与旧版一致。
2. **时间轴由脚本累计**：`items` 增加 `start_seconds`/`end_seconds`，请求里增加 `total_seconds`，模型据此把切点表达在整片时间线上。
3. **删除分镜专属分支**：`inputs.shots` 的读取、`board`/`storyboard` 模式、分镜禁媒体、≤60 项、单项 ≤16000 字符与总时长 ≤300 秒的校验都被精确片段替换删除；3–30 秒时长、媒体形状/数量/互斥、对白标签、素材标签、画幅/像素等原有非分镜校验及其错误消息保持不变。额外传入的 `shots` 数据不再影响参数或分支。

变换只用**限定替换**改动代码：v15→v16 的两处旧片段、v16→v17 的 shots/board/storyboard 片段、select 聚合代码与系统正文各匹配一次，不匹配即 throw。所有替换完成后断言最终形态：恰好六个步骤、参数代码无 `shots`/`board`/`storyboard` 标识、select 代码精确匹配、两条生成条件不含 `shots_absent`、无 `input.shots`/`"key":"shots"`/`tela_storyboard_video` 残留、无悬空引用。

变换是纯函数（`structuredClone`），支持三段幂等：v15 直接到 v17、v16 到 v17、v17 返回等价克隆。半迁移、步骤重复、参数代码漂移、系统正文/占位说明漂移、自有 legacy `config`（会被 runtime 优先执行）时一律 throw，不会用公开样例覆盖生产代码。

## 取消的兜底：模型输出不再被脚本判断

`normalized_prompt` 删除后，原来的机械保真全部消失，只剩 `VIDEO_REWRITE_SYSTEM` 的提示词约束：

- 模型正文不再被校验，非空即用：拒绝话术、JSON、代码围栏、额外章节、空白章节都会原样送进生成步骤。
- 对白与引号的逐字、次数、顺序不再有机械比对；`<d>...</d>` 只能出现在镜头描述之类的规则只能靠提示词。
- 字幕 / 闭路字幕 / 对白转写请求的拒绝不再有脚本门禁；音乐许可也只由提示词约束。
- 素材标签的类型与范围（`<Picture N>`/`<Video N>`/`<Audio N>`）、首尾帧对齐语句、长文本上限都不再由脚本检查或补写。
- 首尾帧对齐文本由模型自行写入 `retention_analysis` 与镜头描述，参数步骤也不再保证帧对齐语句逐字出现。

唯一的硬边界是 `core.llm` 的 `outputMode=text`：要求恰好一个 `text`/`string` 输出端口，空文本由 `DirectLlmProvider` 直接判失败（`LLM_EMPTY_RESPONSE`），空文本之外的任何文本都会进入下游。前述提示词的语义保真只能作为风险看待，不能当作已证明的事实；真实生成效果必须另行授权验收。

## 主代理上线步骤（本实现不执行）

先完成独立 review、合并和所需验证；本次没有真实 LLM、GPU 或浏览器生成验收，也不写生产或发布。

1. 使用已配置的 `ZANE_ADMIN_TOKEN`，只读读取目标场景当前 revision 与最新发布版本，比对并发变更。只允许本次重写链、外部提示词输出与占位说明的差异。保存旧发布 ID、当前 revision/hash 与受保护备份；不要把私有草稿提交到仓库。
2. Dry-run（下面 revision 仅示例，必须替换为刚读取值）：

   ```bash
   bun scripts/video-prompt-rollout.mjs --scene-id scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979 --expected-revision 1959
   ```

3. 工具在 dry-run 与 apply 中都强制验证白名单，越界直接 throw，不会 PATCH。白名单按 **step id 身份**而不是数组下标解析：若变更前存在 `normalized_prompt` 则允许它整步删除，若存在 `tela_storyboard_video` 则允许它整步删除，且以迁移前的位置记录 `changedPaths`；变更后其余 id 集合与相对顺序必须完全一致，新增、重排、重复 id/端口 key 都会被拒绝。逐阶段允许字段：
   - v15→v16：`tela_video_parameters` 只删 `rewrite_items` 输出；`h3_rewrite` 删 `execution`、替换 `inputs`/`outputs`/`promptTemplate`/`capabilityConfig` 的单次文本配置；下游四路把 `prompt` 改绑到 `h3_rewrite`；`workflow.outputs[key=normalized_prompt]` 只改 `label`/`sourceRef`。
   - v16→v17：`tela_video_parameters` 只删 `inputs.shots` 并精确替换代码；`h3_rewrite` 只改 `capabilityConfig.systemPrompt`；`tela_first_last_video`/`tela_reference_video` 只删各自唯一的 `shots_absent` 条件；`select_video_output` 只删 `storyboard` 端口并精确替换聚合代码；`workflow.inputs` 只删 `shots` 并精确删除 prompt 占位说明中的「与分镜列表二选一；」。
   - 其余 leaf 全部逐字段保持不变，包括 `scene`、`optionPresets`、providerId/model、`comfyui` 绑定细节、采样参数、`workflow.outputs[result]` 与任何无法解析的 `sourceRef`/`leftRef` 悬空引用（拒绝）。已迁移到六步的草稿也会被拒绝，避免重复应用。
4. 显式更新草稿但不发布：相同命令加 `--apply`。PATCH 使用完整当前 scene/workflow 与 CAS revision；任何 HTTP 409/回执不符都停止，绝不自动重试。写后未发布的草稿会保留，需要人工决定回退或继续。
5. 若审核后需要一步更新并发布：预先生成并保存一个**全新 UUID** publicationId，原 dry-run 命令加 `--apply --publish --publication-id <新UUID>`。发布 POST 使用 PATCH 回执的新 revision；旧 publicationId 会先命中服务端幂等分支，不能复用。该模式是两个非原子请求，发布失败不撤回已更新草稿。工具用结构化比较（`isDeepStrictEqual`）核对 created/ID/快照正文，失败立即停。
6. 单独发布已审核草稿时，使用真实 HTTP `POST /api/v1/scenes/{id}/publish`，body `{revision:<当前已审核revision>,publicationId:<新UUID>}`；没有 `validate_scene_draft` 注册路由。再次 GET 最新发布版并核对配置、version、publicationId、draftMatchesPublished 和共享预设差异。发布不会执行真实生成。
7. 发布后核验「本人作品」列表：新运行仍能显示视频并读到提示词（来自 `h3_rewrite`/`core.llm` 快照），旧运行继续按 `normalized_prompt`/`core.code` 快照兼容读取；来源声明不合法时整条运行不展示，文本为空或与步骤值冲突时仍保留视频（仅不展示提示词）。

回滚应基于保存的旧快照、当前 CAS revision 重新决策并发布新唯一 ID，不能覆盖并发修改，也不能删除既有不可变版本。真实生成效果验收由主代理另行授权安排。

## 风险清单（评审重点）

- **对白与引号没有机械保真**：漏写、改写、翻译、重复次数错误或把引号文字升级为对白，都不会被脚本拦住。
- **字幕不受控**：模型仍可能写出字幕指令或画面文字，脚本不再拒绝。
- **素材编号可能错乱**：`<Picture N>`/`<Video N>`/`<Audio N>` 的编号与类型、参考素材是否真被使用，只能靠提示词；错误编号会直接进入生成。
- **首尾帧对齐由模型写**：`I2VA`/`L2VA`/`FL2VA` 的对齐句子不再由程序补写，缺失或写错时不报错。
- **截断风险**：单次调用要覆盖全部请求，长文本可能被模型压缩、丢尾部或超出上下文；脚本不再有逐镜/长度兜底。
- **切点由模型换算**：`start_seconds` 换算错误会改变切点，脚本只保证提供的数值正确。
- **异常文本直达生成**：拒绝话术、JSON、代码围栏会原样成为视频提示词，失败要等到下游生成阶段甚至成片效果才暴露。
- 只有空文本被 `DirectLlmProvider` 直接阻断；其他任何非空文本都会消耗一次真实生成。

## 验证

```bash
bun run test:file -- scripts/video-prompt-text.test.mjs scripts/video-prompt-rollout.test.mjs
# 使用具备仓库依赖的现有 Python runtime：
<python> -B -m unittest scripts.test_video_prompt_text -v
bun run ci:local
```

Python 隔离测试使用真实 `WorkflowExecutor` 与受限 Bun code worker；LLM 与生成 provider 使用 fixture，校验六步链无 shots/storyboard、单次 LLM 调用、`h3_rewrite.outputs.prompt` 与 fixture 原文逐字相同、每类合法输入恰好触发一路生成、生成 provider 收到同一段提示词且不再收到 `shots`，以及仅有 shots 而无提示词的请求直接失败。它不是模型质量证明，不接触生产服务/GPU。
