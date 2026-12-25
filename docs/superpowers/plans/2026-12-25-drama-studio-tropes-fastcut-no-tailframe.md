# 2026-12-25 `drama_studio` 编剧套路升级与默认关闭尾帧衔接计划（v3.3.4 / v0.13.5）

## 背景与目标
根据《穿书恶毒女配推文片》第1集实际迭代反馈，本次改动实现两件事：
1. **升级工坊编剧规则与导演风格预设（`drama_studio v3.3.4`）**：
   - 固化「剧情慢 × 分镜快」双轨节奏（单核微冲突跨 3–4 段深挖，每段 9–10 秒优先 3 个同空间硬切镜头）；
   - 固化「高频交锋对白 + 非 BGM 真实气氛声场」约束（每段 2–3 句短促对白/OS、≤2 名说话人、严禁同镜内开口与闭嘴 OS 冲突，强制写清物理环境音与群像声场）；
   - 将短剧/漫剧 5 套高留存经典套路沉淀至默认规则与 `PAYOFF_TYPE_LIBRARY`；
   - 收尾 PR #285 非阻塞评审项：收紧 `DISPOSABLE_NPC_RE`（捕获 `围观群众`/`围观弟子` 并避免长名角色误判），以及 `inspect.mjs` 无 `storyboard.boards` 回退路径透传 `panel_count`。
2. **默认关闭尾帧衔接（`inherit_prev_last_frame` 默认 `false`）**：
   - 短剧快切以角色定妆、场景与本段分镜图为主锚，默认不将上一段尾帧注入参考图；
   - 仍保留显式 `inherit_prev_last_frame=true` 与 `prev_frame_mode="first_frame"`（未显式设为 `false`）的连续单镜头尾帧衔接能力；
   - 同步更新 `package.json` schema/description、`admin-ui` 重拍弹窗默认勾选状态与相关测试。

## 改动文件范围
- `docs/superpowers/plans/2026-12-25-drama-studio-tropes-fastcut-no-tailframe.md`
- `scene-packages/drama_studio/lib/format_standards.mjs`
- `scene-packages/drama_studio/lib/director.mjs`
- `scene-packages/drama_studio/lib/actions/inspect.mjs`
- `scene-packages/drama_studio/lib/actions/produce.mjs`
- `scene-packages/drama_studio/package.json`（`3.3.3` → `3.3.4`）
- `scene-packages/drama_studio/admin-ui/index.html`
- `scene-packages/drama_studio/admin-ui/app.mjs`
- `scene-packages/drama_studio/test/drama-studio.test.mjs`
- `scene-packages/drama_studio/test/v4-coherence-quality-agent.test.mjs`
- `package.json`（`0.13.4` → `0.13.5`；按需同步 `bun.lock` 与 5 个 AI 契约文档）

## 验证方式
- `bun test scene-packages/drama_studio/test/`
- `bun run ci:local`（包含 `worktree:check`、`typecheck`、`lint`、`docs:ai:check`、`docs:structure:check`、`test:python` 与 Bun 单测）
- 合并部署后通过 `GET /api/health` 与只读 `produce_segment(dry_run=true)` 核验上线结果（不触发付费 GPU 生成）。

## 风险与边界
- `prev_frame_mode="first_frame"` 未显式传 `inherit_prev_last_frame=false` 时仍保留 I2VA 尾帧硬锁，兼容既有工作流。
- `promptMode="replace"` 仍完整绕过内置编剧规则。
- 若 `drama_studio/package.json` 变更触发 AI 契约漂移，通过 `bun run docs:ai` 统一重生成，不手工编辑契约文档。
