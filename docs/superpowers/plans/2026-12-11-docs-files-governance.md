# 文档与文件治理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把仓库文档重排为按职责分层的结构，建立单一索引与归属规则，并用自动检查守住成果。

**Architecture:** `docs/` 分层为 `guides/`、`design/`、`archive/`、`superpowers/plans/`、`superpowers/specs/`；5 个由 `npm run docs:ai` 生成的契约文档固定在 `docs/` 根。移动文档后全仓库修引用；脚本不搬动，只补 `scripts/README.md` 说明职责分组。新增 `scripts/check-docs-structure.mjs` 校验结构并接入 `npm run check`。

**Tech Stack:** Node.js（原生 `node:test`、`node:fs`、`node:path`）、Git（工作树内操作）、npm scripts。

**Spec:** `docs/superpowers/specs/2026-12-11-docs-files-governance-design.md`

## Global Constraints

- 不创建项目外文件夹；产出全部在本仓库内。
- `docs/` 根只允许 `README.md` + 5 个生成物（`ai-foundation.md`、`ai-operator.md`、`ai-operator-changelog.md`、`ai-tools.md`、`ai-openapi.json`）。
- `scripts/` 里的文件不移动、不改名；不改 `package.json` 已有的脚本命令；不改 `scripts/run-tests.mjs`、`scripts/run-python-tests.mjs`、`scripts/run-smokes.mjs` 的扫描路径。
- AI 生成物正文不改（仅允许经源文件修正指向被移动文档的路径后重新生成）；生成源是 `server/ai/guideChangelog.ts`。
- 仓库根 CSV `任务模板-电商套图自研版.csv` 移入 `examples/templates/`，文件名不变。
- 每次提交使用设计允许的计划位置：`docs/superpowers/plans/`。
- 提交信息以 `Co-Authored-By: Claude Code <noreply@anthropic.com>` 结尾。
- 所有 `docs/<旧路径>` 引用一律改新路径；历史归档里的链接也要改。

## Review Focus

以下 5 类输入/失败模式最容易咬人，且没有哪一个任务的测试天然覆盖；已在拥有代码的任务里补对应测试：

1. 被移动文档里的相对链接（`docs/source-architecture.md` 的 `./backend-redesign.md`、`docs/source-start.md` 的 `../python_auth/README.md`、`docs/workbench-reliability-handoff.md` 的 `../server/...`）在移动后会失效 → Task 2 逐文件修相对路径；Task 5 的链接检查验证。
2. `docs:ai:check` 会因生成物里的 `docs/production-updates.md` 路径漂移而失败 → Task 2 改 `server/ai/guideChangelog.ts` 并重生成；Task 6 用 `npm run check` 验证。
3. `server/*.ts` 的注释/测试字符串引用被移动文档路径（`mcp-runtime.md`、`admin-user-design.md`）→ Task 2 改这些字符串；Task 6 用 `npm run ci:local` 验证。
4. `scripts/documented-workflow.test.mjs` 校验 `AGENTS.md` 与 `docs/ai-development.md` 的 npm 命令和本地文档路径 → Task 1/4 改这两个文件后，Task 6 用 `npm test` 验证。
5. 仓库根游离数据文件再次出现 → Task 4 的文件白名单检查覆盖；Task 6 用 `npm run docs:structure:check` 验证。

---

### Task 1: 用 Git 移动文件并修正全局 `docs/<旧路径>` 引用

**Files:**
- Create: `docs/guides/`、`docs/design/` 目录（由 git mv 自动创建）
- Create: `examples/templates/`
- Modify: `docs/` 下移入新目录的文件（仅路径字符串，不改正文）
- Modify: `README.md`、`AGENTS.md`、`server/ai/guideChangelog.ts`、`server/ai/mcpRuntimeContract.test.ts`、`server/domain/systemLogContracts.ts`、`server/observability/logRedaction.ts`、`scripts/documented-workflow.test.mjs`
- Generate: `docs/ai-operator-changelog.md`（由 `npm run docs:ai` 重生成，仅因路径更新）
- Delete: 原 `docs/plans/` 目录（文件全部移入 `docs/superpowers/plans/`）
- Test: 由 Task 5 的结构检查器 + Task 6 的全量门禁验证

