# AI 文档 MCP 入口按 extension contribution 分组实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 `docs/ai-tools.md` 的运营 MCP 入口按 extension contribution 逐个生成 endpoint、工具表和入口说明，移除文档生成器对短剧入口的硬编码。

**Architecture:** 只改 `backend/contracts/ai_docs.py` 的 `render_mcp_tools`。contributions 仍来自默认扩展 registry；每个 contribution 输出自己的小节，工具取该 contribution 的 `tool_names`（排序），说明取 `OperationRegistry` 中同名操作的 `summary`；小节说明取现有 `doc_note`（去掉表格装饰），不新增契约字段，不改 MCP 路由或工具描述。

**Tech Stack:** Python 3 + `unittest`；Bun 脚本只负责调用生成器与门禁。

**Spec:** `F:/code/brain/inbox/alma/2026-12-28-g-business-platform-separation-recon.md` §A1 与「建议的 5 个独立小 PR」PR1 行；任务单 2026-12-28 G/A1。

## Global Constraints

- 只做 A1：不做 A2/A3/B1/B2，不迁移动作标签、导出 handler、输入校验或结果证明。
- 不新增或修改 extension 契约字段；不猜 header 语义，不新增结构化凭据元数据。
- 不改工具描述、不手工编辑 `docs/ai-*`、不改现有 MCP contract-surface 基线 digest。
- 不升版本、不合并、不部署；不访问 8799/8800 或生产数据。
- base：`d5bde3625cf3fc449802f02e573977170f9c713a`（`origin/main`，0.15.53）；若实际推进则记录新 base，不自行升版本。
- 隔离 worktree：`F:/code/zane-drama/.worktrees/g-docs-contribution`，分支 `feat/g-docs-contribution`。
- Python 门禁使用 `ZANE_PYTHON=F:/code/zane-drama/.local/v2-real-venv/Scripts/python.exe`。

## 验收契约（输入 → 可观察结果）

1. 默认 registry（当前只有一个短剧 contribution）→ `docs/ai-tools.md` 仍包含 `POST /mcp/admin/drama-episodes` 小节，恰好列出该 contribution 的 5 个工具，且每个工具说明与 `OperationRegistry.summary` 一致。
2. 两个不同 endpoint 的 contribution（测试注入）→ 每个 endpoint 各有自己的 `## \`POST ...\` 运营工具（N）` 小节和工具表，A 的工具不出现在 B 的表里，反之亦然。
3. 零 contribution（测试注入空 registry）→ 生成文本不出现 `drama-episodes`、`分集` 或任何运营工具小节；`POST /mcp` 基础工具与场景包动态说明仍在。
4. 两个 contribution 声明同名工具 → 该工具在每个入口各出现一次（总计 2 行），不跨入口去重或合并。
5. 同一输入重复生成 → `render_ai_contracts()` 两次结果逐字节相同；现有 package MCP contract-surface 基线 digest 测试保持通过。

## 边界矩阵

| 入口 | 输入态 | 现在怎样 | 应该怎样 | 本 PR 覆盖 |
| --- | --- | --- | --- | --- |
| `render_mcp_tools`（唯一生成入口，无 HTTP/MCP 包装） | 默认 registry，1 个 contribution | 单个硬编码短剧小节，工具为全局并集 | 按该 contribution 输出小节 | 是（现有契约测试 + 新默认小节测试） |
| 同上 | 2 个不同 endpoint | 并集全部塞进硬编码短剧小节 | 两个小节各自成表 | 是（fake registry） |
| 同上 | 0 个 contribution | 仍输出空的硬编码短剧小节和凭据说明 | 不输出运营小节，不出现短剧标题 | 是（fake registry） |
| 同上 | 2 个 contribution 同名工具 | 全局 `set` 去重，只剩一行 | 每个入口各一行 | 是（fake registry） |
| 同上 | `doc_note` 为空或带表格尾部 `\|` | 不参与小节正文 | 空则不输出说明行；带装饰则清洗后输出 | 是（fake registry 空 note） |
| 同上 | `registry=None`（无操作摘要） | 说明列为 `-` | 保持 `-`，不抛错 | 是（现有行为，新测试覆盖 fake A/B） |
| 同上 | 同一输入重复调用 | 确定但未断言 | 逐字节相同 | 是（整份生成物重复渲染） |
| 生成物门禁 | `docs:ai:check` / `docs:structure:check` / `lint` | N/A | 全绿 | 是（Task 5） |
| MCP 路由与工具面 | 所有入口 | N/A | 不变 | 是（现有 contract-surface digest 测试） |

