# 合并 AI 视频生成场景

## 意图

把用户面对的「AI视频生成」与「AI参考生视频」合成一个「AI视频生成」入口，减少入口重复，同时保留各类素材生成能力。选择现有「AI参考生视频」场景 `scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979` 为骨架；旧「AI视频生成」场景 `scene_8ea4173e-d278-4703-9bec-418498ace6ee` 在新场景验证、发布并完成授权迁移后删除。

## 目标、非目标与约束

- 单一场景支持文生视频、首帧/尾帧、参考图、参考视频、参考音频和多参考音频生成。
- 沿用现有 Tela FL2VA、Tela Ref2VA 与 ComfyUI 多音频实现，不改底层执行器或生成模型配置。
- 旧场景历史运行和素材记录保留；删除它会移除其草稿和场景版本，尤其不保留旧场景未发布草稿。按当前授权规则，将用户授权从旧场景迁走后，用户仍可见自己的运行记录，但旧场景运行的媒体读取会因场景授权撤销而返回 403；不额外扩展历史媒体授权。
- 本次范围是两个工作流场景及其场景级用户授权，不合并独立的服务包目录项。生产删除前只读审计服务包草稿是否引用旧场景 ID；若存在依赖，暂停删除并单独确定包迁移，不静默改包。已发布服务包快照不因场景删除而重写。
- 不自动执行真实生成；不在设计获批前改产品代码、权威场景草稿、已发布场景或授权。发布/删除生产场景另需授权并走正常工作台流程。
- 不合并长文视频等其他业务，也不把两种 Tela 角色混用在一次请求中。

## 考虑过的方案

1. **以参考生视频为骨架并合并能力（采用）**：沿用其输入预设、参考素材、ComfyUI 多音频分支和结果收敛步骤，加入 FL2VA 首尾帧路线，再更名并删除旧场景。保留现有参考场景行为，只有一套后续可维护的用户入口。
2. 以旧「AI视频生成」为骨架：需重新迁入参考图/视频/音频、ComfyUI 工作流、输入预设和对应约束，迁移面更大，也会丢弃参考场景当前的工作流身份与配置，不如方案 1 稳妥。
3. 保留两个场景但在入口上包装成一个：实现较少，但底层仍有两份场景、授权和发布生命周期，继续造成行为分叉，不满足“合成一个”。

选择方案 1，是因为参考场景已经有 Tela Ref2VA 与多音频 ComfyUI 分流；只需增加对 FL2VA 的显式分流，并由同一输出步骤汇总结果。

## 合并后的输入与路由

保留参考场景 `workflow.inputs` 的提示词、时长、像素、画幅、参考图、参考视频和参考音频选项/共享预设；将参考图改为可选，以允许纯文生、首尾帧路线。沿用参考场景现有 mp 默认值、ratio 选项/必填语义及 time 3–30 秒约束。增加可选 `first_frame` 与 `last_frame`（image_list），每个最多一张，避免 Tela 只取首张而静默忽略其余上传项。提示词继续使用现有 H3 完整提示词直投说明。

保留 `tela_video_parameters`，扩展它统计 `audio_count`、`video_count`、`reference_count`（参考图数 + 参考视频数 + 参考音频数）和 `frame_count`（首帧/尾帧合计），并继续计算 size/frames。统一在该步骤校验互斥/上限：

- 首帧或尾帧与任何参考图、参考视频、参考音频不可同时使用；报清楚的输入错误，不允许依赖 Tela 执行器报角色不匹配。
- 参考视频最多一段；多于一段时报错。
- 两条及以上参考音频仍走 ComfyUI，且不能同时带参考视频；沿用当前检查。
- 参考图、视频或音频属于 Ref2VA 模式；其中两条及以上参考音频由 ComfyUI 分支处理，其他组合由 Tela Ref2VA 处理。
- 所有参考媒体都为空（不论是否提供首尾帧）时走 Tela FL2VA：没有帧即文生，有帧即首帧/尾帧生成。

步骤条件按 `tela_video_parameters` 输出门控，避免在多个列表上重复维护条件：

