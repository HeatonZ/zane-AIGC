# 第一批代码整理实施计划

**目标：** 在 Python + Bun 现行架构内解除 provider 反向依赖，保持输出、安全限制和兼容行为完全等价。

**范围与做法：**

- 结构：新增 `backend/engine/command_runner.py`，原样承接 Tela 子进程执行、环境白名单、超时和取消。保留 `TelaProvider._default_runner` 薄包装，视频后处理直接使用中性模块。
- 结构：新增 `backend/engine/archived_media.py`，提供 `media_collection(kind, filenames, run_id)`、`media_items(value)` 和 `resolve_media_files(value, *, kind, run_dir, max_items)`。三个 provider 保留输出包装，LLM/HTTP 不再调用 Tela 私有解析方法。原错误码和中文消息不改。
- MIME：新增 `backend/core/mime.py`，原样承接 MIME 推断，`backend/core/media.py` 保留导出；provider 仅依赖纯模块，不改 Range/ETag/HEAD。
- 卫生：确认无显式运行引用后删除空 `src/types.js`；移除 Bun 用户特定兜底；Qwen guide 使用环境变量与占位符。`.gitignore` 的 `Python` 是有效名字匹配，缺乏误加证据时保留。
- 文档：只修改本计划与 Qwen guide；#1 的 README/现行架构文档完成后单独纳入提交，不覆盖其编辑。

**实施步骤：**

- [x] 核对基线/远端/已有 PR；用官方 setup 修复当前 worktree，原普通 node_modules 可逆保留在当前 `.worktrees/`。
- [x] 写入等价与架构回归测试，执行失败轮次；提取结构 helper，执行针对性测试并提交最小版本（`110c134`）。
- [x] 写入纯 MIME 装配与响应测试，执行失败轮次；提取 MIME 并单独提交（`515d918`）。
- [x] 完成卫生整理及 Qwen guide（`991fade`）；#1 已完成五份文档，等待统一纳入。
- [ ] 执行 Python 全量、typecheck、build、docs structure、ci:local；独立评审核对最终 SHA/差异/证据，记录 PR，不合并。

**验证：** 新增 `scripts/test_backend_provider_helpers.py`、`scripts/test_backend_mime.py`、`scripts/test_backend_runtime_hygiene.py`，均由 `test:python` 的 `test_*.py` discovery 自动发现。覆盖精确媒体输出（含空列表、顺序、UUID）、归档输入边界/错误码、实际子进程取消/超时/环境白名单、独立导入与 provider 注册装配、MIME 与 Range/ETag/HEAD。使用 `ZANE_PYTHON` 指向既有 dev 环境，不创建 venv。

**风险与边界：** 不接触生产配置、进程、8799、部署、GPU、其他 worktree 或生产数据库写入。无真实业务生成/浏览器验收，只做临时文件测试及导入装配冒烟；mock 不算真实业务验收。保留旧 comfyui.* 410 与 core.comfyui 兜底。worker 循环、能力目录单源、queue 持久化反向依赖与 Rust 不纳入。

**执行记录：** 基线与 fetch 后 origin/main 同为 `18f5d5d`，现分支无已有 PR。普通 node_modules 已保留于当前 `.worktrees/node_modules-preserved-20261214/`；官方 setup 创建 junction，worktree:check 通过，未改动共享依赖。

**验证记录：** 结构测试先红后绿，针对性 109 项 Python 测试通过；MIME 测试先红后绿，15 项通过；卫生测试先红后绿，6 项通过；全量 `test:python` 260 项通过（3 项因环境无 torch 跳过）。`typecheck` 通过。`build` 在 `dist` 的沙箱删除/复制权限处返回 EPERM，未把环境 ACL 当作源码成功；`ci:local` 与独立评审待执行。未做真实业务生成、GPU、浏览器或生产验收。
