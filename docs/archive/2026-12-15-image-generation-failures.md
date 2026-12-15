# 生图失败调查与修复（2026-12-15）

范围：仅 HeatonZ/zane-AIGC / zane-drama，生产管理端 8799。通过已配置管理员 Bearer 的正式 GET `/api/v1/runs`（cursor 分页）和 GET `/api/v1/runs/{run_id}` 只读核验。未提交生成、重试或修改用户数据，未删除记录。凭据不进入报告。

## 调查窗口与统计

2026-12-13 00:00:00 至 2026-12-15 11:54:26 UTC，2 页共 114 条窗口内记录。`image_generation` 80 条：completed 52、failed 27、stale 1；另 34 条非生图任务：33 条为 video_list 工作流（31 条视频生成、2 条视频后处理），16 条 failed；1 条 default 空步骤 completed。不纳入生图失败统计。4 条 completed 生图包含失败步骤但已通过 fallback 完成，不能计成失败运行。旧导入记录缺少 sceneVersion/finishedAt，按缺失报告，不补造。

生产 `/api/health` 200/ok；`/api/v1/self/account` 200，凭据可用；`/api/v1/self/runtime-release` 显示 releaseId `ffd0d28`。仓库 main 为 `0f29eb6` / 0.2.22，生产加载版本并非仓库 HEAD。指南中的 `/api/v1/ai` 当前为 404；使用实际正式路由，不使用其他项目的 runtime-status。

## 失败分组

| 根因类别 / 步骤 | 数量 | 说明 |
| --- | ---: | --- |
| IMAGE_CROP_SUBJECT_CLIPPED / crop916 | 7 | 已生成图片，9:16 裁切无法包含 protectBox；禁止移除保护来伪造成功 |
| THIRD_PARTY_HTTP_ERROR / gpt_edit | 2 | HTTP 502，provider=gpt，无自动 fallback |
| MCP_TASK_RESULT_UNAVAILABLE / gpt_edit | 1 | 上游报告参考图附件不可读取 |
| INVALID_HTTP_REQUEST_INPUT / gpt_edit | 1 | multipart 标量字段为 null，输入未提供 model |
| EXTERNAL_OUTCOME_UNKNOWN / gpt_edit | 1 | 已发送后超时/断线，必须保留禁止自动重提 |
| THIRD_PARTY_HTTP_ERROR / gpt_generate | 3 | 各 1 次 HTTP 524、422 model 非字符串、400 内容政策拒绝 |
| TELA_INVALID_INPUT | 2 | 各 1 次参考媒体不在本次归档、prompt 缺失 |
| HTTP_CLIENT_UNAVAILABLE / local_prompt | 1 | 旧运行 transport 未装配 |
| FILE_ACCESS_DISABLED / load_local_prompt_skill | 1 | 旧运行未配置文件根目录 |
| EXTERNAL_CONNECT_ERROR / gpt_generate | 2 | 旧运行连接失败 |
| HTTP_REQUEST_FAILED / gpt_generate | 2 | 各 1 次解压 header 错误、HTTP 400 |
| HTTP_API_KEY_UNAVAILABLE / gpt_generate | 1 | 旧运行环境变量不可用（不披露值） |
| CODE_EXECUTION_FAILED / result | 3 | 旧运行没有生成图片 |

## 具体样本（UTC）

| runId | sceneVersion | 创建 → 结束 | 步骤 / 错误 |
| --- | --- | --- | --- |
| c116bccb-ef54-440a-88b8-0ce50fc288c2 | 89012391 | 12-15 11:44:00 → 11:44:36 | crop916 / IMAGE_CROP_SUBJECT_CLIPPED |
| 06e3a9b6-974e-47f2-b6d4-3ffae08729e5 | 89012391 | 12-15 11:37:42 → 11:38:51 | crop916 / IMAGE_CROP_SUBJECT_CLIPPED |
| 7938e837-cf66-4113-ac30-d6b294171005 | 89012390 | 12-15 11:40:01 → 11:40:40 | gpt_edit / HTTP 502 |
| 1e11430a-b39e-410e-9864-deb8aeeaf235 | 89012390 | 12-15 11:25:32 → 11:26:16 | gpt_edit / HTTP 502 |
| 6e112c77-efe4-4784-8615-5a9a2d492d08 | 89012390 | 12-15 06:10:57 → 06:10:57 | gpt_edit / multipart 标量字段错误，model 缺失 |
| fe9148bc-01f8-48ed-a4bf-0d417dc10aba | 89012390 | 12-14 17:13:33 → 17:13:35 | gpt_generate / HTTP 422 model 非字符串，model 缺失 |
| 77f9906a-b307-4fda-9448-0fbdced18f41 | 89012390 | 12-15 04:08:36 → 04:15:38 | gpt_edit / EXTERNAL_OUTCOME_UNKNOWN |
| 4f02246f-4328-4b13-9139-ce643feb2913 | 缺失 | 12-13 04:36:15 → 04:36:15 | local_prompt / HTTP_CLIENT_UNAVAILABLE |

## 初步根因证据

两个 model 错误的运行 `inputValues` 都没有 model，但固定 workflow.inputs.model 为 hidden/select/required，声明 defaultValue。compat submit_scene 和 RunService.submit_run 原样保存 inputValues，执行器 input.model 取不到值后传 null：JSON 请求触发 422，multipart 触发标量检查。应在建任务前从固定 workflow 输入声明填充缺失默认值，而不是给 HTTP provider 硬编码模型。

