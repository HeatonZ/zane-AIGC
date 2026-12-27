# Package input validation BLOCK 修复计划与报告

> **For agentic workers:** 使用 `superpowers:executing-plans`，本轮由实现者执行，独立 reviewer 由用户后续 resume；禁止自行 APPROVE。

**Goal:** 在 PR #352 的原分支修复 pre-admission 绕过、递归 schema 校验和输出错误安全透传。

**Architecture:** 外部 HTTP 用户/管理员与 package MCP 共用 service 校验；显式包字段兼容清单只在顶层输入执行，递归与输出严格校验。输入非法时禁止 orphan sweep、建 run、预扣积分或启动 worker；返回成功形状不变。

**Tech Stack:** Python venv（直接命令 `-B`）、Bun、MemoryRepo、ASGI HTTP、磁盘临时 manifest。

**Spec:** 用户本轮 A–E 硬约束与 PR #352 评论 8117404018。

## Global Constraints

- 基点 `c20c19c5a543f90e5ecf2df6a802b8c04da6cb12`；base `4bc626d6f2b330ddda464861375d700a2ef8678f`；短期分支 `feat/package-input-validation`，PR 仍为 Draft。
- 限定 `input_validation.py`、packages service、package MCP、相关测试及此报告/必要文档索引；不改工具投影/sha256 基线。
- 首轮修复保留已 push 的 0.15.46；后续按用户要求 fresh rebase 并重新定版，当前候选规则见「Fresh base 续修」。保留原实现者 tmp，仅清理本轮及此前 BLOCK 修复中可确认归属的副本。不 merge、不部署、不访问 8799/8800。
- 变异仅隔离副本；逐组 cp 备份、cp 还原、sha256 核对，禁止 git checkout --。无变异时运行全量 Python、ci:local，并在 committed exact head 再验证。
- `backend/core/errors.py` 在 `backend/hotupdate/policy.py:22` 的保护清单中，不修改它或清单。公开 HTTP redact 仍移除 details：本轮不能宣称公开 HTTP/MCP 详情完全一致。

## Review Focus / 验收契约

1. 缺省 drama action、native alias 缺字段、未知 action → 400/PACKAGE_INPUT_INVALID，无 run/积分/worker/orphan sweep；合法邻域保持成功。
2. optional 显式空白/null/NaN/Inf → 按声明拒绝；真正 absent 合法。未声明 type 不臆造 string，仍执行 enum/required/bounds/properties/items。
3. 数字字符串只允许 drama_studio.target_seconds；JSON 字符串只允许已证实字段 dialogue；ratio 缩写只允许已声明包字段的唯一精确前缀。嵌套和输出不得转换。
4. 从磁盘加载 outputs 声明，错误 worker envelope/result/output → failed，snapshot 和 MCP 保留安全 path/type/code/outcome/recovery，不泄露任意 ApiError.details。
5. 管理员真实 HTTP 非法矩阵必须 kill 只移除管理路由 opt-in 的变异；所有旧断言保留，只有任务明确收紧的 unknown action/缺 result 成功断言改为拒绝。

## Tasks

### 1. 红测与输入修复

**Files:** `scripts/test_backend_package_input_validation.py`、`backend/domains/packages/input_validation.py`、`backend/domains/packages/service.py`、`backend/contracts/package_mcp.py`。

- [ ] 增加行为测试：管理员/用户缺省与未知 action、rebuild_episode 缺 episode_no、optional 类型空白/null、仅窄 allowlist 转换、递归 bounds/enum、无 type、orphan sweep spy。
- [ ] 原实现运行，记录实际失败数与断言（不以源文件子串断言替代）。
- [ ] 实现 action 明确默认/别名，拒绝未知 catalog action；optional 只因 absent 跳过；严格递归声明；MCP 保留 null；orphan sweep 后移。
- [ ] 定向测试通过。

### 2. 返回契约与安全错误

**Files:** 同上，不触碰 protected errors.py。

