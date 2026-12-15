# 视频描述逐镜整理为自然语言

本变更仅更新 AI视频生成场景配置，不改变通用 LLM 的默认 JSON 模式，不需要为了配置发布重启服务。模型逐镜返回带 H3 必需章节的自然语言正文，程序保管原始顺序和秒数；正文不再经过 `JSON.parse(reply)`，不使用分隔符拆分多镜。

## 文件与边界

- `scripts/video-prompt-text.mjs`：纯快照变换与可序列化校验函数。
- `examples/scenes/video-prompt-source.json`：脱敏配置来源（现行 v14；移除 providerId 和共享预设内容，保留 v13 重写链）。
- `examples/scenes/video-prompt-text.json`：同源变换后的公开配置样例，**不包含私有 provider 绑定**。不可拿样例覆盖整个生产场景；实际工具变换当前草稿并保留绑定与其他步骤。
- `scripts/video-prompt-rollout.mjs`：默认只读 dry-run。输出仅变更路径、revision 与发布回执摘要，不输出完整草稿或凭据。

Python runtime 支持 `execution.mode=for_each`、`sourceRef`、`itemConcurrency:1`。LLM 输入绑定整个 `item`，模板读取 `input.item.request`；原生数组来自参数步骤，聚合取 `step.h3_rewrite.outputs.items`。不是 `core.for_each` capability，不使用编辑器 `iteration.item`。串行 provider 调用失败会终止任务；文本格式拒绝在后续代码校验时发现，此前已完成的其他 LLM 调用不能撤回，但不会进入视频生成步骤。

校验要求镜头正文的 `<d>` 对白序列始终与源 `<d>` 序列严格相等（包括零对白、相同对白的重复次数和顺序）；引号文字独立保留，不允许将引号文字升级为对白，也不允许对白出现在正文以外。校验还保留精确素材类型与范围、正文素材使用、首尾帧程序对齐、单镜/时间码/16000 字符限制，并拒绝空白、拒绝、JSON/代码围栏及字幕/caption/captions 请求。音乐许可采取保守的显式请求识别（如播放/添加/use/play）；无许可时，音乐字段须为 None，镜头正文和 soundscape 的非对白/引号部分也检查 music/soundtrack/score/音乐/配乐/伴奏等词。对白和引号中的音乐词既不授予许可，也不会单独触发音乐拒绝。隐含音乐意图可能被拒绝，未列出的音乐表达可能漏检；这不是完整语义识别，也不声称机械校验能证明所有自然语言语义保真。

快照变换在修改前拒绝三个相关步骤的任何自有 legacy `config` 字段（包括空值），避免 runtime 优先执行旧配置；rewrite 的 capabilityConfig.promptTemplate 与顶层模板同步，避免旧模板遮蔽。公开来源的相关步骤均无 legacy config。

## 主代理上线步骤（本实现不执行）

先完成独立 review、合并和所需验证；本次没有真实 LLM、GPU 或浏览器生成验收。

1. 使用已配置 `ZANE_ADMIN_TOKEN`，只读读取目标场景当前 revision 与最新发布版本。交接原状态是 1956/v13；实施期间已出现 1957/v14，不能沿用旧 revision。先比对并发变更，只允许本次重写链和 UI 文案的差异。保存旧发布 ID、当前 revision/hash 与受保护备份；不要把私有草稿提交到仓库。
2. Dry-run（下面 revision 仅示例，必须替换为刚读取值）：

   ```bash
   bun scripts/video-prompt-rollout.mjs --scene-id scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979 --expected-revision 1957
   ```

3. 工具在 dry-run 和 apply 中均强制验证 `changedPaths` 白名单，越界直接 throw，不会 PATCH：只允许 `scene.description`、prompt 输入的 label/placeholder，以及按 step id 定位的 `tela_video_parameters`（capabilityConfig.code、outputs）、`h3_rewrite`（execution、inputs、outputs、promptTemplate、capabilityConfig 的 outputMode/retries/systemPrompt/promptTemplate）、`normalized_prompt`（inputs、capabilityConfig.code）。不使用固定数组下标；其他步骤、共享预设、providerId 均不允许变化。仍须人工核对合法字段内的具体内容。工具不访问共享预设，不恢复老版本视频生成配置。
4. 显式更新草稿但不发布：相同命令加 `--apply`。PATCH 使用完整当前 scene/workflow 与 CAS revision；任何 HTTP 409/回执不符都停止，绝不自动重试。写后未发布的草稿会保留，需要人工决定回退或继续。
5. 若审核后需要一步更新并发布：预先生成并保存一个**全新 UUID** publicationId，原 dry-run 命令加 `--apply --publish --publication-id <新UUID>`。发布 POST 使用 PATCH 回执的新 revision；旧 publicationId 会先命中服务端幂等分支，不能复用。该模式是两个非原子请求，发布失败不撤回已更新草稿。工具核对 created/ID/快照正文，失败立即停。
6. 单独发布已审核草稿时，使用真实 HTTP `POST /api/v1/scenes/{id}/publish`，body `{revision:<当前已审核revision>,publicationId:<新UUID>}`；没有 `validate_scene_draft` 注册路由。再次 GET 最新发布版并核对配置、version、publicationId、draftMatchesPublished 和共享预设差异。发布不会执行真实生成。

回滚应基于保存的旧快照、当前 CAS revision 重新决策并发布新唯一 ID，不能覆盖并发修改，也不能删除既有不可变版本。真实生成效果验收由主代理另行授权安排。

## 验证

```bash
bun run test:file -- scripts/video-prompt-text.test.mjs scripts/video-prompt-rollout.test.mjs
# 使用具备仓库依赖的现有 Python runtime：
<python> -B -m unittest scripts.test_video_prompt_text -v
bun run ci:local
```

Python 隔离测试使用真实 WorkflowExecutor 和受限 Bun JS worker；LLM 网络边界使用 fixture，不是模型质量证明，不接触生产服务/GPU。