裁切快照 target=941×1672、protectBox={x:0.275,y:0.16,width:0.415,height:0.45}。七条实际原图 HEAD/GET 均 200、PNG 1672×941（只读 PNG IHDR，不保存媒体）。目标比例的最大裁切宽 round(941×941/1672)=530 像素，保护框宽 1672×0.415=693.88 像素；无论 anchor 如何都无法容纳。保留原图中间产物和错误，不修改生产场景。应由场景作者选择竖幅生成、改目标画幅或重设经人工确认的保护区域；本次不自动扩大裁切/填充/重绘。

固定版本目录 GET `/api/v1/scenes/image_generation/versions`：89012391 对应 publicationId `f10195e8-09c8-4c57-b4b9-a407ddbb12ef`，发布于 2026-12-15 10:11:45.886267 UTC；89012390 对应 `6427cad7-3c3c-40b1-8b92-e57f50c02a16`，目录时间 2026-12-06 07:22:02.408000 UTC。旧版本时间不代表任务创建时间。

另一个代码缺陷：`_to_run_response` 只把字符串 snapshot.error 映射到顶层 error；执行器实际保存 `{code,stepId,message,outcomeUnknown}`，因此 list/get 和 compat wait_run 都收到 error=null。修复兼容投影，保持 string|null 类型，message 使用现有脱敏器，结构化快照不被覆盖。

## 修复和回归

- `backend/domains/runs/service.py`：建任务时为缺失输入深拷贝固定 workflow 的 defaultValue，先于素材解析和持久化；不覆盖显式 null/空值/0/false，不修改请求、发布快照或历史运行。无默认值不猜测，不硬编码 provider 模型。
- 同文件恢复结构化错误的脱敏 message 摘要；不改 schema、GPU 调度、重试或 fallback。
- 新增 `scripts/test_backend_run_submission_defaults.py`：8 个 unittest，含 8 个提交路径/正文格式组合。实际 OperationRegistry handler → RunService → MemoryRunStore → WorkflowExecutor → HttpRequestProvider → httpx.MockTransport → 图片归档；没有真实外部生成。
- RED：修复前 13 个断言失败，其中 8 个组合分别复现 JSON 422 model 非字符串 / multipart 标量错误。GREEN：同一 mock 输出中两种错误均从 4 次降为 0 次，8/8 完成、各恰好 1 次 HTTP 请求和 1 张归档 PNG。新增/相关 HTTP 图片、fallback、裁切共 33 测试通过；独立审查后补强了 `deepcopy` 别名测试，最终完整 Python 361/361、Bun 129/129 通过。既有结果未知禁止 fallback 和裁切拒绝仍通过。
- `package.json` 升 0.2.23，本地忽略 package-lock.json 两个根版本字段同步；遵从仓库不跟踪锁文件、不把锁文件纳入热更新快照的规则。
- `bun run ci:local` 未整体通过：唯一失败是 Bun 启动的 `tsc -b --pretty false` 写 `tsconfig.tsbuildinfo` 返回 TS5033。已确认 TypeScript 类型本身通过（`bunx tsc -p tsconfig.json --noEmit` exit 0）；lint、worktree:check、docs:ai:check、docs:structure:check 与 test:python 均通过。该缓存文件被 git 忽略，node/PowerShell 能写而 Bun 不能，属于本机执行器写入门禁，不是源码错误；未为绕过门禁修改仓库脚本。完整 Python 与 Bun 测试另行全部通过。

## 交付状态与边界

PR #119：<https://github.com/HeatonZ/zane-AIGC/pull/119>，已 Ready for review。独立审阅候选 `82dce80` 结论 APPROVE：0 Critical/0 Important；唯一 Minor 为深拷贝测试鉴别力不足，已在 `5311097` 用直接 helper 别名断言补齐并再次全量测试。GitHub 无强制 checks，远端 HEAD `5311097`。合并状态在本次只读检查中仍显示 UNKNOWN，未擅自绕过；本地未占用 main。

生产部署评估结论 **BLOCKED**：当前为 `ffd0d28` / 0.2.21 / gen_0，候选为 `5311097` / 0.2.23，任务与待审核为空且备份完整，7 个受保护模块和 3 个迁移一致；但 `package.json` 版本变化触发 `HOT_UPDATE_DEPENDENCY_CHANGED`，Python 热更新不会重建/重启 Bun 前端，且候选尚未进入 main。按用户门禁不 apply、不重启、不安装，等待明确授权。诊断、修复、测试与部署状态分离记录；历史失败数未经真实重跑，不宣称已减少。

当前隔离 worktree 的原 node_modules 普通目录已保留在该 workspace 的忽略目录中，正式 setup-worktree 脚本创建共享 junction，worktree:check 通过。使用已有源码外 dev Python，未安装依赖，未动其他 worktree。

尚未部署。合并不代表生产加载修复。生产 release 仍需热更新 status 与来源/受保护模块/依赖门禁评估；任何阻塞不擅自停机、重启或安装。第三方 502/524、内容政策拒绝、不可读附件及旧导入运行的 transport/凭据问题不保证由本次两处代码修复解决；没有授权真实重跑，故不能宣称生产生图成功率已改善或历史 failed 数已减少。
