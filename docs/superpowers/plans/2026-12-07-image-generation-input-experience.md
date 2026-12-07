# 生图场景输入舱体验 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在已经实现的 B4 深空三栏工作台上，把左侧生图输入区整理成 UXMIO 启发的连续创作舱：描述为主、参考图紧随其后、费用与生成按钮保持在同一操作区。

**Architecture:** 保留 `layout=workspace`、结果画布、历史 rail、进行中任务轮询和历史输入复用逻辑。本次只给通用工作台增加明确的输入区标记和字段语义标记，再用 `service-page.css` 在深色 rail 工作台内做局部视觉排版；普通底部历史工作台、场景执行协议和计费路径不变。

**Tech Stack:** React 19.1.0 + TypeScript, Vite, plain CSS, Node `node:test`, `renderToStaticMarkup`。

**Spec:** `docs/superpowers/specs/2026-12-07-image-generation-page-redesign-design.md`

## Global Constraints

- “保留用户未提交的改动；测试使用临时端口、项目和数据。真实业务生成和生产审批须经授权。”
- “不修改生图执行步骤、供应商路由、提示词处理、计费规则或服务端运行状态协议。”
- “左侧只保留描述与参考图；不展示风格选择；用户可见文案不出现 GPT 或模型厂商名称。”
- “历史必须包含 queued/running/waiting_confirm、completed、failed/cancelled；进行中任务显示可理解的状态与进度。”
- “复用输入必须调用现有 `applyRunInputs(packageRunId)` 和 `reusableInputs`，只回填并预估，不直接提交、不扣费。”
- 不引入 UI 依赖；继续使用 `ServiceWorkspace`、`UserPortal`、`UserMediaInput` 和 `service-page.css`。
- 本计划只处理 B4 输入区体验；不提交、推送、发布、部署或执行真实生图任务。

## Review Focus

- **字段顺序变化：** 包字段顺序或新增普通字段时，CSS 仍只突出 `prompt` 与 `images`，不能靠第一个字段或固定 DOM 顺序误判；用字段语义标记测试覆盖。
- **普通工作台兼容：** 没有 rail 的浅色 workspace 继续使用原来的字段间距、底部历史和快捷入口；用 `ServiceWorkspace` 默认渲染测试覆盖。
- **参考图数量和状态：** 0–4 张参考图、上传中、删除和排序状态仍使用现有 `UserMediaInput` 行为，缩略图不能被输入舱样式裁掉；用 `UserMediaInput` 渲染测试和现有媒体回归测试覆盖。
- **窄屏与长描述：** 长 prompt、四张缩略图和窄屏提交区不能造成横向溢出，费用和生成按钮仍可操作；用 CSS 源断言和窄屏布局测试覆盖。
- **提交与复用边界：** 输入舱样式调整不能改变 `busy` 禁用、预估费用、历史选中、悬停快捷复用或“套用只回填”的行为；继续运行现有 `ApplyRunInputs` 与历史 rail contract 测试覆盖。

---

### Task 1: 增加输入舱与字段语义标记

**Files:**
- Modify: `src/components/ServiceWorkspace.tsx:59-61`
- Modify: `src/features/UserPortal.tsx:1164-1204`
- Test: `src/components/ServicePage.test.ts`
- Test: `src/components/ApplyRunInputs.test.ts`

**Interfaces:**
- `ServiceWorkspace` 的现有 props 和 `form: ReactNode` 接口不变。
- rail workspace 的字段容器输出 `class="sws-fields sws-composer"`；默认 bottom workspace 仍输出 `class="sws-fields"`。
- `renderMultiTurnField` 为每个字段 label 输出 `data-field-key={field.key}` 和 `data-field-type={field.type}`；字段值、事件处理、上传回调和提交路径不变。
- 后续 CSS 只依赖 `sws-composer`、`data-field-key="prompt"` 和 `data-field-key="images"`，不依赖字段数组位置。

- [ ] **Step 1: 写失败的结构测试**

在 `ServicePage.test.ts` 增加测试，分别渲染带 `historyPlacement: "rail"` 的深色 workspace 和默认 workspace：

- rail HTML 包含 `sws-fields sws-composer`；
- 默认 HTML 包含 `sws-fields`，不包含 `sws-composer`；
- 两种布局都继续渲染传入的 form、result、费用区和提交按钮。

在 `ApplyRunInputs.test.ts` 增加源结构断言：`renderMultiTurnField` 的 label 包含 `data-field-key={field.key}` 与 `data-field-type={field.type}`，且现有 `UserMediaInput`、`ServiceJsonField` 和 `updatePackageValue` 路径仍在函数体内。

