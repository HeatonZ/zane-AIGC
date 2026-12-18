# 短剧工坊全流程实测问题修复计划

## 范围

修复短剧工坊（`drama_studio` v3.0.0）真实全链路联调中暴露的 6 项阻断与数据断链问题：

1. **后端场景包运行时（`backend/domains/packages/runtime.py`）**
   - `_outputs()`：支持透传 `json`/`object`/`array` 及非媒体结构化输出（修复 `topics_json`、`plan_json`、`assets`、`boards` 丢失）；展开嵌套生图场景的 `items[].<media>` 批量产物并去重（修复定妆图与分镜图漏传、分镜无法自动派生分段队列）。
   - `save_asset()`：放开 `drama_studio` / `drama_episode` 调用权限，并支持按 `outputKey` 精确或兜底定位已归档图片。
   - `run_scene()` / `_resolve_media_input()`：在固定版本 `{ assetId, assetVersion }` 之外，允许同用户同包已归档媒体 URL（经 `_source_run` 与 `_archive_file` 严格鉴权后规范化为 `/api/v1/runs/<runId>/media/<file>`），打通 `upscale_segment` 与分镜参考图透传。
   - `_compose_episode()`：对单段视频路径去重，防止重复拼接。

2. **视频后处理进程执行器（`backend/engine/providers/video_postproc.py`）**
   - `run_process()`：在 Windows `SelectorEventLoop` 下捕获 `asyncio.create_subprocess_exec` 的 `NotImplementedError`，降级为线程内 `subprocess.Popen` 执行，同时保留超时、取消与进程回收语义（修复 `assemble_episode` 报 `HOST_CALLBACK_FAILED`）。
   - 本地归档视频 URL 匹配同步兼容 `/api/v1/self/runs/<runId>/media/<file>`。

3. **短剧工坊场景包（`scene-packages/drama_studio/`）**
   - `lib/sdk.mjs`：`extractByType` 去重；`extractOutput` 取最后一个匹配项（下游步骤优先）；`saveMediaAsset` 支持透传 `mediaIndex`。
   - `lib/actions/plan.mjs`、`assets.mjs`、`storyboard.mjs`：兜底读取 `epBefore.idea` 与 `inherited.genre`；`assets.mjs` 入库时传入 `mediaIndex`。
   - `lib/actions/produce.mjs`：分段视频 URL 去重，过滤 `script` 中的内部技能文档与原始参数 JSON。

4. **测试与版本**
   - 在 `scripts/test_backend_scene_packages.py` 与 `scene-packages/drama_studio/test/drama-studio.test.mjs` 补充对应回归单测。
   - 升级 `package.json` 版本 `0.3.15` → `0.3.16`。

## 验证方式

- `bun test scene-packages/drama_studio/test/drama-studio.test.mjs`
- `ZANE_PYTHON=... bun run ci:local`
- 合并后对本地运行中的短剧工坊再做关键环节实测验证（及修复线上 `short_video_design` 场景字段映射）。

## 风险与边界

- `_resolve_media_input` 仅接受经 `_source_run` + `_archive_file` 校验通过的本人同包归档 URL，保持跨用户、跨包隔离边界不变。
- 不修改数据库表结构或对外 HTTP 契约。
