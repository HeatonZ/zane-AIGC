# 版本号升级与 UI 展示（2026-12-13）

## 范围

把工作台版本从 `0.1.0` 升到 `0.2.0`，并让 UI 显示真实版本而不是写死的 `v0.1`。

涉及文件：`package.json`、`package-lock.json`、`vite.config.ts`、`src/workbench-release.d.ts`、`src/components/Sidebar.tsx`、`frontend/source.mjs`。

## 做法

- `package.json` / `package-lock.json` 统一升到 `0.2.0`。
- Vite 开发/构建链路从 `package.json` 读版本，注入 `__APP_VERSION__`。
- 正式运行时链路 `frontend/source.mjs` 的 `Bun.build` 同样注入 `__APP_VERSION__`，避免正式服务回退到 `0.0.0`。
- 侧边栏底部显示 `v${__APP_VERSION__}`，悬停显示完整版本标识；保留类型守卫兜底。

## 验证

- `bun run ci:local`（typecheck / lint / docs:ai:check / docs:structure:check / test:python / Bun 单测）。
- 单独用 `compileFrontend` 编译源码前端，确认输出包含 `0.2.0` 且不含 `0.0.0`。
- 服务由 `scripts/start.py` + watchdog 后台运行后，抓取浏览器入口 JS 复核版本字符串。

## 风险

- 正式链路曾因只注入 `__WORKBENCH_RELEASE__` 而显示兜底值；本次同时覆盖 Vite 与 `source.mjs` 两条入口。
- 版本号唯一来源仍是 `package.json`；后续升级只需改清单，UI 自动跟随。