## Review Focus

- 零 contribution 时仍写出硬编码短剧小节（最可能漏掉的回归）。
- 两个 contribution 仍共用全局并集或全局 summary 表，导致工具串入口。
- 同名工具被 `set` 去重，表面每个入口有表但内容错误。
- `doc_note` 的表格装饰（` |`）被原样写进小节正文，生成格式坏掉。
- 生成器改动意外改动工具描述或 MCP contract-surface digest。

## 开工前 3 分钟自检

- 这次解决：文档生成器把任意运营 contribution 都归到短剧入口标题。
- 明确不做：A2/A3/B1/B2、工具描述、契约字段、生成物手编、版本号、合并/部署。
- 验收 3–5 条：见上「验收契约」。
- 必须保持不变：基础工具表、场景包动态说明、入口汇总表列、短剧 5 个工具说明、package MCP digest。
- 假设首版被 BLOCK 的最可能原因：
  1. 零 contribution 仍出现短剧小节 → 用空 registry 测试抓；
  2. 两个 endpoint 仍共用并集/表 → 用两 endpoint fake registry 抓；
  3. 同名工具被跨入口去重 → 用同名工具计数与分节断言抓。
- 风险等级：B（单文件生成逻辑 + 单测，已有生成物契约测试；不改 HTTP/MCP 路由、DB、权限或发布链路）。
- 仓库 / base / 当前 head：`HeatonZ/zane-AIGC` / `d5bde3625cf3fc449802f02e573977170f9c713a` / worktree 分支待首个提交。
- 关键测试改前会红：空 registry 与两 endpoint 测试在现实现下会因硬编码短剧小节失败，不是导入或语法错误。
- 变异计划：还原为全局并集 → 两 endpoint/同名测试红；固定写短剧 header → 两 endpoint 测试红；删除零贡献分支（若实现有）→ 零贡献测试红；把 `doc_note` 原样写入 → note 清洗测试红。
- 环境、字节、部署约束：`docs:ai` 会写 `docs/` 与仓库外 scratch；不碰生产。
- 仍未知：整份 `render_ai_contracts()` 两次构建是否逐字节稳定；Task 2 的确定性测试会直接给出答案。

## 文件结构

- Modify: `backend/contracts/ai_docs.py` — 只改 `render_mcp_tools` 的运营工具分组与说明来源。
- Modify: `scripts/test_backend_ai_docs_contract.py` — 修 helper 的硬编码 `operator_episode.TOOLS`，新增 fake contribution 分组、零贡献、同名工具、说明清洗、确定性与默认小节测试。
- Modify: `docs/ai-tools.md` — 由 `bun run docs:ai` 重新生成，不手编。
- Modify: `docs/README.md` — 计划索引。
- Create: `docs/superpowers/plans/2026-12-28-g-docs-contribution.md` — 本计划。

## Task 1: 计划与 Draft PR

**Files:**
- Create: `docs/superpowers/plans/2026-12-28-g-docs-contribution.md`
- Modify: `docs/README.md`

- [ ] **Step 1: 写本计划并加入 `docs/README.md` 计划索引**
- [ ] **Step 2: 运行 `bun run docs:structure:check`，期望 exit 0**
- [ ] **Step 3: 提交计划，推送分支，以 `main` 为目标创建 Draft PR**

```bash
git add docs/README.md docs/superpowers/plans/2026-12-28-g-docs-contribution.md
git commit -m "docs(plans): A1 MCP docs grouped by extension contribution"
git push -u origin feat/g-docs-contribution
gh pr create --draft --base main --head feat/g-docs-contribution \
  --title "docs(ai): group MCP operator docs by extension contribution (A1)" \
  --body-file <(cat <<'EOF'
...PR body...
EOF
)
```

