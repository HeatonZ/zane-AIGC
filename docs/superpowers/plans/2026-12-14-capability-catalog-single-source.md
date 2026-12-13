# 能力目录单源约束计划

## 范围

- 保持 `GET /api/v1/capabilities` 响应结构、七项核心能力执行集合、前端首屏 builtin 目录和加载后的目录替换行为不变。
- 为后端执行能力清单、后端目录 metadata 的 ID 集合、前端 builtin 中的核心 ID 集合建立一致性校验，并让展示字段漂移由测试显式固化，而不是静默分叉。
- 不改 API 字段、不改运行时行为、不删除兼容 builtin、不动旧 `comfyui.*` 410、`core.comfyui` 兜底、worker 循环、`queue.py` 持久化、Rust 与生产配置。

## 做法

1. 先提交本计划，从最新 `origin/main` 的独立 worktree 创建指向 `main` 的 Draft PR，并确认与第一批架构清理 PR 相互独立。
2. 先添加会失败的跨端一致性测试和回归测试：后端核心 ID/metadata/目录装配测试，以及前端 builtin、加载目录和 usage 回填测试；运行针对性测试确认 RED。
3. 以最小、编译期与测试期约束消除漂移：共用核心 ID 定义或集合校验；对重叠的展示字段明确“后端执行目录为空 schema、前端 builtin 负责编辑展示”的边界，并用测试锁定该契约。
4. 保留现有 HTTP 响应形状与客户端替换逻辑，不把前端编辑 schema 写入后端返回，不迁移历史场景。

## 验证方式

- 新增测试先跑出 RED，实施后跑出 GREEN；测试放在现有 Bun/Python 测试发现路径中。
- 运行针对性测试、`bun run test:python`、`bun run typecheck` 与 `bun run ci:local`，逐项记录真实退出码。
- 冒烟采用纯逻辑测试/导入：确认七项核心目录装配、前端首屏目录与加载后 usage 回填正常；不访问线上端口、生产库或真实浏览器，属于逻辑级验收而非业务验收。
- 独立 `bun run build` 若再次遇到本机 `dist` EPERM，按环境问题如实标注；`ci:local` 本身不含 `build`。

## 风险

- 后端目录当前只返回空的 `inputs`/`outputs`/`config`，前端 builtin 承担编辑展示 schema；若尝试把两者合并为运行时单一对象会改变行为，因此本次只约束重叠 ID 与契约边界。
- 前端 builtin 还包含兼容旧步骤的非核心能力，不能按七项核心 ID 直接删减；校验必须只作用于两者重叠的核心集合。
- `core.comfyui` 等项目的 description 在当前实现中确实不同；测试只固化当前职责边界，不在本次改写线上可见文案。