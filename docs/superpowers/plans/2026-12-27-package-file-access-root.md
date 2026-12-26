# 场景包 worker 的 fileAccess 接线修复（Top2b-1）

## 问题

审计（`outputs/sandbox-foundation-audit.md` 6.3）实测：包 worker 暴露的
`framework.fileAccess.{list,stat,readText}` 恒报 `FILE_ACCESS_DISABLED`。

根因：`backend/runtime/build.py` 里

- core.code worker（`js_worker`，~112 行）传了 `file_access_root=context.settings.source_root`；
- 包 worker（`pkg_svc`，~160 行）**新建** `BunJsWorkerClient(bun_executable=...)` 时**漏传** `file_access_root`，
  于是 `_file_access_root=None` → `_resolve_fs_path` 恒抛 `FILE_ACCESS_DISABLED`。

## 设计意图判定（先只读，结论：漏接，非有意禁用）

证据：

1. commit `d30e3c4`（2026-12-13）给 `js_worker` 加 root 的提交信息明确：
   「wire BunJsWorkerClient file_access_root to the source tree so code steps that opt in
   via fileAccess.enabled can read bundled skills」。只接了 core.code。
2. 包 worker 由 `ac094904`（2026-12-15，晚于 d30e3c4）新建，复制 `BunJsWorkerClient(bun_executable=...)`
   时未带上 root —— 时间线与写法都指向漏接。
3. `runner.mjs:buildFramework` 对包**无条件**暴露 `fileAccess`（core.code 才有 `fileAccessEnabled` opt-in），
   没有「包禁用」的开关或文档。
4. 没有任何测试断言「包 worker fileAccess 恒禁用」。

## root 选哪个目录

**选 `context.packages_root`（scene-packages 树）**，不选 `source_root`（仓库根）。

- 任务约束明确禁止仓库根/全盘/temp 这类过宽目录；`source_root` 就是仓库根。
- 包的天然文件域是自己所在的 scene-packages 树（包内模板/素材/兄弟包文件），
  窄且贴合用途。
- `fileAccess` 只读（list/stat/readText，无写），`packages_root` 作为只读根合理；
  包写产物走 `export_writer`（`data_dir/package-exports`），与本根无关。
- 越界守门不变：`client.py` 的 `resolve_contained_path` 继续拒绝 `..`/绝对路径/根外符号链接。
- `packages_root` 为 `None` 时 root 仍为 `None` → 维持 fail-closed（`FILE_ACCESS_DISABLED`）。

## 改动

只改 `backend/runtime/build.py` 一处接线：包 worker 传
`file_access_root=context.packages_root`。**不改 `client.py`**（构造函数已支持，且 #13 并行线程在动它的进程启动部分）。

## 测试（红测先行，结构化断言）

新增 `scripts/test_backend_package_file_access_root.py`：

1. 接线测试：`build_services` 后断言 `services["package_service"]._worker._file_access_root == packages_root`（改前为 None → 红）。
2. 真 Bun 端到端：最小假包经包 worker 调 `framework.fileAccess.readText`：
   - root 内 `in.txt` → `completed`，读到内容；
   - root 外 `../outside.txt` → `failed`，错误码 `FILE_OUTSIDE_ROOT`（不是 `FILE_ACCESS_DISABLED`）；
   - root=None → `failed`，错误码 `FILE_ACCESS_DISABLED`（守住 fail-closed 旧路径）。

## 变异 ≥3（字节恢复 + sha256）

1. 删回 root 传参 → 接线测试红；
2. root 改成仓库根 → 「root 外被拒」测试红（若根变宽，`../outside.txt` 不再越界）；
3. 去掉 `..` 守门（改松 `_resolve_fs_path`）→ 越界测试红。

## 门禁

C 级：全量 `bun run ci:local` + 独立评审（精确 head）+ 变异验证。升版 0.15.35→0.15.36，
squash 合并带 head guard，合并后自动热更 + 只读浏览器验收。