**Interfaces:**
- Consumes: 设计文档里的分类清单。
- Produces: 新的 `docs/` 结构；可被 Task 4/5/6 依赖的稳定新路径。

- [ ] **Step 1: 用 git mv 移动文档**

```powershell
$root = (Get-Location).Path
# guides
"ai-handover","asset-library","commerce-ai","commerce-pack","commercial-launch-checklist","infrastructure","long-text-context-video","long-text-video","mcp-runtime","production-updates","production-workbench","public-user-deployment","qwen-image-editing","qwen3-tts","reference-reconstruction","run-details","source-start","stability","video-dual-sampling","video-postproc-runner" | ForEach-Object { git mv "docs/$_.md" "docs/guides/" }
# design
"admin-user-design","ai-development","backend-redesign","capabilities-and-reruns","commerce-v2-design","commercial-client-design","scene-review-workbench","source-architecture" | ForEach-Object { git mv "docs/$_.md" "docs/design/" }
# archive
"ai-usability","tela-image-research","tela-provider-evidence","video-postproc-incident-2026-12-06" | ForEach-Object { git mv "docs/$_.md" "docs/archive/" }
# plans
Get-ChildItem docs/plans/*.md | ForEach-Object { git mv $_.FullName "docs/superpowers/plans/" }
"package-submit-reconcile-plan","windows-node26-only-plan","workbench-reliability-plan","workbench-reliability-handoff" | ForEach-Object { git mv "docs/$_.md" "docs/superpowers/plans/" }
# csv
New-Item -ItemType Directory -Force examples/templates | Out-Null
git mv "任务模板-电商套图自研版.csv" examples/templates/
```

- [ ] **Step 2: 全仓库替换被移动文档的旧路径引用**

以设计文档分类为准，逐条替换。使用脚本批量替换（只替换整段 `docs/<旧名>.md`，不动其他路径）：

```powershell
$map = [ordered]@{
  "docs/ai-development.md" = "docs/design/ai-development.md"
  "docs/ai-handover.md" = "docs/guides/ai-handover.md"
  "docs/admin-user-design.md" = "docs/design/admin-user-design.md"
  "docs/asset-library.md" = "docs/guides/asset-library.md"
  "docs/backend-redesign.md" = "docs/design/backend-redesign.md"
  "docs/capabilities-and-reruns.md" = "docs/design/capabilities-and-reruns.md"
  "docs/commerce-ai.md" = "docs/guides/commerce-ai.md"
  "docs/commerce-pack.md" = "docs/guides/commerce-pack.md"
  "docs/commerce-v2-design.md" = "docs/design/commerce-v2-design.md"
  "docs/commercial-client-design.md" = "docs/design/commercial-client-design.md"
  "docs/commercial-launch-checklist.md" = "docs/guides/commercial-launch-checklist.md"
  "docs/infrastructure.md" = "docs/guides/infrastructure.md"
  "docs/long-text-context-video.md" = "docs/guides/long-text-context-video.md"
  "docs/long-text-video.md" = "docs/guides/long-text-video.md"
  "docs/mcp-runtime.md" = "docs/guides/mcp-runtime.md"
  "docs/production-updates.md" = "docs/guides/production-updates.md"
  "docs/production-workbench.md" = "docs/guides/production-workbench.md"
  "docs/public-user-deployment.md" = "docs/guides/public-user-deployment.md"
  "docs/qwen-image-editing.md" = "docs/guides/qwen-image-editing.md"
  "docs/qwen3-tts.md" = "docs/guides/qwen3-tts.md"
  "docs/reference-reconstruction.md" = "docs/guides/reference-reconstruction.md"
  "docs/run-details.md" = "docs/guides/run-details.md"
  "docs/scene-review-workbench.md" = "docs/design/scene-review-workbench.md"
  "docs/source-architecture.md" = "docs/design/source-architecture.md"
  "docs/source-start.md" = "docs/guides/source-start.md"
  "docs/stability.md" = "docs/guides/stability.md"
  "docs/tela-image-research.md" = "docs/archive/tela-image-research.md"
  "docs/tela-provider-evidence.md" = "docs/archive/tela-provider-evidence.md"
  "docs/video-dual-sampling.md" = "docs/guides/video-dual-sampling.md"
  "docs/video-postproc-incident-2026-12-06.md" = "docs/archive/video-postproc-incident-2026-12-06.md"
  "docs/video-postproc-runner.md" = "docs/guides/video-postproc-runner.md"
  "docs/ai-usability.md" = "docs/archive/ai-usability.md"
  "docs/package-submit-reconcile-plan.md" = "docs/superpowers/plans/package-submit-reconcile-plan.md"
  "docs/windows-node26-only-plan.md" = "docs/superpowers/plans/windows-node26-only-plan.md"
  "docs/workbench-reliability-plan.md" = "docs/superpowers/plans/workbench-reliability-plan.md"
  "docs/workbench-reliability-handoff.md" = "docs/superpowers/plans/workbench-reliability-handoff.md"
  # docs/plans/* 9 个同样加入映射（见下方注）
}
$keys = $map.Keys | Sort-Object { $_.Length } -Descending
$pattern = ($keys | ForEach-Object { [regex]::Escape($_) }) -join '|'
$exclude = @('docs/superpowers/plans/2026-12-11-docs-files-governance.md','docs/superpowers/specs/2026-12-11-docs-files-governance-design.md')
$files = git ls-files -co --exclude-standard
foreach ($f in $files) {
  if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { continue }
  if ($exclude -contains $f -or $f -like '.superpowers/*') { continue }
  $text = Get-Content -LiteralPath $f -Raw
  $new = [regex]::Replace($text, $pattern, { param($m) $map[$m.Value] })
  if ($new -ne $text) { Set-Content -LiteralPath $f -Value $new -NoNewline }
}
```

