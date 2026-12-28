# 契约门禁分级与 compat 历史兼容层退场规范

本文档定义 `zane-drama` 的 HTTP / MCP / 场景包契约门禁分级策略与 `compat` 历史兼容层的收敛准入、观测与下线流程，目标是在守住“AI / MCP 同源、契约零漂移”底线的同时，消除日常改动中的机械重复仪式感。

## 1. 适用范围

覆盖以下契约与生成物面：

- 后端操作注册表与导出：`backend/contracts/registry.py`、`backend/contracts/openapi.py`、`backend/contracts/package_mcp*.py`、`backend/domains/packages/extensions/`
- 契约生成物：`docs/ai-{foundation,operator,operator-changelog,tools,operations}.md` 与 `docs/ai-openapi.json`
- 代际契约门禁与预检：`backend/hotupdate/contracts.py`、`scripts/check.mjs`

## 2. 变更分级与验证矩阵

| 级别 | 典型场景（含 AIGC 与场景包改动） | 生成物同步方式 | 必须通过的门禁 | 发布方式 |
| :--- | :--- | :--- | :--- | :--- |
| **L0：非契约变更** | 内部实现重构、重试/调度优化、纯文档/注释/错误文案微调、未导出字段 | 无需改生成物；若改了 `backend/contracts/guide/*.md`，跑 `bun run docs:ai` 即可 | 文档类：`docs:structure:check`；常规代码：定向单测 + `bun run check:fast` | 常规合并发布 |
| **L1：向后兼容扩展** | 新增 HTTP 路由、新增带默认值的可选入参、响应新增字段、枚举向后追加、新增前端切流或可观测开关 | 直接跑 `bun run check:fast:fix`（自动先执行 `bun run docs:ai` 再跑静态门禁） | 定向单测 + `bun run check:fast:fix`（改前端时补 `bun run build`） | 常规合并发布；场景包内改动可走热更新 |
| **L2：破坏性变更 / 契约删减** | 删除或重命名 HTTP 路由 / 字段、可选改必填、收窄校验边界、变更 `POST /mcp*` 工具名或 `inputSchema`、修改长任务回执/计费/权限结构 | 同步执行 `bun run docs:ai` 并在 PR 中写清变更摘要、多入口边界与冷切换提醒 | 全量 `bun run ci:local` + `bun run ai:doctor` + 多入口边界单测 | **冷重启/版本切换发布**（不走热更新） |

## 3. 契约门禁降噪约定

1. **一键自愈优先于手工反复重跑**：修改 `backend/contracts/`、`backend/domains/*/routes.py` 或 `models.py` 后，直接使用 `bun run check:fast:fix`（等价于先执行 `bun run docs:ai` 再跑 `bun run check:fast`），避免因忘记同步 `docs/ai-*` 而打断校验。
2. **漂移报错必须给语义摘要**：`docs:ai:check` 在检测到 `docs/ai-openapi.json`、`docs/ai-operations.md`、`docs/ai-tools.md` 漂移时，应直接列出增删改的 `opId`、路径或 MCP 工具名，而不是仅报文件名不一致。
3. **实验性 AIGC 参数隔离**：尚未定型的模型推理超参（如临时采样/LoRA 调优参数）先收口在场景包 `inputValues` / `options` 或显式实验字段中验证，稳定后再提升为平台级强类型契约字段。

## 4. `compat` 历史兼容层准入与退场规则

### 4.1 准入红线（防债务回流）
- 业务包级输入兼容与旧字段别名统一声明在 `ExtensionContract.input_compatibility`，禁止回写进平台通用校验逻辑。
- 新增临时兼容路由或别名必须在定义处注明负责人、到期日与追踪 PR/Issue：
  `# compat-sunset: owner=<handle> expires=YYYY-MM-DD tracking=#<id>`

### 4.2 四层分层治理与退场顺序

| 优先级 | 分层 | 范围 | 退场路径 |
| :--- | :--- | :--- | :--- |
| **P0** | Layer 1：story25 旧 MCP 兼容域 | `backend/domains/compat/`（8 个旧工具名） | 加 `ZANE_ENABLE_STORY25_COMPAT` 开关 + `compat.story25.hit` 告警日志 → 观察 7–14 天零命中 → 整目录物理删除（L2 冷切换） |
| **P1** | Layer 2：业务域重复 `*_compat` 路由别名 | `list_admin_packages_compat`、`preview_run_rerun_compat`、`read_asset_version_preview_compat` | 前端先切到正式路由（L1）并上线 → 删除后端 3 个重复路由别名与更新单测/文档（L2 冷切换）；其余 12 个仍作为前端唯一主入口的 `*_compat` 路由按主路由维护，切窗时再正名 |
| **P2** | Layer 3：场景包输入兼容策略与退役标签 | `extensions/drama.py`、`extensions/story_video.py` | 补齐兼容命中观测后按包版本逐项移除零命中别名与退役动作标签 |
| **P3** | Layer 4：`compatibilityOnly: true` 退役能力节点 | `src/lib/contracts/capabilities.ts` 及旧兼容样例 | 先查生产 PostgreSQL 确认活跃草稿与发布快照零引用，再移入归档或清理 |
