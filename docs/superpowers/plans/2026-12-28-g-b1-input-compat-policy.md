# G/B1 输入兼容 policy 迁入包扩展声明实施计划

**Goal:** 只完成 G/B1：把 `input_validation.py` 写死的短剧/故事输入兼容规则（字段白名单、默认动作、aliases、按字段转换）迁到业务扩展的 `input_compatibility` 声明；平台提供默认空的内部 policy，外部行为与 manifest/HTTP/MCP 契约不变。

**Architecture:** `ExtensionContract` 新增默认空的 `InputCompatibilityPolicy`（默认动作、动作别名、数字文本字段集、JSON 文本字段集、ratio 字段集）。`CodePackageService._start_run` 按 `package_id` 从注入的 `ExtensionRegistry` 取该包 policy，传给 `resolve_action_required_keys` 与 `validate_package_inputs`；validator 只解释有限受控转换，并保持 payload 原值与 validation 值的分离。扩展模块承载原规则，平台不再知道任何业务包名或字段名。

**Tech Stack:** Python unittest / AST、现有 extension registry、ASGI 进程内 HTTP、内存 repo、Bun 本地门禁；不新增依赖。

**Spec:** 本任务 G/B1 要求及《架构底座 G：业务 / 平台分离只读盘点》B1 段与 PR4 验收。

## Global Constraints

- 固定 base：`8a621584e10d145aca3973509cd3015e87037f81`（`0.15.55`）；官方脚本创建 worktree `.worktrees/g-b1-input-policy` / 分支 `feat/g-b1-input-policy`。
- 只做 B1：不做 A3/B2/B3/B4/B5；不改标题算法、`operator_episode.py`、导出链、manifest 对外字段、HTTP/MCP 入参 schema、响应与 digest；不新增依赖、DB、migration；不改受保护模块，不扩成通用插件系统。
- policy 默认空：没有任何声明时就是无默认动作、无别名、无字段转换；业务扩展按包声明；不把转换开放给所有包；HTTP 与 MCP 同一 verdict，非法输入无 run、无预扣、无 worker、无 orphan sweep。
- 按用户本次限制：不升版、不合并、不部署、不热更、不重启；不访问 8799/8800 或生产数据；主 checkout 未跟踪 `tmp/` 不读不改，不碰其他 worktree。
- 验证使用 `ZANE_PYTHON=F:/code/zane-drama/.local/venv/Scripts/python.exe`、`-B -m unittest`；临时目录使用系统临时目录（不指向源码树），不新建项目外目录。

## 开工前 3 分钟自检

- **这次解决 / 明确不做：** 收敛业务输入兼容策略归属；不改校验算法、准入顺序、响应/错误结构、运行快照字段或生产配置。
- **风险等级：C。** 改动跨扩展契约、service admission 接线与 validator，并同时影响用户 HTTP、管理 HTTP、MCP 根与包级 MCP 身份/入口；虽要求外部行为等价，仍触及安全敏感的 pre-admission 边界，取更保守等级。按 C 执行：`ci:local` + 独立评审 + 变异验证，任何修复后对 delta 复审。
- **验收 3–5 条（输入 → 可观察结果）：**
  1. 默认/自定义 registry 与空 policy：无声明时 `target_seconds:"4"`、`dialogue:"[]"`、`ratio:"16:9"` 及默认/别名 action 全部按普通 manifest 拒绝或按原 catalog 语义；自定义第三包 policy 只对该包生效。
  2. 原两业务包等价：drama_studio 默认/6 别名/数字文本/JSON 文本/ratio；story_video 默认/ratio/cover_ratio；drama_episode 无 policy；原定向用例与 MCP projection required 全绿。
  3. 用户 HTTP、管理 HTTP、MCP 根（唯一可访问包）与包级 MCP：同一合法转换 payload 均被接受且 worker 收到同一 payload/validation 结果；同一非法 payload 返回同一 `PACKAGE_INPUT_INVALID` details 且无 run/预扣/worker/sweep。
  4. 边界不变：字段缺失、空串/空白、嵌套字段、输出不转换、比例 token 唯一精确匹配、未知 action/未声明别名拒绝。
  5. 契约表面不变：manifest、HTTP/MCP schema、响应、digest、AI 文档、PROTECTED_BACKEND_FILES 与工具投影 sha256 不改。
- **假设首版被 BLOCK 的三个原因及抓法：**
  1. 只搬包名、validator 仍藏业务字段/动作常量 → AST 门禁把 `input_validation.py` 纳入无业务包名/动作常量检查。
  2. HTTP/MCP 或自定义 registry 走旧硬编码/漏传 policy → 自定义 registry 与四入口真实请求断言；逐入口独立变异。
  3. dialogue 原值被改写、普通包被误强转或 ratio 边界放宽 → 原 payload/validation 分离断言、通用包字符串拒绝、歧义/部分 token 拒绝。