- [ ] **Step 2: 运行 focused tests 验证当前实现不满足输入舱 contract**

Run: `npm run test:file -- src/components/ServicePage.test.ts src/components/ApplyRunInputs.test.ts`

Expected: FAIL，当前字段容器没有 `sws-composer`，字段 label 也没有语义 data attributes；既有 B4 历史测试仍应保持可定位。

- [ ] **Step 3: 在 `ServiceWorkspace.tsx` 标记 rail 输入舱**

根据已有 `rail = workspace.historyPlacement === "rail"`，只给字段容器增加 `sws-composer` class。不要改变 `form` 的 ReactNode 内容，也不要把费用/提交节点移入 `UserPortal`；`sws-submit` 继续由工作台统一渲染。

- [ ] **Step 4: 在 `UserPortal.tsx` 标记字段语义**

在 `renderMultiTurnField` 的 `<label className="zclient-field">` 上增加 `data-field-key` 和 `data-field-type`。保持字段原顺序，保留必填标记、文本输入、媒体上传、删除/排序回调及 `updatePackageValue` 的现有实现。

- [ ] **Step 5: 运行 focused tests 验证结构标记通过**

Run: `npm run test:file -- src/components/ServicePage.test.ts src/components/ApplyRunInputs.test.ts`

Expected: PASS；默认 workspace 没有 composer class，rail workspace 有 composer class，历史 rail、复用入口和输入复用 contract 测试继续通过。

---

### Task 2: 实现深色输入舱的清爽排版

**Files:**
- Modify: `src/styles/service-page.css:589-611` 及深色 workspace 相关样式段
- Test: `src/components/ServicePage.test.ts`
- Test: `src/components/UserMediaInput.test.ts`（现有 focused 媒体测试文件；直接扩展，不新建）

**Interfaces:**
- 新样式只作用于 `.sws.is-dark .sws-fields.sws-composer` 及其后代；普通 workspace 和营销页不受影响。
- 描述字段选择器为 `.sws-composer [data-field-key="prompt"]`；参考图字段选择器为 `.sws-composer [data-field-key="images"]`。
- 提交区继续使用现有 `.sws-submit`、`.sws-price`、`.sws-submit-button`；样式不得隐藏费用、改变 disabled 状态或替换提交文案。
- `UserMediaInput` 的文件选择、上传、预览、排序、删除和最多 4 张限制仍由现有组件负责，本任务只调整工作台中的呈现密度。

- [ ] **Step 1: 写失败的 CSS contract 与媒体渲染测试**

在 `ServicePage.test.ts` 的 CSS 读取测试中增加断言：

- CSS 有 `.sws.is-dark .sws-fields.sws-composer` 的 scoped 规则；
- CSS 分别按 `[data-field-key="prompt"]` 和 `[data-field-key="images"]` 定位输入与参考图；
- CSS 为 `.sws.is-dark .sws-submit` 保留费用/提交的同一操作区，并在窄屏 media block 中提供可堆叠规则；
- CSS 没有让 `.sws-composer` 或 `.user-media-gallery` 在窄屏 `display: none`。

新增或扩展 `UserMediaInput` focused render test：用四个媒体值渲染组件，断言四个 preview/card 都存在、上传入口存在、删除按钮存在；用 `disabled`/`uploading` props 断言现有禁用和上传文案仍存在。测试不执行真实文件上传或 API 请求。

- [ ] **Step 2: 运行测试确认视觉 contract 尚未实现**

Run: `npm run test:file -- src/components/ServicePage.test.ts src/components/UserMediaInput.test.ts`

Expected: FAIL，当前 CSS 没有 composer 专用的 prompt/images 规则，媒体 focused test 只在测试文件尚未加入时失败；已有组件行为测试应保持通过。

- [ ] **Step 3: 在 `service-page.css` 增加输入舱布局**

实现以下 scoped 规则：

- `.sws-fields.sws-composer` 以连续创作区的间距组织字段；不添加模型、张数、清晰度、画幅或风格控件。
- 深色 rail 下的 `prompt` 字段成为主输入卡：有清晰标签、足够的 textarea 高度（目标约 160–180px）、低对比边框和面板背景，长文本可垂直调整但不能撑破左栏。
- `images` 字段紧接 prompt，使用分隔线和紧凑的参考图上传行；已有缩略图用自适应网格显示，最多四张时不产生横向滚动，上传中/空状态仍有明确反馈。
- `.sws-submit` 保持费用与「生成图片」同一行和同一视觉层级；深色主题沿用冷青 accent，预估未完成时继续显示「按量计费」。
- 所有按钮保留现有 focus/disabled 可见性；不把快捷复用按钮、历史筛选或结果操作样式混入输入舱。

