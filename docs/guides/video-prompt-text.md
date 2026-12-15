# 视频描述单次整理为完整 H3 提示词

本变更只更新 AI视频生成场景配置，不改变通用 LLM 的默认 JSON 模式，也不需要为了配置发布重启服务。模型单次调用直接返回**整段** H3 六段式自然语言提示词，四路生成步骤直接读取这段文本；`normalized_prompt` 步骤被整步删除，模型输出不再经过任何脚本校验或拼装。

## 文件与边界

- `scripts/video-prompt-text.mjs`：纯快照变换（`transformVideoPromptSnapshot`）、新的 `VIDEO_REWRITE_SYSTEM` 与 `VIDEO_REWRITE_PROMPT_TEMPLATE` 常量、悬空引用检查 `danglingReferences`。旧的 `validateVideoPromptText` / `normalizeVideoPrompts` 已删除，不再被序列化进任何 `core.code` 步骤。
- `examples/scenes/video-prompt-source.json`：现行 v15 脱敏迁移前基线（8 步、含 `normalized_prompt`/`for_each`、移除 `providerId` 与共享预设内容）。
- `examples/scenes/video-prompt-text.json`：同源变换后的公开样例（7 步），**不包含私有 provider 绑定**。不可拿样例覆盖整个生产场景；工具只变换当前草稿并保留绑定与其他步骤。
- `scripts/video-prompt-rollout.mjs`：默认只读 dry-run，按 step id 与相对顺序做白名单校验；输出只有变更路径、revision 与发布回执摘要，不输出完整草稿或凭据。
- `src/lib/ownVideo.ts`、`src/components/OwnVideoResults.tsx`：「本人作品」读取提示词同时兼容新快照（`h3_rewrite`/`core.llm` 的 `prompt` 端口）与旧快照（`normalized_prompt`/`core.code` 的 `prompt` 端口），仍是固定白名单、不评估任意 `sourceRef`；展示标题改为「H3 视频提示词」。

## 迁移后的步骤链（8 → 7 步）

| 步骤 | 变更 |
| --- | --- |
| `tela_video_parameters` (`core.code`) | 保留 `request`（`{mode, refs, total_seconds, items}`，每项 `{index, seconds, start_seconds, end_seconds, source}`）；删除 `rewrite_items` 输出与返回字段 |
| `h3_rewrite` (`core.llm`) | 删除整个 `execution`（不再 `for_each`，按单次执行）；输入只留 `request`；输出只留单个 `text` 端口 `prompt`；顶层与 `capabilityConfig` 的 `promptTemplate` 同步替换 |
| `normalized_prompt` (`core.code`) | **整步删除** |
| `tela_storyboard_video` | 输入换成 `prompt`（← `step.h3_rewrite.outputs.prompt`）+ `size/frames/audio/seed`（← 参数步骤）；删除 `shots` 输入；`startCondition`、`role=ref2va` 与采样配置不变，本轮不加 `references` |
| `tela_reference_video` / `tela_first_last_video` | 删除 `shots` 输入，`prompt.sourceRef` 改指向 `step.h3_rewrite.outputs.prompt`；其余输入与 `startCondition`/`role` 不变 |
| `step_mul09e0j_3` (`core.comfyui`) | `inputs[prompt].sourceRef` 与 `comfyui.bindings[prompt,direction=input].sourceRef` **两处**同步改绑；`nodeId`/`property`/`workflowFile` 不变 |
| 四路 `startCondition` | 全部保持原样：`shots` 非空 → 多镜头；`shots` 空且 `reference_count==0` → 首尾帧；`shots` 空且 `reference_count>0` 且 `audio_count<=1` → Tela 参考；`audio_count>1` → ComfyUI。参数脚本仍禁止分镜与媒体同时出现，因此不会漏路或重复触发 |
| `select_video_output` | 不变 |
| `workflow.outputs[key=normalized_prompt]` | 外部 key 保持不变以免破坏调用方；只改 `label`（`H3 视频提示词`）与 `sourceRef`（`step.h3_rewrite.outputs.prompt`）；`result` 输出不变 |

### 参数脚本的两处关键修正

1. **帧数按完整时长计算**：`frames = 5 + Math.ceil((Math.ceil(totalSeconds * 24) - 5) / 17) * 17`，由累计的镜头总时长（`total_seconds`）计算并覆盖 `base.frames`；旧脚本用共享的 `input.time` 计算，分镜模式根本没有填写 `time` 也会算错。非分镜时 `total_seconds` 就是 `time`，行为一致。
2. **分镜时间轴由脚本累计**：`items` 增加 `start_seconds`/`end_seconds`，请求里增加 `total_seconds`，模型据此把各镜的本地时间换算成整片时间线上的切点。

参数脚本只用**限定替换**改动：旧的 `frames` 行与含 `rewrite_items` 的返回尾部各匹配一次，不匹配即 throw，不会用公开样例整段覆盖生产代码。所有原有输入校验（媒体形状与数量、最多 1 段参考视频、分镜禁媒体、分镜 ≤60 项且每项 1–30 秒且总计 ≤300 秒、非分镜 3–30 秒、对白标签完整、素材标签一致）保持不变；对模型输出的校验没有也不需要搬进脚本。

变换是纯函数（`structuredClone`），完成后断言无 `step.normalized_prompt.` 与 `step.h3_rewrite.outputs.items` 残留。旧态（`normalized_prompt` 存在）执行迁移；完整新态返回等价克隆；半迁移、步骤重复、参数代码漂移或任一相关步骤存在自有 legacy `config`（会被 runtime 优先执行）时一律 throw，避免 runtime 悄悄绕过新契约。