- **关键测试改前应红：** 新增自定义第三包 policy、默认空 policy、扩展声明字段检查在旧实现应因缺字段/旧硬编码而业务失败；原有用例改前已绿，作为等价回归保留。
- **关键反例：** 普通包与嵌套 `target_seconds:"4"`/`dialogue:"[]"`/`ratio:"16:9"`；数字 `" 4 "`；JSON `"[1,2]"`；ratio 歧义选项；未知 action；别名缺 canonical 必填；显式空串/null；HTTP 与 MCP 同输入。
- **环境/字节/部署约束：** 只在官方 worktree 操作；生产端口与数据不访问；无部署/热更/重启。
- **仍未知 / 验证：** 实跑基线、红绿、变异与门禁数字需记录；独立 reviewer 结论需发 PR 普通评论并标 reviewed head。

## 验收契约（输入 → 可观察结果）

1. **空 policy：** `validate_package_inputs("plain", [{"key":"v","type":"number"}], {"v":"4"})` 拒绝 `400/PACKAGE_INPUT_INVALID`；action 省略且 catalog 无默认 → 拒绝；未知/旧别名不映射；普通包字段不转换。
2. **业务扩展声明：** drama_studio 声明默认 `run_segment`、6 个别名、`target_seconds` 数字文本、`dialogue` JSON 文本、`ratio` token；story_video 声明默认 `create_story_video`、`ratio`/`cover_ratio` token；drama_episode 与无扩展普通包为空 policy；以上 declaration 断言与扩展默认值断言通过。
3. **按包查找与隔离：** 自定义第三包通过注入 registry 的 policy 可做数字/JSON/ratio 转换、默认动作与别名；未声明的同字段/同 action 在另一包仍拒绝；从注册表移除业务 policy 后原转换/默认/别名立即失效。
4. **四入口一致与无副作用：** 用户 HTTP、管理 HTTP、MCP 根（唯一可访问包）与包级 MCP 对同一合法转换 payload 得到同一 worker payload（`target_seconds:4`、`dialogue:"[]"`、归一化 ratio）；同一非法 payload 得到同一 `code`/`details`，且 `runs=={}`、`reserved=0`、`worker.calls==[]`、orphan sweep 未调用。
5. **边界与表面不变：** 字段缺失/空串/空白、嵌套与输出不转换、ratio 唯一精确匹配、未知 action 拒绝、旧别名按 canonical required 校验全部保持；MCP projection/digest、manifest 与 protected 文件集合不变。

## 边界矩阵与 Review Focus

所有四个入口最终都进入 `CodePackageService.start_run(..., enforce_input_contract=True)`；MCP 根仅当当前身份解析出唯一可访问包时才把工具派发到该包的 `_dispatch_tool_call`，否则只暴露 base MCP 工具（无包 action 入口）。因此目标 verdict 对四入口一致；实现把 policy 查找固定在这条共享路径，避免入口各自接线漂移。

| 输入态 | 用户 HTTP | 管理 HTTP | MCP 根 | 包级 MCP |
| --- | --- | --- | --- | --- |
| 字段缺失 | 现：action-scoped required 缺失拒绝 `PACKAGE_INPUT_INVALID`，可选 absent 合法；应：同 | 现：同；应：同 | 现：唯一包时同包级，否则无包工具；应：同 | 现：同规则；应：同 |
| 空串 / 空白 | 现：required 空白算缺失拒绝；optional 显式 `""`/`" "` 按声明类型/约束校验（可选 text 空串可合法）；应：同 | 现：同；应：同 | 现：唯一包时同；应：同 | 现：同；应：同 |
| 数字文本 | 现：仅硬编码 `drama_studio.target_seconds` 顶层允许严格数字文本；应：仅 `policy.numeric_text_fields` 声明的顶层 number/integer 字段转换，其他字段/包/嵌套拒绝；结果同 | 现：同硬编码；应：同 policy 来源；结果同 | 现：唯一包时同；应：同 | 现：同；应：同 |
| dialogue JSON 字符串 | 现：仅硬编码 `drama_studio.dialogue` 顶层 json 字段解析校验、payload 保留原字符串；应：仅 `policy.json_text_fields` 声明的顶层 json 字段，payload 原值/校验值分离不变；结果同 | 现：同；应：同 | 现：唯一包时同；应：同 | 现：同；应：同 |
| ratio token | 现：仅硬编码三字段（drama `ratio`、story `ratio`/`cover_ratio`）select 唯一精确前缀归一化；应：仅 `policy.ratio_fields` 声明字段，唯一精确匹配/边界不变；结果同 | 现：同；应：同 | 现：唯一包时同；应：同 | 现：同；应：同 |
| 嵌套字段 | 现：对象/数组内不执行任何顶层转换，递归严格校验；应：同 | 现：同；应：同 | 现：唯一包时同；应：同 | 现：同；应：同 |
| 未声明 action | 现：未知 action 拒绝 `PACKAGE_INPUT_INVALID`；缺 action 用硬编码默认（drama/story）或无默认时原 catalog 语义；应：默认只来自 `policy.default_action`，未知仍拒绝，缺省无 policy 时语义不变 | 现：同；应：同 | 现：唯一包时同；应：同 | 现：同；应：同 |
| 旧别名 | 现：仅硬编码 drama 6 aliases 映射 canonical，按 canonical required 校验；应：仅 `policy.action_aliases` 声明映射，未声明别名仍拒绝；结果同 | 现：同；应：同 | 现：唯一包时同；应：同 | 现：同；应：同 |
| 空 policy / 自定义第三包 | 现：普通包默认空但业务规则硬编码在 validator；应：全部 policy 按包从 registry 注入；空 policy 全关，自定义第三包声明生效且不泄漏其他包 | 现：同；应：同 | 现：唯一包时同；应：同 | 现：同；应：同 |

