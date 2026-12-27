# 门禁可信度：Bun 残留归属化 + typecheck 防空 buildinfo 假绿计划

日期：2026-12-27（分支 `fix/gate-trustworthiness`）
基线：`origin/main`（开工时 `d7453f2` / v0.15.37，含 #342 Job Object）

## 范围与目标

1. **修复取消/超时测试的全局 Bun 残留误报**：`scripts/test_backend_package_cancel_timeout.py` 原来在机器上做 `bun.exe` 进程集合前后差，任何并行线程或生产的 Bun 进程都会被当成「retained bun workers」导致假失败。改为 **driver 只追踪自己启动的子进程**（包装 `subprocess.Popen` 记录），输出 `workerPids`（本次实际启动的 worker PID）与 `leakedPids`（调用收尾后仍存活的已归属 PID）；测试断言这两个字段，只对本测试启动的 worker 查存活。外部 Bun 不影响结果，真实泄漏（driver 故意留下本测试子 Bun）仍会被抓到。
2. **修复 `typecheck` 被空 buildinfo 假绿**：TS 5.8.3 在 `tsconfig.tsbuildinfo` 存在但仅有 `{}` 且较新时直接把 `tsc -b` 当 UpToDate（实测 exit 0 / 0.13s）。把 `package.json` 的 `typecheck` 与 `build` 两个 `tsc -b` 入口都改为 `bunx tsc -b --force ...`：强制全量类型检查，同时避免 `.bin/tsc.exe` 启动器在当前环境的 EPERM 写 buildinfo 问题（不改共享 `node_modules` / `tsc.exe`）。新增结构保护测试 `scripts/typecheck-gate.test.mjs`，要求所有 `tsc -b` 入口都带 `--force`。
3. **不改**：`backend/`、`tsconfig.json`、共享 `node_modules`、scene-packages 业务代码、既有测试期望。

## 验证

- 红测先行：
  - `scripts/test_backend_package_cancel_timeout.py` 新增外部 Bun 存活夹具测试（旧全局差断言失败）和自有泄漏测试（故意留下 driver 启动的 Bun，断言必须抛出且报告该 PID）。
  - `scripts/typecheck-gate.test.mjs` 在当前无 `--force` 脚本上失败。
- 实测 typecheck：写入 `{}` 的 `tsconfig.tsbuildinfo` 后运行 `bun run typecheck`，确认真正重建 buildinfo（>1KB、耗时秒级）并能检出人为 TS 错误；清态 exit 0；测试后清掉 `*.tsbuildinfo`。
- 变异 ≥3 组（字节恢复 + sha256 核对）：
  1. 残留断言退回全机 bun PID 差 → 外部 Bun 红测红；
  2. 删掉 driver 泄漏检测/断言 → 自有泄漏红测红；
  3. 去掉 `typecheck` 脚本里的 `--force` → `typecheck-gate.test.mjs` 红。
- 全量 `bun run ci:local`（先升版）；独立评审对精确 head；合并后清理 worktree/junction/分支并做部署核验。

## 风险与边界

- 修改 `package.json` 的 scripts 会命中 hot-update 依赖策略（仅允许顶层 version 变化），合并后自动热更预计停在 `manual_restart_required` 而不是覆盖生产；合并后以实际 control `/status` 为准并如实报告，需要生产重启时等 heatonz 授权，不自行重启。
- 归属判定覆盖本 driver 直接启动的 Bun worker；worker 派生的孙进程由 Job Object 测试（#342）单独覆盖。