## 取消的兜底：模型输出不再被脚本判断

`normalized_prompt` 删除后，原来的机械保真全部消失，只剩 `VIDEO_REWRITE_SYSTEM` 的提示词约束：

- 模型正文不再被校验，非空即用：拒绝话术、JSON、代码围栏、额外章节、空白章节都会原样送进生成步骤。
- 对白与引号的**逐字、次数、顺序**不再有机械比对；`<d>...</d>` 只能出现在镜头描述之类的规则只能靠提示词。
- 字幕 / 闭路字幕 / 对白转写请求的拒绝不再有脚本门禁；音乐许可也只由提示词约束。
- 素材标签的类型与范围（`<Picture N>`/`<Video N>`/`<Audio N>`）、首尾帧对齐语句、16000 字符上限都不再被脚本检查或补写。
- 首尾帧对齐文本由程序拼装改为模型自行写入 `retention_analysis` 与镜头描述，参数步骤也不再保证帧对齐语句逐字出现。

唯一的硬边界是 `core.llm` 的 `outputMode=text`：要求恰好一个 `text`/`string` 输出端口，空文本由 `DirectLlmProvider` 直接判失败（`LLM_EMPTY_RESPONSE`），空文本之外的任何文本都会进入下游。前述提示词的语义保真只能作为风险看待，不能当作已证明的事实；真实生成效果必须另行授权验收。

## 主代理上线步骤（本实现不执行）

先完成独立 review、合并和所需验证；本次没有真实 LLM、GPU 或浏览器生成验收。

1. 使用已配置的 `ZANE_ADMIN_TOKEN`，只读读取目标场景当前 revision 与最新发布版本，比对并发变更。只允许本次重写链、外部提示词输出与 UI 文案的差异。保存旧发布 ID、当前 revision/hash 与受保护备份；不要把私有草稿提交到仓库。
2. Dry-run（下面 revision 仅示例，必须替换为刚读取值）：

   ```bash
   bun scripts/video-prompt-rollout.mjs --scene-id scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979 --expected-revision 1957
   ```

3. 工具在 dry-run 与 apply 中都强制验证白名单，越界直接 throw，不会 PATCH。白名单按 **step id 身份**而不是数组下标解析，因此删除 `normalized_prompt` 造成的下标位移不会误报：变更前后步骤 id 必须唯一，变更后 id 集合必须等于变更前集合去掉 `normalized_prompt`，相对顺序完全一致；不允许新增、删除或重排其他步骤，任何步骤的 `inputs`/`outputs`/`comfyui.bindings` 端口 key 重复也会被拒绝。逐步骤允许字段：
   - `tela_video_parameters`：`capabilityConfig.code`；`outputs` 只允许删除 `rewrite_items`（其余输出逐字段相等）。
   - `h3_rewrite`：删除 `execution`、`inputs`、`outputs`、`promptTemplate`、`capabilityConfig` 的 `outputMode`/`retries`/`systemPrompt`/`promptTemplate`。
   - `normalized_prompt`：整步删除，禁止其他新增。
   - `tela_storyboard_video`：`inputs` 按指定集合替换（删除 `shots`，补 `prompt/size/frames/audio/seed`）。
   - `tela_reference_video` / `tela_first_last_video`：`inputs` 只允许删除 `shots` 并把 `prompt` 改绑到 `step.h3_rewrite.outputs.prompt`。
   - `step_mul09e0j_3`：只允许 `inputs[prompt]` 与 `bindings[prompt]` 的 `sourceRef` 改绑。
   - `workflow.outputs[key=normalized_prompt]`：只允许 `label` 与 `sourceRef`。
   - `workflow.inputs` 中 `prompt`/`shots` 的 `label`/`placeholder`，以及 `scene.description`。
   - 明确禁止：四路 `startCondition`/`role`/采样参数、`select_video_output`、`providerId`/`model`、`nodeId`/`property`/`workflowFile`、`workflow.outputs[result]`、共享预设、任意步骤增删重排、key/id 重复，以及任何无法解析的 `sourceRef`/`leftRef` 悬空引用。
   不做固定下标假设；其他步骤、共享预设、providerId 均不允许变化。仍须人工核对合法字段内的具体内容。工具不访问共享预设，不恢复老版本视频生成配置。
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
- **截断风险**：单次调用要覆盖全部镜头，长分镜可能被模型压缩、丢尾部或超出上下文；脚本不再有 16000 字符/逐镜校验兜底。
- **分镜时间线由模型换算**：`start_seconds` 换算错误会改变切点，脚本只保证提供的数值正确。
- **异常文本直达生成**：拒绝话术、JSON、代码围栏会原样成为视频提示词，失败要等到下游生成阶段甚至成片效果才暴露。
- 只有空文本被 `DirectLlmProvider` 直接阻断；其他任何非空文本都会消耗一次真实生成。

## 验证

```bash
bun run test:file -- scripts/video-prompt-text.test.mjs scripts/video-prompt-rollout.test.mjs
# 使用具备仓库依赖的现有 Python runtime：
<python> -B -m unittest scripts.test_video_prompt_text -v
bun run ci:local
```

Python 隔离测试使用真实 `WorkflowExecutor` 与受限 Bun code worker；LLM 与生成 provider 使用 fixture，校验两镜只调用一次 LLM、`h3_rewrite.outputs.prompt` 与 fixture 原文逐字相同、每类合法输入恰好触发一路生成、生成 provider 收到同一段提示词且 Tela 不再收到 `shots`、分镜 `frames=175`，以及非空异常文本不再被脚本阻断这一新契约。它不是模型质量证明，不接触生产服务/GPU。
