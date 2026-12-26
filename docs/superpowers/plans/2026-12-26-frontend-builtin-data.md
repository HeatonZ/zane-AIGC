# 前端内置场景/流程数据与 `examples/` 解耦计划

日期：2026-12-26
基线：`origin/main` = `a948167747feb0ef179f2cdb9bd4c59daf3dca5d`（v0.15.25）

## 范围与问题

架构评审 P1：前端生产代码 `src/data/scenes.ts`（3 处）与 `src/data/workflows.ts`（4 处）直接从 `examples/scenes/*.json` 导入包定义。目标是在**导出值完全不变（deep-equal）**的前提下，让生产 `src/` 不再 import `examples/` 下任何文件。

## 只读调查结论

- 全 `src/`（162 个 TS/TSX/JS/JSX/MJS 文件）AST 扫描 `ImportDeclaration`、`ExportDeclaration`、动态 `import()`、`require()`：指向 `examples/` 的 import 共 7 处，仅在 `src/data/scenes.ts`（`commerce-ai`、`basic-image-layout`、`commerce-pack` 的 `.scene`）与 `src/data/workflows.ts`（上述 3 个加 `image-to-image-qwen21` 的 `.workflow`）。
- `src/data/workflows.js`：`git ls-files src/data` 只有 `scenes.ts`、`workflows.ts`；`workflows.js` 未被 Git 跟踪，被 `.gitignore` 第 4 行 `data/` 忽略，mtime 为 2026-10-16，且内容（如 `text_to_image` 只有单步 `generate`）落后于当前 `workflows.ts`（4 步含条件分支），属历史 `tsc` 本地编译残留。它不在新 worktree 中，本次不修改、不删除。
- `.gitignore` 的 `data/` 会忽略任何名为 `data` 的目录；因此新建副本和测试**不能**放在 `src/data/builtin/` 或 `src/data/*.test.ts`（会被忽略），改放未被忽略的 `src/builtin/scenes/` 与 `src/builtinScenes.test.ts`。
- `defaultScenes` / `defaultWorkflows` / `cloneDefaultWorkflows` 在 `origin/main` 仅有定义处，无业务调用点（`App.tsx` 用的是 `getScene`、`createSceneWorkflow`）。按非目标要求保留导出、不改任何逻辑。
- `examples/scenes/` 原文件不删、不改；4 个原 JSON 字节复制到 `src/builtin/scenes/`（保持独立可导入，不让 `examples/` 反向 import `src/`）。

## `examples/scenes` 引用方（`git grep -E 'examples/scenes' origin/main` 共 57 行）

按顶层目录行数：`src/` 7 行、`scripts/` 4 行、`backend/` 3 行、`docs/` 43 行；`examples/` 与 `scene-packages/` 为 0 行。

- `src/`：上述 2 个文件共 7 处 import（本次全部改到 `src/builtin/scenes/`）。
- `scripts/`（未改、保持可用，引用的都不是本次复制的 4 个文件）：
  - `scripts/test_video_prompt_text.py:97`（`video-prompt-text.json`）
  - `scripts/video-prompt-rollout.test.mjs:6`（`video-prompt-source.json`）
  - `scripts/video-prompt-text.test.mjs:11-12`（`video-prompt-source.json`、`video-prompt-text.json`）
- `backend/`（未改、保持可用，3 行均在契约指南 Markdown 里）：
  - `backend/contracts/guide/operator.md:102`：`examples/scenes/image-to-image-qwen21.json`（本次涉及的 4 个文件之一，且明确写「不能让浏览器回填默认场景」）；`backend/contracts/guide/operator-changelog.md:268` 与 `operator.md:105` 引用的是 `long-text-context-video.json`、`long-text-to-video.json`。
- `docs/`（43 行，未改；含 `docs/ai-operator.md:102` 由 `backend/contracts/guide/operator.md` 生成的同步文本，以及 `docs/guides/`、`docs/design/`、`docs/archive/`、`docs/superpowers/` 的说明与链接）。其中本次 4 个文件的精确 `examples/scenes/...` 文档引用：
  - `commerce-ai.json`：`docs/design/capabilities-and-reruns.md:12`、`docs/guides/commerce-ai.md:44`（另有一条归档链接文件名 `10-commerce-ai.json` 只是后缀相同，非本文件）。
  - `basic-image-layout.json`：`docs/design/capabilities-and-reruns.md:12`（正斜杠）与 `docs/archive/backend-basic-first-2026-10-02.md:94`（反斜杠路径）。
  - `commerce-pack.json`：`docs/design/capabilities-and-reruns.md:12`、`docs/guides/commerce-pack.md:13`、`docs/archive/2026-12-12-commercial-client-design-history.md:64`。
  - `image-to-image-qwen21.json`：`docs/guides/qwen-image-editing.md:30`、`docs/ai-operator.md:102`（生成自 `backend/contracts/guide/operator.md:102`）。