## Task 2: 红测

**Files:**
- Modify: `scripts/test_backend_ai_docs_contract.py`

**Interfaces:**
- Produces: `_contribution(endpoint, tools, doc_note=...) -> AdminMcpContribution`；`_registry_with(*contributions) -> ExtensionRegistry`；`_operator_section(text, endpoint) -> str`。测试通过 `patch("backend.domains.packages.extensions.get_default_extension_registry", return_value=registry)` 驱动现实现。

- [ ] **Step 1: 用真实 `AdminMcpContribution` / `ExtensionContract` / `ExtensionRegistry` 构造 fake registry helper**

```python
def _contribution(endpoint, tools, *, doc_note="测试运营工具 |"):
    return AdminMcpContribution(
        endpoint=endpoint,
        path_prefixes=("/api/test/",),
        tool_names=frozenset(tools),
        scoped_tools=lambda ctx: frozenset(tools),
        resolve_key=lambda value: None,
        key_header="x-test-key",
        doc_source="test.TOOLS",
        doc_note=doc_note,
        register_operations=lambda *args: None,
    )


def _registry_with(*contributions):
    return ExtensionRegistry(
        ExtensionContract(package_ids=(f"pkg_{index}",), admin_mcp=contribution)
        for index, contribution in enumerate(contributions)
    )
```

- [ ] **Step 2: 写分组与同名工具测试**

`test_each_contribution_renders_its_own_tool_table`：A endpoint 工具 `{"alpha_tool", "shared_tool"}`，B endpoint 工具 `{"beta_tool", "shared_tool"}`；分别取小节，断言 A 含 `alpha_tool`/`shared_tool` 不含 `beta_tool`，B 反之。
`test_shared_tool_name_is_not_merged_across_endpoints`：两个 contribution 都只含 `shared_tool`；断言全文 `| \`shared_tool\` |` 恰为 2 行，且两个小节各 1 行。

- [ ] **Step 3: 写零贡献与说明清洗测试**

`test_zero_contributions_render_no_drama_operator_section`：`contributions=()`；断言 `drama-episodes`、`分集`、`运营工具（` 均不在文本中，`POST /mcp` 基础工具与场景包小节仍在。
`test_operator_section_uses_contribution_doc_note`：`doc_note="测试凭据说明 |"`；断言小节正文含 `测试凭据说明`，不含 `|` 尾巴；`doc_note=""` 时该小节不出现空说明行（标题后直接空行接表头）。

- [ ] **Step 4: 写默认小节与确定性测试**

`test_default_contribution_section_lists_its_tools`：用真实 `self.documents["docs/ai-tools.md"]`，对 `get_default_extension_registry().admin_contributions()` 每个 contribution 断言小节存在，且该小节内每个 `tool_names` 都有 `| \`name\` |` 行。
`test_render_ai_contracts_is_byte_identical_across_runs`：`render_ai_contracts()` 再跑一次，断言与 `self.documents` 完全相等。
`test_default_operator_rows_keep_registry_summaries`：从 `docs/ai-openapi.json` 的 `x-zane-operations` 取 `mcpTool -> summary`，断言默认短剧小节每行说明与 summary 一致。

- [ ] **Step 5: 修 `_mounted_tool_names` helper**

去掉 `from backend.domains.packages.operator_episode import TOOLS`，改为从默认 registry 的 `admin_contributions()` 汇总 `tool_names`，保持 base + operator 的断言口径。

- [ ] **Step 6: 运行定向测试，确认业务红**

```powershell
$env:ZANE_PYTHON="F:/code/zane-drama/.local/v2-real-venv/Scripts/python.exe"
bun run test:file -- scripts/test_backend_ai_docs_contract.py
```

期望：分组、零贡献、同名工具测试失败在「短剧小节/并集/去重」断言，不是 TypeError 或导入失败。

## Task 3: 实现按 contribution 分组

**Files:**
- Modify: `backend/contracts/ai_docs.py:116-183`

