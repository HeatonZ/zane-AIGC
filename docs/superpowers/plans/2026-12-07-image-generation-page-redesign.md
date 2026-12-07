# 生图场景包页面重设计 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 将用户端「生图」工作台实现为已确认的 B4 深空控制台：左侧只输入描述/参考图，中间展示结果，右侧展示含进行中任务的历史，并通过选中任务后的结果操作复用输入。

**Architecture:** 在现有 `layout=workspace` 骨架上增加可配置的历史侧栏布局与深色主题，不新增运行协议。`UserPortal` 继续负责任务列表、选中任务、结果轮询和 `reusableInputs` 复用；`ServiceWorkspace` 负责三栏布局和通用展示；生图包的 `presentation` 关闭快捷风格入口并选择侧栏布局。

**Tech Stack:** React 18 + TypeScript, Vite, CSS, Node `node:test`, 现有 `accessApi` 与包运行接口。

**Spec:** `docs/superpowers/specs/2026-12-07-image-generation-page-redesign-design.md`

## Global Constraints

- 保留用户未提交的改动；不提交、不推送、不发布、不部署，也不提交真实生图任务。
- 不修改生图执行步骤、供应商路由、提示词处理、计费规则或服务端运行状态协议。
- 左侧只保留描述与参考图；不展示风格选择；用户可见文案不出现 GPT 或模型厂商名称。
- 历史必须包含 queued/running/waiting_confirm、completed、failed/cancelled；进行中任务显示可理解的状态与进度。
- 复用输入必须调用现有 `applyRunInputs(packageRunId)` 和 `reusableInputs`，只回填并预估，不直接提交、不扣费。
- 通用工作台的默认底部历史布局和普通 workspace 包必须继续可用；侧栏布局由 presentation 配置开启。

## Review Focus

- 切换到另一个服务后不能显示上一个服务的历史或结果；测试历史按 `activePackage.packageId` 过滤并在打开服务时清空选中运行。
- 选中 queued/running/waiting_confirm 任务后必须继续轮询，状态和进度变化可回写；测试移除仅依赖“刚刚提交”的轮询门槛。
- 运行输入包含当前发布版已删除字段或媒体时，套用仍需走 `reusableInputs`，保留提示并只回填可复用字段；复用不能创建运行。
- 历史没有结果媒体、历史接口失败或结果仍在生成时，必须显示状态占位，不把任务误报为已完成；测试失败/进行中历史行的占位分支。
- 窄屏不能让历史入口消失；测试侧栏在响应式布局中变为可滚动区，并让快捷复用入口在无悬停设备上可用。

---

### Task 1: 扩展 workspace presentation 契约并配置生图包

**Files:**
- Modify: `server/domain/packageContracts.ts:79-96, 170-210`
- Test: `server/domain/packagePresentation.test.ts`
- Modify: `F:/project/zane/scene-packages/ai_image/package.json`（本机工作台加载的代码包源文件，非本 Git 仓库文件）

**Interfaces:**
- Produces `PackagePresentation.workspace.historyPlacement?: "bottom" | "rail"`。
- Produces `PackagePresentation.workspace.historyTitle?: string`。
- Produces `PackagePresentation.workspace.showQuickStarts?: boolean`。
- Existing consumers omit these fields and retain current behavior: bottom history and quick starts enabled.

- [x] **Step 1: 写失败测试，锁定新 workspace 字段的校验与默认兼容**

在 `server/domain/packagePresentation.test.ts` 增加测试：

```ts
test("workspace 支持历史侧栏与关闭快捷入口，并拒绝非法布局", () => {
  const parsed = validatePresentation({
    layout: "workspace",
    workspace: {
      historyPlacement: "rail",
      historyTitle: "任务历史",
      showQuickStarts: false,
    },
  });
  assert.equal(parsed?.workspace?.historyPlacement, "rail");
  assert.equal(parsed?.workspace?.historyTitle, "任务历史");
  assert.equal(parsed?.workspace?.showQuickStarts, false);
  assert.throws(() => validatePresentation({ workspace: { historyPlacement: "drawer" } }), /historyPlacement/);
});
```

另加兼容断言：未提供新字段的 workspace 结果中这些字段为 `undefined`，既有 `history` 行为不变。

- [x] **Step 2: 运行测试确认契约尚未支持新字段**

Run: `npm run test:file -- server/domain/packagePresentation.test.ts`

Expected: FAIL，解析结果没有 `historyPlacement/historyTitle/showQuickStarts` 或非法值未被拒绝。