注：`docs/plans/` 下 9 个文件（`aac-export-notification-race`、`indexed-reads-size-pilot`、`private-source-qwen-admin`、`python-auth-private-pg`、`python-qwen-settings-private-patch`、`python-qwen-settings-read`、`python-qwen-settings-write-repository`、`python-run-queue-claim`、`staged-runtime-persistence`）加入 `$map`，键为 `docs/plans/<name>.md`，值为 `docs/superpowers/plans/<name>.md`。

- [ ] **Step 3: 修正被移动文档内部的相对链接**

逐文件改（只改链接目标，不改正文措辞）：

| 文件（新位置） | 原相对链接 | 新相对链接 |
| --- | --- | --- |
| `docs/design/source-architecture.md` | `./backend-redesign.md`（2 处） | `./backend-redesign.md`（同目录，不变） |
| `docs/design/source-architecture.md:143` | `[docs/backend-redesign.md](./backend-redesign.md)` | `[docs/design/backend-redesign.md](./backend-redesign.md)` |
| `docs/guides/source-start.md:7` | `../python_auth/README.md`、`../qwen_reader/README.md` | `../../python_auth/README.md`、`../../qwen_reader/README.md` |
| `docs/guides/video-postproc-runner.md:17` | `../examples/scenes/video-postproc-seedvr2.json` | `../../examples/scenes/video-postproc-seedvr2.json` |
| `docs/guides/video-postproc-runner.md:7` | `[蓝屏事件](video-postproc-incident-2026-12-06.md)` | `[蓝屏事件](../archive/video-postproc-incident-2026-12-06.md)` |
| `docs/guides/infrastructure.md:127` | `[稳定性加固说明](stability.md)` | 不变（两者同在 `docs/guides/`） |
| `docs/superpowers/plans/workbench-reliability-handoff.md:18-32` | `../server/...`、`../scripts/...`、`../README.md`、`../.env.example` | `../../../server/...`、`../../../scripts/...`、`../../../README.md`、`../../../.env.example` |
| `docs/superpowers/plans/workbench-reliability-handoff.md:32` | `[AI 验收约定](ai-development.md)` | `[AI 验收约定](../../design/ai-development.md)` |
| `docs/superpowers/plans/workbench-reliability-handoff.md:40` | `[运行详情语义](run-details.md)`、`[恢复与兼容边界](stability.md)` | `../../guides/run-details.md`、`../../guides/stability.md` |
| `server/ai/foundationGuide.ts:23` | `[AI开发规范](ai-development.md)` | `[AI开发规范](design/ai-development.md)`（生成物 `docs/ai-foundation.md` 随之更新） |
| `docs/archive/backend-foundation-2026-10-02.md:70` | 裸 `ai-development.md`（移动前即已失效） | 不改，报告为预存失效 |

