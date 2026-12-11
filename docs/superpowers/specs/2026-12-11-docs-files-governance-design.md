# 文档与文件治理设计

日期：2026-12-11
状态：已批准（用户 2026-12-11 确认）
范围：本仓库 `docs/`、仓库根目录、`scripts/`（只立规则不搬动）

## 意图与为什么

仓库文档和文件是"能跑，但找不到"的状态：文档按时间堆在 `docs/` 根目录，计划散在两套目录，仓库根目录有游离的中文数据 CSV，脚本平铺但无归属说明。目标是把现有内容重排成一套清晰结构，同时立下以后不再乱的规矩，并用自动化约束守住，而不是改一次又退化。

用户已确认：**既要重排（方案 A）也要立规矩（方案 B）**，且**不创建项目外的文件夹**，所有产出（设计、计划、整理结果、脚本）都在本仓库内。

## 目标

- `docs/` 按职责分层：使用/运维手册、架构设计、历史归档、计划、规格各归其位。
- 单一入口 `docs/README.md` 作为索引，能从根目录找到任意一篇文档的用途与去向。
- 立下归属与命名规则写入 `AGENTS.md`，新增文件能直接落到正确位置。
- 自动检查脚本守住结构，`npm run check` 一道验证，防止重新退化。
- 移动后所有仓库内引用（`.md` 内联链接、TS 注释/字符串、测试、脚本）同步修正，`npm run docs:ai:check`、`npm run ci:local`、`npm run check` 通过。
- 脚本不搬动，只补一份 `scripts/README.md` 说明职责分组与命名约定。

## 非目标

- 不重写任何文档正文内容（只移动位置、修链接、补索引）。
- 不搬动 `scripts/` 里的文件，不改 `package.json` 的脚本命令，不改 `scripts/run-*.mjs` 的扫描路径。
- 不改动 AI 契约生成物的实质内容（`npm run docs:ai` 的产物正文不动）。**例外**：生成物中指向被移动文档的路径参照，必须通过修改源（`server/ai/guideChangelog.ts`）再 `npm run docs:ai` 重新生成来修正——这属于"全仓库修引用"的一部分，只改路径、不改史实。
- 不建项目外文件夹、不建跳转重定向设施（仓库文档不是对外发布站点）。

## 反目标

- 不得为了图省事把 `docs/` 里所有文件再堆进一个目录。
- 不得为了让检查通过而放宽规则或用白名单兜底已知的散落文件。
- 不得在重排中丢失文档的可发现性（旧路径彻底失效且无处可查）。

## 约束

- **固定路径不得移动**：`docs/ai-foundation.md`、`docs/ai-operator.md`、`docs/ai-tools.md`、`docs/ai-openapi.json`、`docs/ai-operator-changelog.md` 由 `scripts/export-ai-contract.mjs` 生成，被 MCP 指南、`server/ai/guide.ts`、`contract.test.ts`、`docs:ai:check` 固定引用。移动它们需改生成器 + 测试，超出本次"重排"范围，风险不值得。
- **脚本扫描路径固定**：`scripts/run-tests.mjs` 扫 `**/*.test.{ts,mjs}`，`scripts/run-python-tests.mjs` 扫 `scripts/test_*.py`，`scripts/run-smokes.mjs` 显式列出 `scripts/smoke-*.mjs`。这些不变，故脚本文件不动。
- 移动文档会产生跨文件引用，必须逐一修复并全局复核（grep 所有被跟踪文件里的 `docs/<旧路径>`）。
- 本仓库文档是内部仓库文档，不是公开站点，不做 URL 重定向；用更新引用 + git 历史保证可追溯。

## 方案

- **方案 A（重排）**：`docs/` 分层归并，移动非固定路径文档，同步修引用。被代码引用/生成的 5 个文档保持原路径，并在索引中标注其特殊性。
- **方案 B（立规矩）**：`docs/README.md` 单一索引 + `AGENTS.md` 归属规则 + `scripts/README.md` 职责说明。
- **方案 C（一并搬脚本）**：不采纳——脚本耦合深、验证成本高，且脚本是"平铺但可分类"，乱度远低于文档，性价比低。

**已选：A + B。**

## 目标结构

```
docs/
  README.md                   # 单一索引（新建）：结构、规则、每篇文档去向
  ai-foundation.md            # 固定路径，由 npm run docs:ai 生成
  ai-operator.md              # 固定路径，同上
  ai-operator-changelog.md    # 固定路径，同上
  ai-tools.md                 # 固定路径，同上
  ai-openapi.json             # 固定路径，同上
  guides/                     # 面向"怎么做"：运维 runbook + 功能使用/安装/配置
  design/                     # 架构、总体设计、长期设计蓝图、领域契约
  archive/                    # 历史报告、事故、研究、日期化测量（已存在，继续承接）
  superpowers/
    plans/                    # 全部计划（含从 docs/plans 与 docs 根迁入的旧计划）
    specs/                    # 全部规格设计（已存在）
scripts/
  README.md                   # 新建：脚本职责分组与命名约定（不搬动文件）
```

### 分类规则（我的裁定，可纠正）

