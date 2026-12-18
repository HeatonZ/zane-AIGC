# 移除管理后台「场景包审核台」入口

## 范围
- 前端：删除 `src/features/AdminSceneReview.tsx`，从 `src/types.ts`、`src/App.tsx`、`src/components/Sidebar.tsx` 移除 `sceneReview` 页面类型、侧边栏导航、命令面板项与路由渲染。
- 后端：从 `backend/domains/packages/routes.py` 和 `backend/domains/packages/models.py` 移除 `/api/v1/admin/scene-review/access`（GET/POST）及 `SceneReviewAccessResponse`。
- 契约与版本：运行 `bun run docs:ai` 重新生成 AI 契约文档；升级 `package.json` 版本号至 `0.3.9`。
- 不在范围：保留用户端 `PackageReviewWorkbench` 与 `/api/v1/self/packages/{package_id}/workbench*` 宿主审查工作台能力。

## 做法
1. 清理前端导航入口与 `AdminSceneReview` 组件，管理员直接通过独立用户端测试场景包。
2. 移除后端不再使用的 `get_scene_review_access` / `post_scene_review_access` 契约与响应模型。
3. 重新导出 `docs/ai-*` 契约文件，确保契约漂移校验通过。

## 验证方式
- 运行 `bun run docs:ai` 重新生成契约。
- 运行 `bun run ci:local`（`typecheck | lint | docs:ai:check | docs:structure:check | test:python` + Bun 单测）确认全部通过。

## 风险
- 外部或历史脚本若调用 `/api/v1/admin/scene-review/access` 或 `get_scene_review_access` MCP 工具将收到 404/未定义；该接口仅服务于已移除的管理端审核台入口，无其他业务依赖。