- [x] **Step 3: 在 `packageContracts.ts` 增加严格字段解析**

在 workspace 类型中加入上述三个可选字段；在 `validatePresentation` 中：

- `historyPlacement` 只接受 `bottom` 或 `rail`，非法值抛 `INVALID_PACKAGE_PRESENTATION`。
- `historyTitle` 复用现有 `text` helper，最大长度 40。
- `showQuickStarts` 只接受 boolean。
- 只把通过校验的字段写入返回对象，保持旧包输出形状稳定。

- [x] **Step 4: 更新本机 `ai_image` 包 presentation**

只改 `F:/project/zane/scene-packages/ai_image/package.json` 的 `presentation`：

- `theme.surface` 设为 `dark`；accent 使用 `#22d3ee`，accentSoft 使用 `#0e2a33`，heroFrom 使用 `#081016`，heroTo 使用 `#0e3a44`；保留 `dark: true` 以兼容旧字段。
- `workspace.historyPlacement` 设为 `rail`。
- `workspace.historyTitle` 设为 `任务历史`。
- `workspace.showQuickStarts` 设为 `false`。
- 删除 `presentation.promptIdeas` 和 `presentation.presets`，避免页面配置继续携带已取消的风格入口。
- 不修改包的 inputs、executor、pricing、版本或执行代码。

不调用管理 API、不 reload 包、不发布；该文件只作为本机下一次加载时的包源配置。

- [x] **Step 5: 运行测试确认契约与配置通过**

Run: `npm run test:file -- server/domain/packagePresentation.test.ts`

Expected: PASS。

---

### Task 2: 实现可配置的 B4 深色历史侧栏工作台

**Files:**
- Modify: `src/components/ServiceWorkspace.tsx`
- Modify: `src/styles/service-page.css`
- Test: `src/components/ServicePage.test.ts`

**Interfaces:**
- `ServiceWorkspace` keeps existing props and `history: ReactNode` contract.
- `presentation.workspace.historyPlacement === "rail"` renders the supplied history node in a third `sws-history-rail` column.
- Other values render the existing bottom history area.
- Only `presentation.theme.surface === "dark"` adds the dark workspace class; legacy `theme.dark` must not turn other workspace packages dark.

Exact markup contract (tests and Task 3 markup rely on these names):
- Root: `className="sws"` plus `is-dark` when surface is dark.
- Rail header brand: `sws-brand`, `sws-badge`（`IMAGE STUDIO`）。
- Rail body: `sws-body has-history-rail`; rail column: `sws-history-rail`.
- Rail list: `sws-history-rail-list`; row: `sws-history-row` plus `is-selected`; status: `sws-history-status` with `data-tone="active|done|fail|muted"`; progress: `sws-history-progress`; quick apply: `sws-history-quick-apply`; state placeholder: `sws-history-state`; filter bar: `sws-history-filter`; empty: `sws-history-empty`; footer link: `sws-history-more`.

- [x] **Step 1: 写失败的 server-render 测试**

在 `ServicePage.test.ts` 增加渲染测试：传入 `layout: "workspace"`、`theme.surface: "dark"`、`workspace.historyPlacement: "rail"` 和 history node，断言：

- HTML 包含 `sws is-dark`。
- HTML 包含 `sws-history-rail`。
- HTML 包含 `sws-brand` 与 `IMAGE STUDIO`。
- HTML 包含 history node。
- 不包含旧的 bottom `sws-history` wrapper。

默认 workspace 测试还要断言不出现 `sws-brand`/`IMAGE STUDIO`，避免侧栏视觉泄漏到普通包。

再保留/增加一个默认 workspace 测试，断言没有 `historyPlacement` 时仍渲染 `sws-history`。

另加 CSS 源断言（读取 `src/styles/service-page.css`）：

- `@media (max-width: 980px)` 块中 `.sws-history-rail` 不得是 `display: none`，而是可滚动的下方区域。
- `@media (max-width: 650px)` 块中 `.sws-history-quick-apply` 必须常显（不能只依赖 `:hover`）。

- [x] **Step 2: 运行测试确认新骨架不存在**

Run: `npm run test:file -- src/components/ServicePage.test.ts`

Expected: FAIL，当前 workspace 没有 dark class 或 history rail。

- [x] **Step 3: 修改 `ServiceWorkspace` 的布局分流**

实现以下行为：

