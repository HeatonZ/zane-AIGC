# PR #15 工作台修复交接

2026-12-09（新加坡时间）。**接手人可以直接从素材项目排序开始。** 草稿 PR 已创建，目标分支为 `main`，修复分支为 `codex/workbench-reliability`。基线是 GitHub 的 `a861005`，首个提交 `45a37f8` 只包含计划。截至交接，分支上的改动均为文档，业务代码和新增回归测试待实现。[草稿 PR](https://github.com/HeatonZ/zane-AIGC/pull/15) · [原计划](workbench-reliability-plan.md)

## 接手入口

从远端检出 PR 分支，安装锁文件指定的依赖后，运行第一个失败用例。该用例的复现环境为 Windows、Node 26、默认语言 `zh-CN`。

```powershell
git clone --branch codex/workbench-reliability https://github.com/HeatonZ/zane-AIGC.git zane-AIGC-pr15
Set-Location zane-AIGC-pr15
npm ci
node --import tsx --test --test-name-pattern="素材HTTP权限" server/api/assetLibraryRoutes.test.ts
```

## 基线上已验证的事项

- **积分结算恢复已由 PR #9 修复。** 在 `a861005` 上，积分原子性测试 8/8 通过。另用初始余额 10 分的账户预扣 3 分，让假执行器失败，再让首次结算写入失败。重开同一临时数据库并启动服务后，余额恢复为 10 分、未结预扣为 0，只有一笔结算流水，执行器只调用一次。若继续改进对账，应聚焦“历史终态任务仍有预扣”的只读提示，将其与运行中或等待审核的正常预扣区分。目前 `healthy` 只检查余额与账本是否相符、退款是否超过预扣。历史异常在生产中的发生情况尚未核查。[已合入的 PR #9](https://github.com/HeatonZ/zane-AIGC/pull/9) · [积分恢复测试](../../../server/services/runCreditAtomicity.test.ts) · [对账判定](../../../server/services/creditService.ts#L285)
- **默认超时已对齐。** GitHub 基线的服务端、示例配置和 README 均为 10 分钟，可据此核对新安装环境。[服务端默认值](../../../server/config.ts#L7) · [示例配置](../../../.env.example#L17) · [使用说明](../../../README.md#L79)

## 待实现的改动与验收条件

1. **固定素材项目的排序。** 在 Windows、Node 26、默认语言 `zh-CN` 下，两个项目的素材数同为 1，接口依次返回“漫剧”“Project X”，已有测试期望相反顺序。失败断言检查的是项目列表。保留数量降序，给数量相同的项目确定统一的名称顺序。在中英文环境验证同一响应，保留原有权限断言。[排序实现](../../../server/services/assetCatalog.ts#L41) · [失败断言](../../../server/api/assetLibraryRoutes.test.ts#L52)
2. **修正瓶颈报告的截断标记。** 在同一 24 小时窗口，用内存 SQLite 放入 999、1,000、1,001 条运行，分别扫描 999、1,000、1,000 条，三次均返回 `scanCapReached=false`。末页有下一页且已到扫描上限时应返回 `true`，恰好 1,000 条时仍为 `false`。三组数据均已在 PR 基线上复现，可直接固化为回归用例。[扫描循环](../../../server/services/bottleneckService.ts#L130) · [现有测试](../../../server/services/bottleneckService.test.ts)
3. **给 GPU 调优提供步骤级耗时。** 两次合成运行都包含 1 分钟 LLM 和 9 分钟 Tela 步骤，现有报告中两个提供商的执行 P50 均为 10 分钟，符合现有整次运行指标的定义。新增步骤或逐项尝试的等待和执行耗时，沿用现有的 `get_bottleneck_report` HTTP/MCP 服务。验收时两个步骤的执行 P50 应分别为 1 和 9 分钟。再让两个假 GPU 步骤争用一个名额，验证等候者的排队时长，旧记录缺失的时间显式标记。真实 GPU 并发收益尚待测量。[调度入口](../../../server/services/runService.ts#L494) · [指标契约](../../../server/domain/bottleneckContracts.ts) · [MCP 测试](../../../server/mcp/bottleneck.test.ts)
4. **减少管理端实时进度的重复数据。** 在临时 HTTP 端口运行 24 项串行 `for_each`，附带 16 KiB 固定文本，第一项取得名额后开始订阅。收到 50 帧，50 帧均包含完整固定文本，正文共 1,025,388 字节，任务最终完成。建议由新客户端请求增量格式，首次和终态给完整快照，中间只给变更步骤或项。验收同一连续连接最多收到两份完整快照，最终 24 项结果相同，并覆盖旧客户端、游标断线重连、审核后继续和慢连接。[服务端 SSE](../../../server/api/runRoutes.ts#L193) · [浏览器订阅](../../../src/lib/api.ts#L275) · [路由回归测试](../../../server/api/runRoutes.test.ts)
5. **减少草稿收藏的完整读取。** 通过 `TaskDraftService.setFavorite` 收藏一份草稿，revision 从 1 增到 2，实测调用 `getWorkspace()` 三次，分别用于初始化检查、事务内读取、保存时取旧 revision。复用现有的 revision 查询，使已初始化工作区的一次实际变更只解析一次完整快照。验收同时覆盖旧 JSON 镜像迁移、旧 revision 返回 409、同值请求跳过镜像写入。[收藏入口](../../../server/services/taskDraftService.ts#L48) · [工作区事务](../../../server/services/workspaceService.ts#L243) · [SQLite 读取及保存](../../../server/storage/sqliteStore.ts#L288)
6. **把已验证的订阅冒烟测试纳入验收。** 基线上单独执行 `npm run build:server` 和 `npm run test:subscriptions:smoke` 已通过，覆盖重启后待投递通知送达、已确认通知不重复投递。默认 `node scripts/run-smokes.mjs --list` 仅列出 14 套，缺少这项。接入后核对列表，并随完整检查验证并行执行时的端口和数据隔离。[冒烟清单](../../../scripts/run-smokes.mjs#L16) · [订阅测试](../../../scripts/smoke-run-subscriptions.mjs)

## 验收与交付

CI 使用 Windows、Node 26、Python 3.12、`numpy`、`av`、FFmpeg 和 ffprobe。在本机将 `ZANE_PYTHON` 指向装有上述依赖的解释器。Windows 构建的临时目录要求见 README。改动 AI 契约后运行 `npm run docs:ai`，核对生成文件。[历史 CI 配置（73d4bd98）](https://github.com/HeatonZ/zane-AIGC/blob/73d4bd98c6fa732b19773f0202e3e55714d5ea1e/.github/workflows/ci.yml) · [Windows 构建说明](../../../README.md#L131) · [AI 验收约定](../../design/ai-development.md)

```powershell
npm run test:file -- server/services/bottleneckService.test.ts server/services/stepLevelConcurrency.test.ts server/api/bottleneckRoutes.test.ts server/mcp/bottleneck.test.ts
npm run test:file -- server/api/runRoutes.test.ts src/lib/api.test.ts server/services/taskDraftService.test.ts server/services/workspaceService.test.ts
npm run check
```

以上复现使用临时项目、临时端口、SQLite 和模拟执行器。实现后，在 PR #15 记录修复前后的数据、实际测试结果和未验证项，完整检查通过后转为待评审。真实生成、生产审批和线上切换需另行授权。[运行详情语义](../../guides/run-details.md) · [恢复与兼容边界](../../guides/stability.md) · [PR 检查状态](https://github.com/HeatonZ/zane-AIGC/pull/15/checks)