- [ ] **Step 4: 更新 AI 生成物源并重新生成**

`server/ai/guideChangelog.ts` 第 262 行的字符串含 `docs/production-updates.md`（Step 2 的脚本已顺带改为新路径）。`server/ai/foundationGuide.ts` 第 23 行含裸链接 `[AI开发规范](ai-development.md)`，改为 `[AI开发规范](design/ai-development.md)`。检查两个源文件的 diff 都只改了路径。然后运行 `npm run docs:ai`，产出 `docs/ai-operator-changelog.md`、`docs/ai-foundation.md` 等生成物。检查 `git diff --stat -- docs/ai-operator-changelog.md docs/ai-foundation.md`，确认只出现这两处路径变化。

- [ ] **Step 5: 验证无旧路径残留**

```powershell
git -c core.quotepath=false grep -n -E "docs/(ai-development|ai-handover|admin-user-design|asset-library|backend-redesign|capabilities-and-reruns|commerce-ai|commerce-pack|commerce-v2-design|commercial-client-design|commercial-launch-checklist|infrastructure|long-text-context-video|long-text-video|mcp-runtime|production-updates|production-workbench|public-user-deployment|qwen-image-editing|qwen3-tts|reference-reconstruction|run-details|scene-review-workbench|source-architecture|source-start|stability|tela-image-research|tela-provider-evidence|video-dual-sampling|video-postproc-incident-2026-12-06|video-postproc-runner|ai-usability|package-submit-reconcile-plan|windows-node26-only-plan|workbench-reliability-plan|workbench-reliability-handoff|aac-export-notification-race|indexed-reads-size-pilot|private-source-qwen-admin|python-auth-private-pg|python-qwen-settings-private-patch|python-qwen-settings-read|python-qwen-settings-write-repository|python-run-queue-claim|staged-runtime-persistence)\.md"
```
Expected: 无输出（不含旧路径）。

- [ ] **Step 6: Commit**

```powershell
git add -A
git commit -m @'
docs: restructure docs into layered directories

Co-Authored-By: Claude Code <noreply@anthropic.com>
'@
```

### Task 2: `docs/README.md` 单一索引

**Files:**
- Create: `docs/README.md`

**Interfaces:**
- Consumes: Task 1 产出的稳定路径。
- Produces: 所有文档的可导航入口；Task 5 会检查其中的链接。

- [ ] **Step 1: 写 `docs/README.md`**

内容包括：
- 说明 5 层结构：`docs/` 根（仅生成物）、`guides/`（怎么做）、`design/`（架构/契约/设计）、`archive/`（历史）、`superpowers/plans/` 与 `specs/`（过程产物）。
- 分组列出 Task 1 移动后的**每一篇**文档的相对链接 + 一句话用途（标题可取自文档首行）。
- 单列一节"生成物（不要手编）"列出 5 个固定路径生成物，说明由 `npm run docs:ai` 生成。
- 指向 `../AGENTS.md`（归属规则）与 `../scripts/README.md`（脚本职责）。
- 所有链接用相对路径（从 `docs/README.md` 出发），因为 Task 5 会验证它们。

- [ ] **Step 2: 验证链接可解析**

```powershell
node -e "const fs=require('fs'),p=require('path');const t=fs.readFileSync('docs/README.md','utf8');for(const m of t.matchAll(/\]\(([^)]+)\)/g)){const u=m[1].split('#')[0];if(!u||/^(https?:|mailto:)/.test(u))continue;const f=p.resolve('docs',u);if(!fs.existsSync(f)){console.error('BROKEN',u);process.exitCode=1}}}"
```
Expected: 无 `BROKEN` 输出。

- [ ] **Step 3: Commit**

```powershell
git add docs/README.md
git commit -m "docs: add single entry index for documentation"
```

### Task 3: `scripts/check-docs-structure.mjs` 结构检查器

**Files:**
- Create: `scripts/check-docs-structure.mjs`
- Test: `scripts/check-docs-structure.test.mjs`
- Modify: `package.json`（新增 `docs:structure:check` 脚本，接入 `scripts/check.mjs` 的 static gates）