- 从 `presentation.workspace` 读取 `historyPlacement`、`historyTitle` 和 `history` 开关。
- 仅当 `presentation.theme.surface === "dark"` 时加 `is-dark`；不要用 legacy `theme.dark` 触发，否则 story_video 等既有 workspace 包会被意外改暗。
- rail 模式在 `.sws-body` 中按「控制栏 / 结果画布 / 历史侧栏」顺序渲染；历史标题使用 `historyTitle ?? "任务历史"`。
- 仅 rail 模式在工作台头部增加 `sws-brand`（`✦` 标记）与 `sws-badge`（`IMAGE STUDIO` 技术标签）；bottom 模式保持现有头部，避免影响 story_video 等包。
- bottom 模式沿用现有「最近产出」区块和 toggle 行为。
- toggle 仍可隐藏/显示历史；隐藏 rail 时移除 `has-history-rail`，不留空列。
- 结果操作区域继续渲染传入的 `resultActions`，不在组件中复制套用逻辑。

- [x] **Step 4: 增加 B4 CSS，且不破坏旧浅色 workspace**

在 `service-page.css` 中新增/调整：

- `sws.is-dark` 的深空背景、面板、边框、文字、冷青/紫渐变变量；所有颜色使用 scoped CSS 变量或现有 `--svc-*`，不影响营销页。
- rail 模式三栏 grid；历史栏可纵向滚动，结果画布保持主要宽度。
- B4 的顶部标记、等宽小标签、网格画布、结果角标、状态色和轻量 hover/focus 状态。
- 历史 rail 的行、缩略图、进行中脉冲点、进度条和快捷入口样式由后续 `UserPortal` markup 使用。
- `@media (max-width: 980px)` 将 rail 变成主内容下方的可滚动区，而不是 `display:none`；`@media (max-width: 650px)` 让快捷入口常显，不能依赖 hover。
- 保留当前 bottom history 的 class 与样式作为默认路径。

- [x] **Step 5: 运行组件测试确认两种布局通过**

Run: `npm run test:file -- src/components/ServicePage.test.ts`

Expected: PASS。

---

### Task 3: 重做用户端历史投影、状态筛选与选中任务复用

**Files:**
- Modify: `src/features/UserPortal.tsx:107,151-227,576-600,978-1077`
- Modify: `src/components/ApplyRunInputs.test.ts`
- Modify: `src/features/UserPortal.tsx` tests if a focused portal test is introduced

**Interfaces:**
- `workspaceHistory()` keeps the existing bottom history for default packages (completed runs only, current thumbnail strip and `套用` button).
- `workspaceHistoryRail()` is new and renders only the current `activePackage` history, including all lifecycle states.
- `workspaceResultActions()` keeps returning a single selected-run action labeled `套用这次输入`.
- Both the result action and rail hover/focus shortcut call `applyRunInputs(packageRunId)`.
- `applyRunInputs` remains the only input reuse implementation and keeps its existing API behavior.

- [x] **Step 1: 写失败的静态/markup contract tests**

扩展 `src/components/ApplyRunInputs.test.ts`：

- 断言 UserPortal 有 rail history markup contract（`sws-history-rail`、`sws-history-row`、`sws-history-quick-apply`）、`任务历史`、状态过滤标签 `进行中/已完成/失败`。
- 断言 rail history 按 `activePackage?.packageId` 过滤，而不是直接遍历全部 `packageRuns`。
- 断言 rail history 包含 queued/running/waiting_confirm、completed、failed/cancelled 的分组与状态文案；活动/失败行在没有媒体时使用 `sws-history-state` 占位，而不是渲染 `HistoryThumb`。
- 断言快捷入口复用 `applyRunInputs`，并在读取期间由 `reuseBusy` 禁用。
- 断言结果操作文案为 `套用这次输入`。
- 断言 `ServiceQuickStarts` 只在 `workspace.showQuickStarts !== false` 时渲染。
- 断言工作台 package run 轮询 effect 不再依赖 `startedAt`，且 `openPackage` 会清空 `packageRun`。
- 断言存在活动任务时的 `setInterval` 刷新，以及 `sws-history-more` 链接跳转到作品页。

- [x] **Step 2: 运行测试确认当前实现不满足 B4 contract**

Run: `npm run test:file -- src/components/ApplyRunInputs.test.ts`

Expected: FAIL，当前只渲染已完成 bottom 缩略条、没有状态过滤和 rail 快捷入口。

- [x] **Step 3: 实现 `workspaceHistoryRail()` 的数据筛选与状态分组**

