# 把 scene-packages 包测试纳入 ci:local 门禁（2026-12-26）

## 范围
- 只改测试 runner/配置、新增 runner 自检测试与说明文档；不改任何 `scene-packages/` 业务代码或既有包测试内容，`lint.mjs` 与 `tsconfig.json` 不在本次范围。

## 做法
- `scripts/run-tests.mjs`：`TEST_SCOPES` 增加 `"scene-packages"`；导出 `TEST_SCOPES`、`TEST_PATTERN`、`discoverTests`、`discoverAllTests`；用 `if (import.meta.main)` 保护 CLI 执行，保证 import 无副作用（与 `check-worktree-setup.mjs` 一致）。
- `scripts/run-test-files.mjs`：复用 `run-tests.mjs` 的 `TEST_SCOPES` / `discoverTests`，`listAllTests` 覆盖 `scene-packages`；`changedTests` 的源文件追踪扩展支持 `.mjs`（及 `.mjs` import specifier），使修改包源码也能选中引用它的包测试；抽出 `selectByPatterns` 并加 `import.meta.main` 守卫，CLI 匹配优先级、提示与退出码（0/1/2）保持不变。
- 新增 `scripts/test-runner-discovery.test.mjs`：用独立遍历核对包测试发现全集（动态计数，不写死文件数）、嵌套 `test/` 目录递归、import 无副作用、`test:file` CLI 跑通包测试退出 0、`changedTests` 对包 `.mjs` 源码与新增/修改测试的选择（隔离临时 git fixture）。
- `scripts/README.md` 同步扫描范围说明；`package.json` 升 `0.15.28` → `0.15.29`。

## 验证方式
- 红测先行：未改 runner 时新测试 0 pass / 5 fail；改后全绿。
- 变异验证：删 `scene-packages` scope、包测试注入必失败断言、过滤 `test` 目录（非递归等价失效）、`run-test-files` 单独排除 `scene-packages`，四组均须被抓到并逐字节恢复核对 sha256。
- 合并前在精确 head 上跑 `bun run ci:local`（含 typecheck/lint/worktree/docs/test:python/test）exit 0。

## 风险
- 包测试均为本地 mock（审计实测 12 文件 161 用例约 0.79s），纳入后 Bun 门禁增量 <1s；`run-tests.mjs` 发现逻辑保持原有递归与正则不变，仅扩大目录数组，不误扫辅助 `.mjs`。