- 以上 `examples/`、`scripts/`、`backend/`、`docs/` 文件本次一律不改动，内容 SHA-256 不变；后端/脚本/文档消费方继续从 `examples/scenes/` 读取原文件。

## 修改前基线（规范化 JSON：递归排序对象 key 后 `JSON.stringify`，UTF-8 SHA-256）

- `defaultScenes` SHA-256：`cfac2462adf96393ad42cb278afa12838e1d3b98432166b39e893b255f2f433c`（7 项，ID 顺序：`commerce_ai`, `text_to_image`, `image_to_image`, `comic`, `commerce`, `basic_image_layout`, `commerce_pack`）。
- `defaultWorkflows` SHA-256：`3f1b8a1a83a2ba6e7ed859c6a122ad315cbb50913001bea1dd5515fac9d92e9e`（键：`commerce_ai`, `basic_image_layout`, `commerce_pack`, `comic`, `commerce`, `text_to_image`, `image_to_image`）。
- 合并对象 `{ defaultScenes, defaultWorkflows }` SHA-256：`3a36b2bc114029e094467dc8bae4e58bdf8a711662c7326f60dae90a2dfe4b24`。

## 做法

1. 字节复制 4 个 JSON 到 `src/builtin/scenes/`（同名文件），`scenes.ts` / `workflows.ts` 的相对 import 改为 `../builtin/scenes/<name>.json`，其余代码一行不动。
2. 新增 `src/builtinScenes.test.ts`（`bun:test` + `node:fs` + `node:path` + `node:crypto` + `typescript` compiler API）：
   - AST 解析全部 `src/` 下源文件（含 `scenes.ts`、`workflows.ts`）的 `ImportDeclaration` / `ExportDeclaration` / 动态 `import()` / `require()`，断言解析后的路径都位于仓库 `src/` 内、无任何指向 `examples/` 的模块说明符（相对路径按 POSIX 规范化后落在 `src/` 内）。
   - 断言 `defaultScenes`、`defaultWorkflows` 与上述修改前 SHA-256 常量完全一致，并断言场景数量、ID/标题顺序、每个 workflow 的 step 数与 step id 列表与基线一致。
   - 断言 `scenes.ts` / `workflows.ts` 中来自内置 JSON 的 `.scene` / `.workflow` 分别 deep-equal 对应 `src/builtin/scenes/*.json` 导入值（并对 4 个内置 JSON 的 `scene.id` / `workflow.sceneId` 做锚点断言，防止改错文件仍凑对）。
3. 变异验证至少 3 组（每次备份原字节、改后跑测试确认失败、再按备份恢复并核对 SHA-256）：
   - M1：把 `scenes.ts` 或 `workflows.ts` 一个 import 指回 `../../examples/scenes/...`（AST 门禁应红）。
   - M2：改 `src/builtin/scenes/commerce-ai.json` 的 `scene.title` 或 `workflow.steps[0].id`（固定 hash / 结构断言应红）。
   - M3：从 `defaultScenes` 删掉一项（数量/ID/hash 断言应红）。

## 验证与风险

- 门禁：红测先行 → 实现 → 定向测试 → 3 组变异 → 完整 `bun run ci:local`（含升版后一次）→ 独立评审精确 head APPROVE → Draft 转 Ready → squash 合并（`package.json` patch +1，只改 `package.json`）。
- 环境注意：跑 `ci:local` 显式设 `ZANE_PYTHON=F:/code/zane-drama/.local/venv/Scripts/python.exe`、`PYTHONPATH=.`，并临时移开主 `node_modules/.bin/tsc.exe`（trap 兜底恢复，核对 15872 字节与 sha256 `0ddb4907…`），避免 tsbuildinfo EPERM。
- 风险：极低。仅换 7 个 import 来源为字节相同副本；不改业务逻辑、本地存储、API、migration、`examples/` 文件或契约 pin `1.7.31`。