- [ ] **Step 1: 删除 `operator_names` 全局并集与硬编码小节**

保留 `admin_rows` 入口汇总表、base tool 表、场景包动态说明；运营部分改成对 `contributions` 的循环。

- [ ] **Step 2: 每个 contribution 输出独立小节**

```python
for contribution in contributions:
    note = _contribution_doc_note(contribution)
    lines.extend([
        "",
        f"## `POST {contribution.endpoint}` 运营工具（{len(contribution.tool_names)}）",
        "",
    ])
    if note:
        lines.extend([note, ""])
    lines.extend(["| 工具 | 说明 |", "| --- | --- |"])
    for name in sorted(contribution.tool_names):
        lines.append(f"| `{name}` | {_table_cell(summaries.get(name))} |")
```

- [ ] **Step 3: 新增 `_contribution_doc_note`**

```python
def _contribution_doc_note(contribution: Any) -> str:
    """Return the contribution's own note without its markdown table decoration."""
    return str(getattr(contribution, "doc_note", "") or "").strip().rstrip("|").rstrip()
```

- [ ] **Step 4: 运行定向测试，期望全绿**

```powershell
$env:ZANE_PYTHON="F:/code/zane-drama/.local/v2-real-venv/Scripts/python.exe"
bun run test:file -- scripts/test_backend_ai_docs_contract.py
```

## Task 4: 重新生成并核对生成物

**Files:**
- Modify: `docs/ai-tools.md`

- [ ] **Step 1: 运行 `bun run docs:ai`，只让生成器改写 `docs/ai-*`**
- [ ] **Step 2: 检查 diff：只允许 `docs/ai-tools.md` 的运营小节结构/入口说明变化；工具名与 5 条说明不变；其他 5 个生成物不变**

```bash
git diff --stat -- docs/ai-*.md docs/ai-openapi.json
git diff -- docs/ai-tools.md
```

- [ ] **Step 3: 运行 `bun run docs:ai:check`，期望 exit 0**

## Task 5: 门禁与证据

- [ ] **Step 1: 定向测试**

```powershell
$env:ZANE_PYTHON="F:/code/zane-drama/.local/v2-real-venv/Scripts/python.exe"
bun run test:file -- scripts/test_backend_ai_docs_contract.py
```

- [ ] **Step 2: digest 回归**

```powershell
$env:ZANE_PYTHON="F:/code/zane-drama/.local/v2-real-venv/Scripts/python.exe"
bun run test:file -- scripts/test_backend_package_mcp_contract_surface.py
```

- [ ] **Step 3: 静态与文档门禁**

```powershell
$env:ZANE_PYTHON="F:/code/zane-drama/.local/v2-real-venv/Scripts/python.exe"
bun run lint
bun run docs:ai:check
bun run docs:structure:check
```

- [ ] **Step 4: 变异验证（每个变异后还原并核对无残留）**

1. 把运营小节 header 改回固定 `drama-episodes` → 两 endpoint 测试红。
2. 把工具循环改回全局并集/去重 → 同名工具测试红。
3. 零贡献时不输出小节改为无条件输出 → 零贡献测试红。
4. `doc_note` 原样写入（不去 `|`）→ 说明清洗测试红。

- [ ] **Step 5: 最终候选跑 `bun run ci:local`（B 级要求）**

- [ ] **Step 6: 更新 PR 描述：风险等级、验收、反例、变异证据、未验项、tested SHA；推送后记录精确 head**

## Self-Review

- Spec coverage：A1 的「逐 contribution 输出 endpoint/工具/说明」「保留通用入口说明」「不新增契约字段」均有 Task 3 覆盖；PR1 验收的五条各有测试。
- Step scan：每个 step 都有单一动作和可检查结果；没有「处理边界」这类空步骤。
- Type consistency：`_contribution_doc_note` 接收带 `doc_note` 的 contribution；测试 helper 使用真实 `AdminMcpContribution`，字段与契约一致。
- Review Focus：五条均映射到 Task 2 的测试。
- Proportion：计划描述决策与测试，不转录实现全文。
