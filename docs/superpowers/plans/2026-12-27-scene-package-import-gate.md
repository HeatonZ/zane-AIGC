# 场景包静态能力门禁实施计划

> 执行方式：已批准的单 PR 工作项；不改业务或运行时。以下清单以「基线门禁 + 负向控制」执行，不声称既有业务基线必须红测。

**Goal:** 将场景包危险模块导入和裸 `fetch()` 的自律约定变成 `test:python` / `ci:local` 的结构化静态检查。

**Architecture:** Python unittest 调用 Bun + 仓库已有 TypeScript parser，只解析源码、不 import/执行被检查文件。AST 提取模块 specifier 与 CallExpression，诊断包含文件、行、列。当前管理端浏览器 fetch 和未被加载器读取的历史 v2 导入只允许显式、窄范围例外。

**Tech Stack:** Python unittest / tempfile；Bun；现有 TypeScript 5.8 parser，无新依赖。

**Spec:** 本工作项为沙箱底座审计 Top2a；审计说明场景包在 Bun 主 realm 运行，当前没有 OS 级能力隔离。本 PR 只加静态门禁，不把静态检查称为沙箱。

## Global Constraints

- 只新增静态检查脚本、Python 测试与本文档；合并前修改 package.json 顶层 version 到最新 main + 1 patch。
- 不改 scene-packages/**、client.py、build.py、lint.mjs、tsconfig 或 PROTECTED_*。
- 隔离分支 test/scene-package-import-gate；官方 setup-worktree.ps1 建树；Draft PR、精确 head 独立评审、ci:local、带 SHA 守卫 squash merge。
- 所有 fixture 在本 worktree 内的临时目录创建，由 TemporaryDirectory 清理。扫描或解析失败不能当作零违规通过。
- 已有例外：三个具体 admin-ui 浏览器文件的裸 fetch；legacy/story_video/index-v2.mjs 的静态 node:fs/promises（仅在归档仍无当前 package.json 时）。不整目录豁免危险 import。

## Review Focus

- 注释、字符串、正则里的伪 import/fetch 不能误报；真实 AST 节点（含不可达分支）必须识别。
- import 副作用 / from / 动态字面量及子路径与无 node: 前缀的原生别名均要覆盖。
- 精确区分裸 fetch 与 sdk.fetch/平台 API；白名单中的危险原生 import 仍须阻止。
- 任意深度 test 目录和 *.test.mjs 跳过；测试夹具必须证明误纳入测试目录会失败。
- 缺目录、空扫描、语法错误须失败；字符串拼接、间接调用及 Bun 全局能力等盲区如实记录。

## Task 1 — 门禁与控制用例

**Files:** Create scripts/scene-package-import-gate.mjs and scripts/test_scene_package_import_gate.py.

**Interface:** Bun checker --root <scene-packages-dir> 输出 JSON，包含 scannedFiles、skippedTestFiles、rawFindings、exemptions、violations 和诊断；Python unittest 断言结构化结果。

- [ ] 扫描 scene-packages 下 JS/TS 源文件，跳过 test 目录与 *.test.mjs；用现有 parser，禁止 fs/child_process/http/https/net 等能力模块及其 node: 别名、子路径和常见裸 HTTP 客户端包。
- [ ] 添加零违规基线断言与独立合成负向控制：静态/动态导入、裸 fetch、文件行定位、测试排除、合法成员调用和窄白名单、语法错误。
- [ ] 单独运行新 Python 测试，记录实际扫描数、原始命中和豁免，业务文件零改动。
- [ ] 至少三组变异：删禁止模块名、误纳入 test 目录、关闭裸 fetch 判定；逐组恢复并核对 sha256。

## Task 2 — 交付

- [ ] 运行 ZANE_PYTHON=<configured-python> PYTHONPATH=. bun run ci:local（优先不动 tsc.exe）。
- [ ] 合并前升 patch；独立 general-purpose reviewer 对精确 head/base 实跑基线与新测试、1–2 组变异，PR 评论 APPROVE。
- [ ] 若 main 前进，rebase、版本修正、ci:local 重跑与 delta 复评。
- [ ] SHA 守卫 squash merge；只读 control /status 与浏览器 runtime-release 验证自动热更，核 PR/main/源头后清理分支和 worktree。

## Known Limits

这是代码质量门禁，不是进程、内存、CPU、文件或网络隔离。非字面量动态 import/require、拼接模块名、函数别名、globalThis.fetch、Bun.spawn/Bun.file、间接依赖等未必被识别；以最终 checker/test 的明确口径和交付报告为准。