- [ ] 红测缺 result/显式 null、outer 不可序列化、严格 outputs、磁盘 manifest integration、service/MCP details 白名单透传与任意 details 泄漏反例。
- [ ] 必须 result object，worker envelope 可 JSON 序列化；outputs list（及 object schema）递归严格校验；failed snapshot/MCP 透传安全结构。
- [ ] 定向与既有 MCP/service 回归通过。

### 3. 变异、提交与 exact head 验证

- [ ] 隔离副本至少七组：admin only opt-in、orphan 顺序、泛化 numeric、unknown/default action、enum、nested bounds、output validation；逐组记录 kill 及恢复哈希。
- [ ] 无变异工作树全量 Python 与 ci:local；报告实际 test counts/skips/failures。
- [ ] commit/push 后在精确 SHA 重跑全量与 ci:local，PR Conversation 记录 SHA 与证据，保持 Draft，不发布 APPROVE。

## 核实依据与兼容清单（实施中）

- `scene-packages/drama_studio/index.mjs:55–61`：缺省 run_segment；native handler aliases 来自同文件 24–52，显式映射到 manifest 已存在的 canonical action，不改目录。
- 数字：仅 `drama_studio.target_seconds`；原 `scripts/test_backend_scene_packages.py:402,484` 两次调用传 `"4"`。
- JSON：仅 `drama_studio.dialogue`；produce 的 explicit-empty parser 保留 `"[]"` 语义；其余字段未获转换证据，不泛化。
- ratio：`drama_studio.ratio`、`story_video.ratio`、`story_video.cover_ratio`；各自 manifest 的 select options，按完整 ratio token 匹配（不是 startswith 猜测），仅唯一命中转换。
- `backend/js_worker/runner.mjs:601–640`：run_package 永远返回 `{result: ...}`，与 task hook 的 `result:null` 协议不同。
- `backend/domains/packages/operator_episode.py:67–68,86–111`：brief/director_notes 为 string；ledger 内部路径保留原范围，不引入新 enforce 开关。

## 实施结果与裁定

- action 目录按 MCP 优先、stage 补充，已有条目的作用域不变；43 个真实 MCP action 的 required 投影回归保留。缺省 `drama_studio` → `run_segment`，`story_video` → `create_story_video`。未知 catalog action 明确 PACKAGE_INPUT_INVALID，不再返回空 required 集合。
- native alias：rebuild_episode→assemble_episode、adapt_source→adapt_long_text、audit_story→review_story、design_plan→design_short_video、produce_segment→run_segment。generate_assets 本来就在 MCP catalog；design_visual_assets 是 stage catalog 的真实 action，按自身 series/ratio required 验证，不冒充 generate_assets 的 series/episode_no。**Ruling:** 以磁盘 manifest 的实际条目与入口绑定为准，不重写工具投影。
- optional 字段只有 absent 可跳过。显式 null 保持 actualType=null；空白数值/boolean/object/array/json/select/media 均拒绝；optional text/string 仍按其 string/enum/length 声明（无 minLength 的空串没有被强制设成 required）。
- 未声明 type 不默认 string；enum 支持 JSON 基本类型，bool 不等价于整数。min/max 与 minimum/maximum、字符串长度、数组长度、properties/items/object required list 递归；NaN/Inf 与不可 JSON 序列化值拒绝。嵌套与输出不转换。
- JSON 字符串只允许 drama_studio.dialogue，保留原文（含旧 `"[]"`）；其余 JSON 字段没有调用证据，拒绝字符串。数字只允许 drama_studio.target_seconds 的严格数字文本，无空白包裹、单位、科学计数/hex 等泛化转换。
- ratio/cover_ratio 仅上述三项清单，完整 token 与 option 的空格前 token 相等且唯一才归一化；未知/部分/模糊 prefix 拒绝，完整 option 原样合法。
- 返回 envelope 必须 object、JSON 可序列化并存在 result；result 必须 object。真实 worker run_package 永远有 result，不能用 task hook 的 result:null 当 run 成功形状。成功 snapshot/result 不变。磁盘临时 package.json 的 outputs list + 错类型 worker 集成测试证明 loader/service 串通。
- service failed snapshot 与 `_run_result_envelope` 对 PACKAGE_OUTPUT_INVALID 透传安全 details/outcome/recovery。MCP catch 仅两个 package validation code 可透传，字段路径校验、类型/issueCode 白名单、expected 类型/边界类别白名单、issues message 重建；任意 details、自由 expected、password 等不透传。enum public expected 只保留 `one of declared options`，不是复制任意 schema 文本。
- orphan sweep 移至输入校验之后；管理员/用户真实 HTTP 矩阵断言无 run、reserved=0、余额未变、worker=0、orphan spy 未调用。没有新增旁路开关；原内部 ledger 调用 scope 保留。
- **Ruling:** 原测试注释称 operator brief 是 object 与当前 SegmentRetake 不符，纠正为受限字符串；保留外部对象输入非法的旧断言。真实内部路径仍由现有 operator 契约/fence 约束。
- **Ruling:** 明确收紧的缺 result 成功断言、未知 action 空 tuple、MCP drop-null 的 actualType=missing 改为任务要求的拒绝/null；其余旧断言和工具 sha256 常量未降低。

