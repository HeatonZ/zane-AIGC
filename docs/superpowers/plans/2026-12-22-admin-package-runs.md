# 管理端运行记录支持场景包自注册子菜单与数据投影（方案 A）

## 范围与解耦原则

管理端与场景包严格解耦：
- 管理端只提供「运行记录」子菜单注册插槽与通用列表/详情渲染壳，不包含任何具体场景包的业务字段或文案。
- 场景包在自己的 `package.json`（`zaneScenePackage.adminRuns`）中自主声明是否注册到管理端「运行记录」子菜单，并在入口代码（`adminRuns.presentRun` / `presentRuns`）中输出标准化的运行视图投影数据。
- 未实现自定义投影钩子的包由宿主提供通用默认投影兜底。

## 实现步骤

1. **后端运行查询增强**：`RunStore.list_runs`、`RunService.list_runs`、`GET /api/v1/runs` 支持可选 `packageRunId` 过滤，用于按场景包任务反查关联的底层子场景运行。
2. **Bun Worker 投影钩子**：`backend/js_worker/runner.mjs` 新增 `present_admin_runs` 方法，一次性加载包入口并调用 `instance.adminRuns.presentRuns` / `presentRun`。
3. **场景包管理端运行契约**：`CodePackageSummary` 透出 `adminRuns` 注册声明；新增 `GET /api/v1/code-packages/{package_id}/admin-runs` 与 `GET /api/v1/code-packages/{package_id}/admin-runs/{package_run_id}`，返回标准化视图模型及关联 `childRuns`。
4. **短剧工坊场景包自注册**：`scene-packages/drama_studio/package.json` 声明 `adminRuns`，`scene-packages/drama_studio/lib/adminRuns.mjs` 实现短剧工坊自己的任务视图投影并由 `index.mjs` 导出。
5. **管理端通用子菜单与视图**：`Sidebar.tsx` 在「运行记录」下动态渲染已注册 `adminRuns` 的场景包子菜单；新增通用 `PackageRuns.tsx` 渲染标准视图、关联子运行跳转与取消操作；`PackageManagement.tsx` 的「查看运行记录」按钮优先跳转到已注册的场景包运行记录子菜单。
6. **契约与测试**：运行 `bun run docs:ai` 更新契约，补充 Python 与 Bun 单测，升级版本号并运行 `bun run ci:local`。

## 风险与兜底

- 场景包投影钩子若抛错或超时，宿主记录告警并降级为通用默认投影，不影响管理员查看原始运行记录、入参、日志与取消任务。