**Interfaces:**
- Consumes: Task 1 的目录结构、Task 2 的 `docs/README.md`。
- Produces: `docs:structure:check` npm 脚本；被 Task 6 的 `npm run check` 执行。

- [ ] **Step 1: 写失败测试 `scripts/check-docs-structure.test.mjs`**

测试必须覆盖（用临时目录或 mock `root` 参数，不触碰真实仓库）：
1. `docs/` 根有非法 `.md` 文件 → 报错；只有白名单 6 个 + 子目录 → 通过。
2. `docs/superpowers/plans/` 有新文件不带日期前缀 → 报错；旧文件白名单豁免。
3. `docs/README.md` 有指向不存在文件的相对链接 → 报错；链接都存在 → 通过。
4. 仓库根有游离 `.csv` 数据文件 → 报错；只有白名单文件 → 通过。

测试用 `node:test` + `node:assert/strict`，风格参照 `scripts/documented-workflow.test.mjs`。

- [ ] **Step 2: 运行测试确认失败**

```powershell
npm run test:file -- scripts/check-docs-structure.test.mjs
```
Expected: FAIL（模块未实现）。

- [ ] **Step 3: 实现 `scripts/check-docs-structure.mjs`**

签名：`export function checkDocsStructure(root: string) -> string[]`（返回错误信息数组，空数组表示通过）。CLI 入口直接调用并在有错误时 `process.exit(1)`，输出所有错误。
- 根文件白名单：`.env.example`、`.gitignore`、`.oxlintrc.json`、`AGENTS.md`、`README.md`、`index.html`、`package-lock.json`、`package.json`、`tsconfig.json`、`tsconfig.server.json`、`vite.config.ts`。
- `docs/` 根 `.md/.json` 白名单：`README.md`、`ai-foundation.md`、`ai-operator.md`、`ai-operator-changelog.md`、`ai-tools.md`、`ai-openapi.json`。
- 日期前缀规则：仅对 `docs/superpowers/plans/`、`docs/superpowers/specs/`、`docs/archive/` 下**不在旧文件白名单**的文件生效，正则 `/^\d{4}-\d{2}-\d{2}-/`。旧文件白名单 = Task 1 移动进来的 9+4+4 个无日期文件名（由设计文档分类清单派生，写成脚本内的常量数组，注释说明来源）。
- 链接检查：扫 `docs/README.md` 中所有 `](relative)`，跳过 `http(s):`/`mailto:`/纯 `#anchor`，`path.resolve(docs, relative)` 须存在。

- [ ] **Step 4: 运行测试确认通过**

```powershell
npm run test:file -- scripts/check-docs-structure.test.mjs
```
Expected: PASS。

- [ ] **Step 5: 接入 npm 脚本与 `npm run check`**

`package.json` scripts 新增 `"docs:structure:check": "node scripts/check-docs-structure.mjs"`。
`scripts/check.mjs` 的 `staticGates` 数组新增一项 `{ label: "docs:structure:check", script: "docs:structure:check" }`，同时更新第 74 行的 console.log 文案包含 `docs:structure:check`。

- [ ] **Step 6: 运行结构检查**

```powershell
npm run docs:structure:check
```
Expected: 无错误、退出码 0。

- [ ] **Step 7: Commit**

```powershell
git add scripts/check-docs-structure.mjs scripts/check-docs-structure.test.mjs scripts/check.mjs package.json
git commit -m @'
chore: add docs structure check to acceptance gates
Co-Authored-By: Claude Code <noreply@anthropic.com>
'@
```

### Task 4: `AGENTS.md` 归属规则 + `scripts/README.md`

**Files:**
- Modify: `AGENTS.md`（修订"工作树外写计划"为新规则；新增"文档与文件归属"一节）
- Create: `scripts/README.md`

**Interfaces:**
- Consumes: Task 1 的路径、Task 2 的索引、Task 3 的检查器。
- Produces: 可读的归属契约；`scripts/documented-workflow.test.mjs` 会校验 `AGENTS.md` 的文档路径与 npm 命令。

- [ ] **Step 1: 修改 `AGENTS.md`**