## 红测与实际验证

本轮直接 Python 命令统一使用 `ZANE_PYTHON=F:/code/zane-drama/.local/venv/Scripts/python.exe` 与该解释器 `-B -m unittest`；Bun runner 注入同一 ZANE_PYTHON。工作树测试期间无变异（变异只在 tmp 独立副本）。

- 首轮新测试在原实现上：30 tests，45 failures + 11 errors；其中含 assertRaises/subTest 测试写法导致的二次错误，修正后不拿该数字作唯一承重证据。
- 重新 `git archive c20c19c5a543f90e5ecf2df6a802b8c04da6cb12` 到独立 `tmp/red-root`，覆盖最终测试文件，**31 tests，83 failures + 5 errors，exit 1**。errors 来自旧实现拒绝合法 enum/ratio/无 type 邻域，不是导入/环境失败。failures 包括 action 空集、HTTP 200 建 run、optional 空值接受、泛化 number、缺 result、输出字符串接受、arbitrary details 泄漏。子测试失败数不是失败测试方法数；同矩阵后续状态污染会增加失败数，不拿数量代替具体承重用例。
- 新增合法 native alias/default 用例先红：1 test，2 errors（design_visual_assets 被误拒 + story default 未识别）；修复后绿。
- 自由 expected 泄漏反例先红：1 test，1 failure（secret 出现在 MCP details），白名单后绿。
- focused validation：31 tests，OK；包相关定向集合（validation、MCP、contract_surface、layering、scene_packages、admin_owner_episodes、admin_package_runs）：110 tests，OK，0 skipped。
- 完整 Python：1034 tests，OK (skipped=1)，0 failures/errors；`ci:local` exit 0，typecheck/lint/worktree/docs:ai/docs:structure/test:python 全 `[ok]`；Bun 367 pass / 0 fail / 2635 expect calls / 42 files。
- `docs:structure:check` passed；AST 对比 base 的 BASELINE 常量相等；PROTECTED_BACKEND_FILES 与变更交集为空。
- 以上完整/ci 是提交前候选的实跑，不标成已提交 SHA；**提交后的 exact HEAD 将再运行 full Python、ci:local、定向和同组变异，实际完整 SHA 与最终结果写入 PR Conversation**，避免在含本报告的提交内伪造自引用测试 SHA。

## 最终源码隔离变异

每组独立：cp.exe 备份 → 单点变异 → `-B -m unittest scripts.test_backend_package_input_validation` → cp.exe 回写 → sha256 比较。每组 31 tests，全部 exit 1 / KILLED，无语法/导入 error 替代行为失败。

| 组 | 单点错误 | failures（含 subTest） | 承重行为 |
| --- | --- | ---: | --- |
| admin only opt-in | 仅删管理员 routes enforce_input_contract=True | 9 | 管理员 HTTP 非法矩阵与无副作用 |
| orphan write order | 把 sweep 提到 validation 前 | 16 | 两身份矩阵 sweep spy |
| numeric generic | 对全部包数值字段开放字符串转换 | 1 | amount='2' 非法 |
| unknown/default action | 未匹配 action 不 raise，返回空集 | 15 | unknown required/HTTP 建 run |
| enum | 禁用 enum 比较 | 29 | bool/int 身份、select 枚举 |
| nested bounds | 跳过 object properties 递归 | 16 | nested numeric/length/required/null |
| output validation | 删除 worker result 校验调用 | 3 | 磁盘 manifest 错输出与 result 类型 |
| optional blank | 恢复 missing 跳过 optional | 37 | optional null/blank 与 HTTP |
| ratio ambiguous | 多个 option 命中也取第一个 | 1 | 模糊 prefix 必须拒绝 |

