# 嵌套场景能力（`core.scene`）实施计划

## 范围

在工作流步骤中新增通用能力 `core.scene`（调用已发布场景），使任意场景可在单次步骤或 `for_each` 循环中直接复用其他已发布场景（例如「剧情分镜脚本与分镜图」直接复用「生图场景」`image_generation`）。

## 做法

1. **后端能力注册与契约**
   - 在 `backend/engine/contracts.py` 的 `CORE_CAPABILITY_IDS` 注册 `core.scene`。
   - 在 `backend/domains/ops/routes.py` 的 `_CAPABILITY_METADATA` 补齐 `core.scene` 能力目录元数据。
   - 配置字段：`sceneId`（必填，目标场景 ID）与 `version`（可选，留空或 `latest` 自动跟踪目标场景最新已发布版本，填写正整数时钉住该已发布版本）。

2. **父运行内联执行引擎**
   - 在 `backend/engine/providers/core.py` 新增 `SceneProvider`（`gpu_mode = "none"`, `external_receipt_required = False`）。
   - 在 `backend/engine/executor.py` 新增内联子工作流执行路径：
     - `core.scene` 步骤本身不持有 `general` 并发池名额，避免嵌套调用子步骤时死锁；子场景内部所有叶子步骤照常向同一 `ResourceScheduler` 申请 `gpu` / `general` 名额。
     - 共用父运行的 `run_id` 与归档目录实现媒体零拷贝，子步骤内部使用带父步骤与子项前缀的隔离 `step_id` 防止外部回执或本地标记冲突。
     - 运行期自动补齐子场景 `workflow.inputs` 的默认值，校验目标场景已发布、防循环嵌套（检测调用链环路）与最大嵌套深度上限（5 层）。
     - 完整支持子场景内的 `startCondition`、`fallback`（含 `stepId` 与 `capability`）、`for_each`、`core.llm`（含 `skillRef`）与多模态输入；执行结束后按子场景 `workflow.outputs` 映射结果回传父步骤。
   - 在 `backend/runtime/build.py` 将 `scene_svc` 与内联执行回调注入 `SceneProvider`。

3. **前端流程设计器与契约**
   - 在 `src/lib/contracts/capabilities.ts` 与 `src/lib/capabilities.test.ts` 注册 `core.scene`。
   - 新增 `src/components/SceneStepConfig.tsx`（选择目标子场景、选择「自动跟踪最新已发布版」或固定版本号、一键同步子场景输入/输出端口），接入 `src/features/FlowDesigner.tsx`。

4. **文档、升版与场景改造**
   - 运行 `bun run docs:ai` 同步 AI 契约文档；升级 `package.json` 版本号。
   - 将工作台草稿场景 `story_storyboard` 的生图步骤改造为通过 `core.scene` 复用 `image_generation`。

## 验证方式

- 新增 `scripts/test_backend_nested_scene.py` 覆盖：跟踪最新已发布版、钉住固定版本、默认值补齐、`for_each` 嵌套调用、子场景内 `startCondition`/`fallback`、未发布拒绝、循环嵌套拒绝、超深度拒绝、并发池无死锁。
- 更新 `scripts/test_backend_capability_catalog.py` 与 `src/lib/capabilities.test.ts`。
- 在 worktree 内运行 `bun run ci:local` 与 `bun run docs:structure:check`。

## 风险与边界

- 嵌套场景在单次运行开始时解析目标版本并内联执行，不创建独立子运行记录；生产热更新后才能在正式工作台实际运行 `core.scene` 步骤。
- 不支持嵌套未发布草稿，且在调用链上严格禁止环路与超过 5 层嵌套。