- 新增 `tela_first_last_video`（`core.tela`, `role: fl2va`），`reference_count == 0` 时启动；输入绑定 prompt/size/frames 及 `input.first_frame`、`input.last_frame`。
- 现有 `tela_reference_video`（`role: ref2va`）改为 `reference_count > 0 AND audio_count <= 1` 时启动，保留 references/guide/audio_reference 绑定。
- 现有 ComfyUI 多音频步骤仍以 `audio_count > 1` 启动，保留现有 `Zane/video_双采.json` 及 bindings；既有互斥校验确保不会与参考视频同用。
- `select_video_output` 汇总 FL2VA、Ref2VA 和 ComfyUI 的结果，各分支未启动时依靠空值处理，最终只暴露一个 `result`。

继续使用各角色现有采样配置、LoRA 选择、referenceMegapixels 与量化设置；不因合并而改变服务端 Tela 角色配置。**实施者需在临时工作台验证** `startCondition` 对数值输出和未启动步骤的空输出行为，以及 input media 计数是否按归档列表一致计算；若实现细节不成立，应在不改变上述路由语义的前提下调整配置表达。

## 场景迁移与删除顺序

1. 在临时项目/端口/数据上构造并验证合并工作流、输入校验、三路路由、统一结果输出、HTTP/MCP 草稿操作与文档兼容性；不连接生产生成服务或执行真实生成。
2. 获得单独的生产操作授权后，按 `docs/guides/ai-handover.md` 核验工作台进程身份、空闲任务和备份。只经正常工作台接口读取/写入；先核对幸存场景当前草稿相对已发布版本的差异，不覆盖已有未发布编辑。
3. 以当前 revision 更新幸存场景草稿、validate；确认草稿差异和发布快照，再显式发布。将发布成功和用户入口验证作为旧场景删除的前置条件。
4. 只读审计服务包草稿是否引用旧场景 ID；若有依赖，暂停场景删除并另行确定包迁移，已发布包快照不在本次改写。只读列出所有仍获旧场景授权的用户；按用户当前 revision 调整 `sceneIds`，移除旧场景 ID、添加幸存场景 ID，并保留其他授权。这样用户可见合并后的场景入口；不更改 `packageIds`。核验无悬空场景授权、包草稿无未处理依赖后，使用当前场景 revision 调用 `DELETE /api/v1/scenes/:sceneId` 删除旧场景。
5. 删除回执应确认 runs/assets preserved。历史运行记录保留，但旧场景 ID 的用户授权撤销后，直接运行历史媒体按现有 `authorizeRunMedia` 规则不再可读；不额外扩展历史媒体授权。旧场景未发布草稿及其已保留场景版本会随删除清除；不尝试迁移或恢复它们。若新场景发布、授权调整或删除任一步出现 revision 冲突，重新读取并人工核对，不盲目重试。

## 代码、文档与测试影响面

- 场景样例/兼容：更新 `examples/scenes/reference-to-video-repaired.json` 为合并后的场景契约；检查是否还需保留纯文生样例及其消费者。更新 `server/domain/sceneReferenceImageNumbering.ts` 的场景标题常量、对应测试和 `scripts/fix-scene-image-numbering.mjs` 的标题断言，确保编号补丁仍匹配幸存场景。
- 生产运维脚本：修订 `scripts/audit-production.mjs` 中依赖“参考生视频”标题的 ComfyUI 语义检查，使其按幸存场景 ID 或新标题识别；审视 `scripts/e2e-production-real.mjs`、`scripts/repair-production-videos.mjs` 与测试、`scripts/migrate-video-dual-sampling.mjs` 中两个旧 ID/标题的目标列表，避免删除后脚本继续假定两个视频场景存在。真实 E2E/修复/迁移仍不得未经授权运行。
- AI 操作文档：修改 `server/ai/guide.ts` 中场景名称、Tela 路由和场景配置描述，并运行 `npm run docs:ai` 更新生成的 `docs/ai-operator.md`；相应更新 `docs/guides/video-dual-sampling.md`、`docs/archive/tela-provider-evidence.md` 中面向现状的场景/统计表述。
- 测试：增加合并工作流契约断言，覆盖空参考媒体的 FL2VA 文生和首尾帧、参考媒体 Ref2VA、多音频 ComfyUI、帧与参考素材冲突、参考视频与多音频冲突、单一最终输出；调整涉及场景身份/数量/标题的测试。执行 `docs/design/ai-development.md` 所要求的 HTTP/MCP 与 AI 操作验证，以及受影响兼容测试。

## 留给实施者

先写实施计划，再改配置/代码；保留工作区已有未提交改动。所有开发验证使用临时端口、项目和数据。设计批准只代表可进入计划与实现阶段，不代表生产草稿写入、场景发布、旧场景删除或真实业务生成授权。