1. 将第 7 行"在工作树外写一份简短计划"改为"写一份简短计划到 `docs/superpowers/plans/`"。
2. 新增「文档与文件归属」一节，逐字覆盖设计文档第 88-95 行的全部规则（文档分层判定、命名日期前缀、仓库根白名单、AI 生成物固定路径、不建项目外文件夹、`npm run docs:structure:check` 自检）。
3. 把文中所有指向被移动文档的路径更新为 Task 1 的新路径（Task 1 的批量替换已处理，复核 `git diff -- AGENTS.md`）。

- [ ] **Step 2: 创建 `scripts/README.md`**

写一段简短说明：脚本按职责四类——smoke（`smoke-*.mjs`）、单元/契约测试（`*.test.mjs`、`test_*.py`）、运维/生命周期（语义名，如 `update-production.mjs`、`migrate_sqlite_to_pg.py`）、构建/检查（`build`/`check` 相关）。说明为何不物理分组（耦合 `package.json` 的 30+ 条命令与 `run-*.mjs` 的扫描路径），新脚本按命名约定落 `scripts/` 根。

- [ ] **Step 3: 验证 `documented-workflow` 测试**

```powershell
npm run test:file -- scripts/documented-workflow.test.mjs
```
Expected: PASS（AGENTS.md 引用的 `docs/design/ai-development.md`、`docs/guides/run-details.md` 等新路径都存在，新增的 `npm run docs:structure:check` 命令在 package.json 中存在）。

- [ ] **Step 4: Commit**

```powershell
git add AGENTS.md scripts/README.md
git commit -m @'
docs: document file ownership rules and script layout
Co-Authored-By: Claude Code <noreply@anthropic.com>
'@
```

### Task 5: README 主入口导航更新

**Files:**
- Modify: `README.md`（Task 1 已批量替换文档路径，本任务补一个文档导航段）

**Interfaces:**
- Consumes: Task 1 的路径、Task 2 的 `docs/README.md`。
- Produces: 从仓库根可直接跳到文档索引。

- [ ] **Step 1: 在 `README.md` 顶部或"代码入口"附近加一句文档导航**

追加一行：`完整文档索引见 [docs/README.md](docs/README.md)，文档归属与命名规则见 [AGENTS.md](AGENTS.md)。` 位置选在"项目目录与运行归档"标题之前或最后章节之后均可，保持不重复。

- [ ] **Step 2: 链接检查**

```powershell
node -e "const fs=require('fs');for(const f of ['README.md','docs/README.md']){const t=fs.readFileSync(f,'utf8');for(const m of t.matchAll(/\]\(([^)]+)\)/g)){const u=m[1].split('#')[0];if(!u||/^(https?:|mailto:)/.test(u))continue;const base=f.includes('/')?f.slice(0,f.lastIndexOf('/')):'.';const p=require('path').resolve(base,u);if(!fs.existsSync(p)){console.error('BROKEN',f,u);process.exitCode=1}}}}"
```
Expected: 无 `BROKEN`。

- [ ] **Step 3: Commit**

```powershell
git add README.md
git commit -m "docs: link root README to documentation index"
```

### Task 6: 全量验收

**Files:** 无（只读验收）

**Interfaces:**
- Consumes: 前 5 个 Task 的全部改动。
- Produces: 验收记录（写入 PR conversation，不在文件里）。

- [ ] **Step 1: 运行结构检查**

```powershell
npm run docs:structure:check
```
Expected: PASS。

- [ ] **Step 2: 运行 AI 契约漂移检查**

```powershell
npm run docs:ai:check
```
Expected: PASS（生成物与源一致）。

- [ ] **Step 3: 运行本地 CI**

```powershell
npm run ci:local
```
Expected: PASS（lint + node tests + python tests）。

- [ ] **Step 4: 运行完整检查**

```powershell
npm run check
```
Expected: PASS（build + lint + docs:ai:check + docs:structure:check + python tests + node tests + smokes）。失败时记录原因并停在失败门禁，不继续声称全绿。

- [ ] **Step 5: 复核最终 diff 范围**

```powershell
git status --short
git diff --stat origin/main...HEAD
```
Expected: 改动只涉及本次交付的文档/脚本文件；未验证项如实列出。