- [ ] **Step 4: 增加窄屏规则且不破坏 B4 历史入口**

在现有 `@media (max-width: 980px)` / `@media (max-width: 650px)` 中补充：

- prompt 继续占主要高度，但输入舱和参考图区域宽度不超过控制栏；
- 参考图卡片降到可读的最小宽度并允许网格换行；
- 费用和生成按钮在手机宽度可以上下堆叠；
- `.sws-history-rail` 仍然显示为内容下方可滚动区，`.sws-history-quick-apply` 仍然常显。

- [ ] **Step 5: 运行组件与 CSS focused tests 验证通过**

Run: `npm run test:file -- src/components/ServicePage.test.ts src/components/UserMediaInput.test.ts`

Expected: PASS；composer 样式只命中深色 rail 输入舱，四张参考图和上传状态 contract 通过，窄屏历史与快捷复用入口仍存在。

---

### Task 3: 保留生图包配置边界并做回归验收

**Files:**
- Modify: none expected; verify existing `F:/project/zane/scene-packages/ai_image/package.json`
- Test: `src/components/ApplyRunInputs.test.ts`
- Test: existing B4 tests in `src/components/ServicePage.test.ts` and `server/domain/packagePresentation.test.ts`

**Interfaces:**
- `ai_image` 继续使用已实现的 `presentation.theme.surface: "dark"`、`workspace.historyPlacement: "rail"`、`workspace.showQuickStarts: false`。
- `ai_image.inputs` 继续只有 `prompt` 与 `images`，参考图最多 4 张；不新增 presentation contract 字段。
- 历史 rail 仍从 `packageRuns` 投影进行中/完成/失败任务；`applyRunInputs` 仍是唯一复用实现。

- [ ] **Step 1: 增加页面边界回归断言**

在 `ApplyRunInputs.test.ts` 保留并补强以下断言：

- `serviceFields` 只有在 `showQuickStarts !== false` 时才挂载 `ServiceQuickStarts`；生图配置关闭后不会出现风格快捷入口；
- 工作台仍按 `historyPlacement === "rail"` 选择 `workspaceHistoryRail()`；
- `workspaceResultActions()` 仍输出「套用这次输入」；
- `applyRunInputs` 仍调用 `reusableInputs`、`refreshEstimate`，不调用 `submitPackage` 或 `/runs`。

在 `ServicePage.test.ts` 保留默认 workspace、深色 rail、窄屏历史和费用/提交区域的测试，确认输入舱新 class 没有泄漏到普通包。

- [ ] **Step 2: 检查页面文案和配置边界**

Run:

```bash
rg -n -i "gpt|openai" src/components/ServiceWorkspace.tsx src/features/UserPortal.tsx src/styles/service-page.css F:/project/zane/scene-packages/ai_image/package.json
```

Expected: 生图用户页面相关 markup、样式和 `ai_image` presentation 无匹配；若源码注释或测试存在历史上下文，确认没有进入用户可见页面。

Run:

```bash
node -e "const p=require('fs').readFileSync('F:/project/zane/scene-packages/ai_image/package.json','utf8'); const v=JSON.parse(p).zaneScenePackage; if (JSON.stringify(v.inputs.map(x=>x.key)) !== JSON.stringify(['prompt','images'])) throw new Error('unexpected ai_image inputs'); if (v.inputs.find(x=>x.key==='images').maximum !== 4) throw new Error('unexpected image maximum'); if (v.presentation.workspace.showQuickStarts !== false) throw new Error('quick starts must stay off'); console.log('ai_image input boundary ok')"
```

Expected: 输出 `ai_image input boundary ok`。

- [ ] **Step 3: 运行 focused regression suite**

Run:

```bash
npm run test:file -- server/domain/packagePresentation.test.ts src/components/ServicePage.test.ts src/components/ApplyRunInputs.test.ts src/components/UserMediaInput.test.ts
```

Expected: all tests pass；不启动服务、不调用 `/runs` 提交接口、不生成真实媒体。

- [ ] **Step 4: 运行类型和快速检查**

Run:

```bash
npm run typecheck
npm run check:fast
```

Expected: exit code 0。

- [ ] **Step 5: 查看工作树并汇报未提交状态**

Run: `git status --short`

Expected: 只报告本次计划实际修改的文件和会话开始时已有的未提交文件；不执行 commit、push、publish 或 deploy。