重点反例（从矩阵挑选为定向验收样例）：

- 普通包/未声明字段的 `target_seconds:"4"`、`dialogue:"[]"`、`ratio:"16:9"` 必须拒绝；嵌套同值仍拒绝；输出不转换。
- `drama_studio.target_seconds:" 4 "`、`dialogue:"[1,2]"`、ratio `16`/`16:`/`16:90`/` 16:9`/歧义选项拒绝。
- `story_video` 无 policy 时 `create_story_video` 默认与 ratio 转换失效（自定义空 registry 断言）；`drama_studio` 无 policy 时默认/别名/转换失效。
- 自定义第三包 `custom_compat_pkg` 的 policy 只对该包生效；其他包同字段不获转换。
- 用户/管理 HTTP 与包级/根 MCP 的合法转换、非法同 verdict 与无副作用逐入口断言。

## Tasks

### 1. 计划与 Draft PR

**Files:** Create 本计划；Modify `docs/README.md` 加计划入口。

- [x] `bun run docs:structure:check` 通过；只提交计划与索引，push 分支，创建指向 `main` 的 Draft PR #364，正文按模板写风险/验收/反例/未验证/测试 SHA。

### 2. 红测、实现与定向回归

**Files:** Modify `backend/domains/packages/extensions/contract.py`、`extensions/drama.py`、`extensions/story_video.py`、`backend/domains/packages/input_validation.py`、`backend/domains/packages/service.py`；Test `scripts/test_backend_package_input_validation.py`、`scripts/test_backend_package_extensions.py`、`scripts/test_backend_package_mcp_contract_surface.py`。

- [x] 先写扩展默认空、业务 policy 声明、自定义第三包、空 policy 隔离、根/包 MCP 与 HTTP 转换一致、非法无副作用等红测；首跑 64 tests，4 failures + 8 errors（新 policy API/行为断言/AST 门禁按预期失败；随后按基线与最终测试复跑记录）。
- [x] 实现 `InputCompatibilityPolicy` 与 `ExtensionContract.input_compatibility` 默认空；把原两包规则迁入 `drama.py`/`story_video.py` 声明；validator 只按传入 policy 解释受控转换与动作默认/别名；service 按包从 `self._extensions` 取 policy 传给两个校验函数；`input_validation.py` 移除全部业务包/字段/动作硬编码并更新 docstring。
- [x] 保留 payload 与 validation 值分离；ratio select 唯一精确匹配、数字严格文本、JSON 原文保留、未知 action 拒绝语义不变；不改 manifest/schema/digest/受保护模块。
- [x] 更新既有定向测试以显式注入 policy（含 `test_backend_package_mcp_contract_surface.py` 的 service double），保持原断言不降级；平台 AST 清洁测试纳入 `input_validation.py`。
- [x] 定向 `unittest` 绿：validation 40 tests、extensions 24 tests、MCP contract surface 12 tests；包域相关 7 suites 177 tests 全绿。

### 3. 变异、全量门禁与独立评审

**Files:** 不新增生产文件；证据写入 PR 描述与 Conversation。

- [ ] 在精确 head 运行 `bun run ci:local`，记录真实 Python/Bun 数量、exit 与落盘临时目录。
- [ ] 单点变异 ≥4（计划至少覆盖）：删 story_video policy 绑定、删 drama 默认动作、policy 只作用单入口（admin HTTP/用户 HTTP/MCP 分别单独变异）、放开普通包数字强转、动 ratio 边界、删别名映射、删除 service policy 透传；全部 KILLED，逐字节还原并 sha256 核对，还原后绿测。
- [ ] Draft PR 上派独立 reviewer 子代理对精确 head 评审；普通评论贴结论与 reviewed head；BLOCK 则修复、重验、对 delta 复审，保留旧结论。
- [ ] 更新 PR 描述/Conversation 的测试 SHA、命令、数字、变异、评审与未验证项；保持 Draft、不合并、不升版、不部署。
