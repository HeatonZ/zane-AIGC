# scripts/ 脚本说明

`scripts/` 里的脚本按职责分四类，文件本体平铺在 `scripts/` 根（`fixtures/` 只放测试夹具数据，不是脚本分组）。

## 四类脚本

- **冒烟（`smoke-*.mjs`）**：端到端验证单个可运行场景，遵循临时端口、临时项目、临时数据的约定。`npm run test:smokes` 由 `run-smokes.mjs` 的显式清单并行调度，各场景另有 `test:*:smoke` 命令。
- **单元/契约测试（`*.test.mjs`、`test_*.py`）**：Node 侧用 `*.test.mjs`，由 `run-tests.mjs` 扫描 `server/`、`src/`、`scripts/` 发现；Python 侧用 `test_*.py`，由 `run-python-tests.mjs` 在 `scripts/` 下发现。单文件可用 `npm run test:file`。
- **运维/生命周期（语义名）**：如 `update-production.mjs`、`watch-production.mjs`、`start.py`、`stop-production-server.mjs`、`migrate_sqlite_to_pg.py`、`audit-production.mjs`。不参与自动发现，由显式 npm 命令或直接调用。
- **构建/检查**：`build`/`check` 相关入口及其实现，如 `lint.mjs`、`check.mjs`、`check-docs-structure.mjs`、`architecture-boundaries.mjs`、`precompress-assets.mjs`、`export-ai-contract.mjs`、`run-tests.mjs`、`run-python-tests.mjs`、`run-smokes.mjs`。经 `npm run lint`、`npm run build`、`npm run check`、`npm run docs:structure:check`、`npm run docs:ai` 等命令调用。

## 为什么不建物理子目录

`package.json` 有 30+ 条命令直接写死 `scripts/<文件名>`，而 `run-tests.mjs`、`run-python-tests.mjs`、`run-smokes.mjs` 又依赖固定的扫描路径与清单。把脚本按类移入子目录会同时打断这三套入口，收益只是目录更整齐，成本高于收益，因此维持平铺。

## 新增脚本

按上面的命名约定命名，脚本本体落到 `scripts/` 根，测试夹具放 `scripts/fixtures/`。若新增冒烟，还要在 `run-smokes.mjs` 的清单和 `package.json` 中登记；若改变扫描位置，必须同步修改对应的 `run-*.mjs` 与 `package.json` 命令。
