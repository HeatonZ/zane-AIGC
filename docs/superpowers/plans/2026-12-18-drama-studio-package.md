# 短剧场景包代码子工程升级（`drama_episode` → `drama_studio`）

## 范围

将现有 `scene-packages/drama_episode/` 原地升级重构为模块化纯 ESM（Bun + `.mjs`）独立代码子工程 `scene-packages/drama_studio/`，接入工作台全部短剧上下游已发布场景，并同步更新后端包运行时与单测。

## 做法

1. **短剧代码子工程（`scene-packages/drama_studio/`）**
   - `package.json`：声明 `drama_studio`（v3.0.0），绑定 8 个工作台场景执行器（`topic`、`story`、`adapt`、`plan`、`visual_assets`、`storyboard`、`video`、`postproc`，保留 `write` 指向 `AI视频生成` 以兼容旧调用约定），配置输入契约、计费项与 `workspace` 展示布局。
   - `lib/state.mjs`：封装 `framework.store` 乐观锁读写（409 CAS 重试）与分片账本（轻量总览 `episode-state` + 剧集分片 `series:<key>` + 单集分片 `episode:<key>`），支持跨集资产继承与每段 20 条 `takes` 裁剪。
   - `lib/sdk.mjs`：封装 `framework.scenes.run`、`framework.assets.save`、`framework.localExport.writePlan` 与统一产物提取/报错。
   - `lib/actions/`：按制片阶段拆分 `ideate.mjs`（选题/故事/长文拆集）、`episode.mjs`（建集）、`plan.mjs`（短视频策划）、`assets.mjs`（定妆并落资产库）、`storyboard.mjs`（分镜并自动派生分段列表）、`produce.mjs`（逐段出片、选片、可选超分）、`assemble.mjs`（本地无损整集拼片）。
   - `index.mjs`：极薄动作路由器，兼容原有 `create_episode` / `run_segment` / `select_take` / `rebuild_episode` 动作。
   - `test/mock-framework.mjs` 与 `test/drama-studio.test.mjs`：内置 Mock SDK 离线全链路单测（`bun test`）。
   - 移除旧 `scene-packages/drama_episode/`（历史版本已归档于 `scene-packages/legacy/drama_episode/`）。

2. **后端与集成测试适配**
   - `backend/domains/packages/service.py`：`_USER_STATE_PACKAGES` 加入 `"drama_studio"`（保留 `"drama_episode"` 历史兼容）。
   - `backend/domains/packages/runtime.py`：`write_export` / `_compose_episode` / `read_export` 支持 `drama_studio`（保留 `drama_episode` 历史兼容），导出 URL 按 `execution.package_id` 动态拼接。
   - `scripts/test_backend_scene_packages.py`：更新为测试 `drama_studio`（含向后兼容动作与新阶段流程）。
   - 升级 `package.json` 产品版本号 `0.3.3` → `0.3.4`。

## 验证方式

- `bun test scene-packages/drama_studio/test/drama-studio.test.mjs`（离线 Mock SDK 全链路单测）
- `bun run ci:local`（`typecheck | lint | docs:ai:check | docs:structure:check | test:python` + Bun 单测）

## 风险与边界

- 仅修改仓库代码与单测，不修改生产库或重启正式工作台。
- 若远端 SSH 不可达，先在独立 worktree 的 `feat/drama-studio` 分支完成实现与全部本地验证，再按权限情况推送或交由用户推送创建 PR。