隔离副本还原字节哈希：

- input_validation.py `f27c5aab3c49c7a8ba353dfe130ed15d50208e8cd8147b5140b7573c28b9372b`
- service.py `6f0658750ecc109305fac7c6a4cad07ce037a77fd0b54d6c2a4ddc2625c9a465`
- routes.py `53c520780e58bc662b89d29a08fe978eebe6c2fd653da9fe86aba1df75683834`

这些是首轮隔离副本的文件哈希，不冒充 commit SHA。首轮脚本及逐组日志当时保留 tmp；后续按用户续修要求清理可确认由本 agent 生成的副本及 byproducts，原实现者文件不动；未使用 git checkout --。

## 残余风险 / 未执行

1. **保护边界：** errors.py 属 protected；遵守用户指令不改。公开 HTTP error handler 在 redact 模式仍去掉 validation details，不能宣称公开 HTTP/MCP 详情完全一致。service failed snapshot 的输出详情不经过该异常 handler；MCP 使用本轮安全投影。修公开异常信封需要后续经授权调整受保护模块及重启策略。
2. 未改工具定义/sha256 基线、PROTECTED_BACKEND_FILES、迁移或成功结果形状。未 merge、部署、访问 8799/8800、发布 APPROVE。PR 保持 Draft，独立 reviewer 由用户后续 resume。
3. 首轮版本为已 push 的 0.15.46；fresh base 续修已按用户要求改为 0.15.47。内部 ledger 入口未纳入新 manifest admission，不将外部校验保证扩展到内部路径。

## Fresh base 续修（2026-12-27）

- **风险等级 C：** PR 涉及 HTTP/MCP、管理员身份、pre-admission 副作用与 worker 输出边界；此续修不新增业务行为，不降低原验收标准。
- **expectedBase / 当前 main sourceSHA：** `eba890fd1ebe9456e57777eb7e55eaa9553eb389`，fresh `git fetch origin` 后确认。以此 SHA 为 rebase 目标；不把原 base `4bc626d6f2b330ddda464861375d700a2ef8678f` 当作当前候选基线。
- **版本：** expectedBase 的 package.json 为 `0.15.46`，本候选为其上一个 patch `0.15.47`；通过 Read/Edit 修改，不使用 shell 写文件。仓库没有跟踪的产品锁文件，不新建锁文件。
- **历史改写：** 从已推送 `26cb5e76a57b47fb426deffc1b3f66aa58bdf63c` rebase 两笔原提交，无冲突；docs/README.md 同时保留 main 的返工预防入口与 PR #352 报告入口。使用明确远端旧 HEAD 的 force-with-lease 推送。
- **最终候选验证：** 提交后在同一个 exact HEAD 重跑包链路定向、完整 Python 与 ci:local；历史 110/1034/367 绿测仅作首轮记录，不充当新 HEAD 证据。新完整 SHA、actual counts/exit/skips 与清理结果写入 PR Conversation，避免报告所在提交自引用其 SHA。独立 delta reviewer 由用户派出，不自行 APPROVE。
- **边界核验：** 当前候选与 expectedBase 的 PROTECTED_BACKEND_FILES 交集必须为空，policy.py 及工具 sha256 基线不改；不 merge、不部署、不访问生产端口。
- **清理范围：** 仅删除前次 BLOCK 修复可确认归属的 exact-mut-root、mut-root、red-root 及其 harness/日志等副产物，以及本次新建的验证日志；保留原实现者 tmp/scan*、mut-backup、run_mutants.py、pytest-full.log、pr-body.md 等，无法确认归属的文件不删。