在 `UserPortal.tsx` 中新增 rail 专用历史函数，保留现有 `workspaceHistory()` 给默认工作台：

- 增加 `HistoryFilter = "all" | "active" | "completed" | "failed"` state，默认 `all`。
- 使用 `activePackage?.packageId` 过滤 `packageRuns`；`active` 匹配 `queued/running/waiting_confirm`，`completed` 匹配 `stage === "completed"`，`failed` 匹配 `stage === "failed" || stage === "cancelled"`。
- 每行使用 Task 2 约定的 class：`sws-history-row`、`sws-history-status`、`sws-history-progress`、`sws-history-state`、`sws-history-quick-apply`；进行中显示 `progress.completed / progress.total` 或排队文案；已完成使用 `HistoryThumb`，活动/失败/无媒体使用 `sws-history-state` 占位。
- 行点击选中任务并更新 `packageRun`；选中项加 `is-selected`；行尾快捷按钮触发 `applyRunInputs` 并阻止行点击冒泡。
- 快捷入口使用明确的 aria-label/title；窄屏 CSS 下常显。
- 过滤器只改变本地展示，不请求新接口；空筛选显示 `sws-history-empty`。
- 底部 `sws-history-more` 链接调用 `navigateToPage("results")`。

- [x] **Step 4: 让侧栏选中的活动任务继续轮询，并自动刷新历史**

调整工作台 package run polling effect：

- 删除 `startedAt` state 及其赋值；以当前 `packageRun` 是否存在以及 `status` 是否为 `queued/running/waiting_confirm` 为条件轮询。
- 选中历史活动任务后立即进入同一轮询逻辑；状态终止后刷新 `packageRuns`。
- 新增 effect：当 `historyPlacement === "rail"` 且当前包存在 queued/running/waiting_confirm 任务时，每 3 秒调用一次 `loadPackageRuns()`；页面隐藏时跳过；cleanup 清理 timer。
- `openPackage(packageId)` 时清空旧 `packageRun`，避免切换包后显示上一包任务。
- 保留页面隐藏时退避和 cleanup，不能产生重复 timer。

- [x] **Step 5: 调整结果区操作与快捷入口文案**

- `workspaceResultActions()` 的主按钮文案改为 `套用这次输入`，选中的活动/已完成/失败任务都可使用。
- 保持 `applyRunInputs` 的输入快照读取、`reusableInputs` 过滤、默认值合并、预估刷新、notice/error 和 `reuseBusy` 保护不变。
- `serviceFields()` 改为仅当 `activePackage.presentation?.workspace?.showQuickStarts !== false` 时渲染 `ServiceQuickStarts`；生图包因此只展示描述和参考图。
- 工作台渲染时按 `historyPlacement` 选择 `history={rail ? workspaceHistoryRail() : workspaceHistory()}`，并把结果操作传给 `ServiceWorkspace`。
- 不在套用路径调用 `submitPackage` 或任意 `/runs` POST。

- [x] **Step 6: 运行 focused tests**

Run: `npm run test:file -- src/components/ApplyRunInputs.test.ts src/components/ServicePage.test.ts`

Expected: PASS。

---

### Task 4: 全量验证本地实现（不触发真实生成）

**Files:**
- No new source files; review all files from Tasks 1–3.

- [x] **Step 1: 检查用户可见文案与页面配置**

Run: `rg -n -i "gpt|openai" src/components/ServiceWorkspace.tsx src/features/UserPortal.tsx src/styles/service-page.css F:/project/zane/scene-packages/ai_image/package.json`

Expected: 生图用户页相关实现与本机包 presentation 无匹配；若历史注释/非用户页面仍有其他上下文，确认它没有进入用户可见 markup 后再处理。

- [x] **Step 2: 运行类型与项目检查**

Run: `npm run typecheck`

Expected: exit code 0。

- [x] **Step 3: 运行相关测试**

Run: `npm run test:file -- server/domain/packagePresentation.test.ts src/components/ServicePage.test.ts src/components/ApplyRunInputs.test.ts`

Expected: all tests pass。

- [x] **Step 4: 运行项目快速检查**

Run: `npm run check:fast`

Expected: pass；不启动真实生产任务、不调用生图提交接口。

- [x] **Step 5: 查看工作树并汇报未提交状态**

Run: `git status --short`

Expected: 只报告本次文件与会话开始时已有的未提交文件；不执行 commit、push、publish 或 deploy。