- **保留在 `docs/` 根**：`README.md` + 上述 5 个生成物。这是唯一允许 `.md/.json` 落在 `docs/` 根的例外，索引里明说原因。
- **`docs/guides/`**：运维 runbook、功能使用与安装、运行诊断。如 `production-updates`、`run-details`、`stability`、`infrastructure`、`mcp-runtime`、`production-workbench`、`public-user-deployment`、`commercial-launch-checklist`、`commerce-pack`、`commerce-ai`、`qwen-image-editing`、`qwen3-tts`、`long-text-video`、`long-text-context-video`、`video-dual-sampling`、`video-postproc-runner`、`asset-library`、`reference-reconstruction`、`source-start`、`ai-handover`。
- **`docs/design/`**：架构、总体设计、长期蓝图、领域契约与验收规范。如 `backend-redesign`、`source-architecture`、`admin-user-design`、`commerce-v2-design`、`commercial-client-design`、`capabilities-and-reruns`、`scene-review-workbench`、`ai-development`。
- **`docs/archive/`**：历史研究、事故、测量。新增 `tela-image-research`、`tela-provider-evidence`、`video-postproc-incident-2026-12-06`、`ai-usability`（2026-10-02 测量，已日期化）。
- **`docs/superpowers/plans/`**：所有计划。从 `docs/plans/`（9 个）和 `docs/` 根的 `*-plan.md`（`package-submit-reconcile-plan`、`windows-node26-only-plan`、`workbench-reliability-plan`、`workbench-reliability-handoff`）迁入，保留原名，不补造日期。删除空的 `docs/plans/`。
- **仓库根 CSV**：`任务模板-电商套图自研版.csv` 是电商套图场景的示例任务模板（数据/样例），移入 `examples/templates/任务模板-电商套图自研版.csv`，并在 `docs/README.md` / README 相关处注明去向。代码中无按文件名引用，安全。

## 立规矩（B 部分）

### `docs/README.md`（单一索引）

- 说明 `docs/` 的分层结构与每层的判定标准。
- 分组列出当前每一篇文档的链接与一句话用途，读者从一处导航全部文档。
- 单独标注 5 个固定路径生成物：由 `npm run docs:ai` 生成、不要手编、路径为何不动。
- 指向 `AGENTS.md` 的文档归属规则，以及 `scripts/README.md`。

### `AGENTS.md` 新增「文档与文件归属」

- 新增文档归到哪层、依据什么（guides=怎么做，design=架构/契约，archive=历史，plans/specs=过程产物）。
- 计划、规格、历史归档文件名以 `YYYY-MM-DD-` 前缀；旧无日期文件保留原名、集中到 `plans/`。
- 仓库根只允许项目配置与入口文件（列出白名单），数据/模板/样例放 `examples/`，文档放 `docs/`。
- 5 个 AI 契约生成物固定在 `docs/` 根，不要手编、不要移动；改契约用 `npm run docs:ai`。
- 不在项目外创建文件夹；不建文档重定向设施。
- **修订现有 PR 规则**：`AGENTS.md` 原第 7 行要求"在工作树外写简短计划"，现改为"写进仓库 `docs/superpowers/plans/`"（计划作为单一来源留在仓库内；工作树/PR 流程的其他要求不变）。

### `scripts/README.md`（职责说明，不搬动）

- 说明脚本按职责分四类（冒烟、单元测试、运维/生命周期、构建/检查），列出命名约定（`smoke-*.mjs`、`*.test.mjs`、`test_*.py`、运维脚本用语义名），并说明为何不物理分组（`package.json` 与 `run-*.mjs` 扫描路径耦合，搬动需改命令与扫描器，成本高于收益）。
- 新脚本按约定命名落 `scripts/` 根。

## 自动约束（守住成果）

新增 `scripts/check-docs-structure.mjs`，作为 `npm run docs:structure:check`，并接入 `npm run check`，校验：

1. `docs/` 根的 `.md/.json` 白名单（仅 `README.md` + 5 个生成物）。
2. `docs/superpowers/plans/`、`docs/superpowers/specs/`、`docs/archive/` 下文件名日期前缀规则（新建文件；旧文件白名单豁免）。
3. `docs/README.md` 中所有相对链接均能解析到真实文件。
4. 仓库根文件白名单（无游离 CSV/数据文件）。

不达标即非零退出，让"结构规则"成为可验证的硬约束而非口头约定。

## 验证方式

- 全量 grep 复核：移动后 `git grep -n 'docs/<旧路径>'` 应无残留。
- `npm run docs:ai:check`：确认生成物与源一致。
- `npm run docs:structure:check`：结构约束通过。
- `npm run ci:local`：lint + JS/TS 测试 + Python 测试通过。
- `npm run check`：完整检查（含 `docs:ai:check`、结构检查、构建、隔离冒烟）通过。
- 未验证项如实记录（如全量冒烟与隔离构建在最终候选上是否全绿）。

## 留给实施者

- 精确的逐文件移动清单与命令、引用替换表（含 TS 注释/字符串与测试中的 `docs/` 路径）。
- 新索引与两个 README 的实际正文。
- `check-docs-structure.mjs` 的具体实现与接入 `npm run check` 的位置。
- 处理 `docs/plans/` 删除与计划合并、CSV 迁移的脚本化操作与回滚确认。

## 风险

- 引用遗漏导致某处链接/注释失效——用全局 grep + 自动检查兜底。
- 生成物与源漂移——`docs:ai:check` 会在移动后验证。
- 误判分类——设计阶段分类经用户确认；实施阶段如个别文件归属存疑，按"guides vs design"的一句话判定标准裁决并在 PR 说明。
