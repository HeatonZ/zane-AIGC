# 短剧工坊管理端运行记录被自动填充清空与刷新丢路由修复计划

## 背景与根因

1. **Chromium 密码管理器误填 `#search-input` 导致运行记录全部被过滤为 0**：
   - `scene-packages/drama_studio/admin-ui/index.html` 中折叠的 `<details id="operator-panel">` 内含 `<input id="op-key" type="password" autocomplete="off">`。
   - Chromium 对 `type="password"` 会忽略 `autocomplete="off"`，并向前寻找最近的可见输入框（`#search-input`）作为用户名字段填入保存的账号名。
   - 用户首次点击 iframe 内任意位置时，浏览器提交自动填充并触发 `#search-input` 的 `input` 事件，导致 `state.search` 变为用户名字符串，710 条运行记录被过滤为 0，KPI 显示 `0/0/0/0` 与“暂无匹配的短剧工坊任务记录。”。
2. **刷新/直链丢失管理端 hash 路由**：
   - `src/Application.tsx` 的 `accept()` 在 `replaceState` 时固定写入 `/admin` 或 `/app`，丢失了 `window.location.hash`（例如 `#/runs/package/drama_studio`）。
3. **窄屏布局与体验缺陷**：
   - `admin-ui/styles.css` 在 `max-width: 960px` 即折叠 `.board-layout` 为单列，导致 1080p 高缩放屏下宿主侧栏外的 iframe（约 800px 宽）将剧集列表与审片区上下堆叠。
   - `admin-ui/app.mjs` 缺少 `review_segment: "视频审查"` 中文标签，且筛选为空时缺少一键“清空筛选”恢复按钮。

## 改动范围

- `scene-packages/drama_studio/admin-ui/index.html`：为 `#search-input` 添加 `name`、关闭各类自动纠正/填充并加 `readonly`；移除文档中 `type="password"`，改用 `type="text"` + `.secret-mask-input`（CSS 圆点遮罩）避免密码管理器触发。
- `scene-packages/drama_studio/admin-ui/styles.css`：新增 `.secret-mask-input` 与 `.empty-state-actions`；将 `.board-layout` 双列断点放宽至 `721px` 以上。
- `scene-packages/drama_studio/admin-ui/app.mjs`：补充 `review_segment` 中文标签；初始化时清空 `#search-input` 残留值并在交互时移除 `readonly`；筛选结果为空时展示当前筛选说明与“清空筛选”按钮。
- `src/Application.tsx`：`accept()` 中按模式保留 `window.location.hash`（管理端保留 `#/...`，用户端保留非 `#/` hash）。
- `package.json`（`0.14.2` → `0.14.3`）与 `scene-packages/drama_studio/package.json`（`3.4.0` → `3.4.1`）：按 `AGENTS.md` 升版。
- 单测：`scene-packages/drama_studio/test/v4-coherence-quality-agent.test.mjs` 与 `src/lib/userAccess.test.ts` 补充回归断言。

## 验证方式

- `bun test scene-packages/drama_studio/test/ src/lib/userAccess.test.ts`
- `bun run ci:local`
- `bun run check`
- 合并并部署到 `127.0.0.1:8799` 后，通过 `ego-browser` 直达 `#/runs/package/drama_studio`，验证刷新不丢路由、点击 iframe 内不触发自动填充、KPI/列表/双列布局/`视频审查`标签正常。

## 风险与回滚

- `text-security: disc` 在非 Chromium/Safari 内核中会退化为明文显示；该后台仅作为本机/受控管理端使用，且 `#op-key` 默认折叠、用户手动输入凭据，可接受。
- 改动局部且无数据库 schema 或后端接口变更；如需回滚，直接 revert 该 PR 提交即可。
