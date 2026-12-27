# 门禁可信度：Bun 残留归属化 + CI 防空 buildinfo 假绿计划

日期：2026-12-27（分支 `fix/gate-trustworthiness`，PR #345）
基线：`origin/main`（开工时 `d7453f2` / v0.15.37，含 #342 Job Object）

## 范围与目标

1. **取消/超时测试残留归属化**：全机 `bun.exe` 前后集合差会把其他线程或生产的 Bun 误判为本测试泄漏。仅在隔离 driver 内追踪本 driver 启动的真实 `Popen`，输出 `workerPids`（启动归属）和 `leakedPids`（收尾后同一进程对象仍活着）。不向生产 client 增加测试钩子；记录缺失或空 worker 列表 fail-closed；真泄漏仍失败。
2. **只修 CI runner 的强制类型检查，不改 package.json.scripts**：调用链是 `ci:local → check:fast → scripts/check.mjs --fast → spawnScript("typecheck")`。将这个分支改为用既有 Bun 直接执行解析到的已安装 `typescript/bin/tsc -b --force --pretty false`，其他门禁仍走原 `bun run <script>`。避免 `.bin/tsc.exe` 的本机 EPERM（不动该文件）和较新的 `{}` buildinfo 导致 UpToDate 假绿。
3. **独立入口另拆 Draft**：`bun run typecheck` 与 `bun run build` 仍使用 package.json 里的无 `--force` 命令。本 PR 不宣称修复这两个入口；scripts 修改会命中现有热更策略，留待获授权的维护重启，不合并未生效 scripts 的混合 PR。
4. 不改生产 `backend/`、hotupdate policy/preflight、tsconfig、node_modules、scene-packages、既有 11 项取消/超时/hook 期望。package.json 只升顶层 version。

## 覆盖表

| 入口 | 本 PR | 验证 |
| --- | --- | --- |
| `bun run ci:local` | runner 强制 `-b --force` | 空 buildinfo + 真实 TS2322 必须让完整 CI 失败；恢复源码后清态全量通过 |
| `bun run check:fast` | 同一 runner 的 typecheck 分支覆盖 | 真实 TypeScript 小项目回归测试；实际完整 CI 背书 |
| `bun run typecheck` | 未修（独立 Draft） | 基线空 buildinfo 实测 exit 0 / 0.126s / 3B 不变 |
| `bun run build` / `bun run check` | 未修（独立 Draft） | 源码确认走旧 build script；未将 CI 结果当作其证据 |

## 红测与验证

- Bun 回归测试 `scripts/typecheck-gate.test.mjs`：复制真实 `scripts/check.mjs` 至本 worktree 自有临时小项目，跑真实 `bun run ci:local` 与真实 TypeScript（其他无关门禁使用临时成功夹具）。较新 `{}` + `number = "wrong"` 旧 runner 返回 0；较新 `{}` + 有效源码旧 runner 缓存保持 2B。两项先红，runner 修后分别 TS2322 失败和重建 >1KB 通过。测试自行清理夹具，不改 node_modules。
- Python 红测：测试期间外部 Bun 活着不误报；driver 故意留下自有 Bun 必须被断言抓到；原 11 项行为/期望不变。
- 变异至少 3 组（每组字节还原 + sha256）：回退全机 PID 差、删除真泄漏检测、删除 runner `--force`；对应保护测试必须红。
- 实际仓库完整 CI：写入真实类型错误及较新 `{}`，运行 `ZANE_PYTHON=<已有 venv> PYTHONPATH=. bun run ci:local`，确认 TS2322 + `[FAIL] typecheck`，逐字节恢复后再次全量退出 0。所有自有 buildinfo 测后清除。
- 官方部署资格：对精确候选提交跑 `python -B scripts/hot_update.py check --from-commit <origin/main sha> --commit <head> --repo-root <worktree> --provenance dev`；须 `canHotUpdate=true` / `requiresRestart=false`。新脚本不是凭猜测认定可热更。
- 升版后精确 head `ci:local` 全量 + general-purpose 独立评审；main 前进则 rebase/重升版/重跑 CI/delta 复评。带 head guard squash；自动热更 control status/health/独立浏览器 runtime-release 验收；不重启生产，不把 manual_restart_required 算成功。

## 风险与边界

- `--force` 增加真实类型检查时间（已实测直接编译约 5.5s），换取门禁不信缓存。
- 归属覆盖本 driver 直接启动的 Bun worker；worker 派生的孙进程仍由 #342 Job Object 测试单独覆盖。
- 独立 typecheck/build 仍有假绿风险，拆分后的 Draft 是明确遗留，不可说所有入口已修。
