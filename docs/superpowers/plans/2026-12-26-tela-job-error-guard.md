# Tela 视频任务失败详情与 split 超分滑窗互斥守卫

## 范围
- `backend/engine/tela_serve.py`：视频 job 失败或提交返回 4xx 时，从响应 JSON 提取并脱敏 `error.message`，写入 `TelaServeUnavailable.message` 与结构化日志；进程健康的业务/参数失败（`keep_process=True`）保留常驻 serve，避免每次失败都冷启动。
- `backend/engine/tela_foundation.py`：新增 `is_tela_split_latent_upscaler()`；`preflight_tela_config()` 支持 `frames` 参数，在 L2 增加「split 模式 latentUpscaler 与滑窗（frames > windowFrames）互斥」检查。
- `backend/engine/providers/core.py`：`TelaProvider.execute()` 在提交前按最终 `active_config` 与 `frames` 再做一次同样守卫，命中时返回 `TELA_INVALID_INPUT`，不启动 serve、不提交任务。
- `scripts/test_backend_tela_serve.py`、`scripts/test_tela_foundation.py`：覆盖失败详情透出、进程保留、preflight 与 provider 早停。
- `package.json` 版本 `0.15.13` → `0.15.14`（仓库无 lock 文件跟踪）。

## 做法
1. `_extract_job_error()` 只接受 dict 形态的 `error.message` / `error.error` / `error.detail` 或顶层 `detail` / `message`，经 `_redact_text()` 脱敏、空白折叠并截断 400 字符。
2. 视频提交非 200/202：解析 detail 并记录 `tela.serve.video_submit_failed`；4xx 视为请求本身可修正，`keep_process=True`；5xx 仍停止进程。轮询中 `status=failed`：记录 `tela.serve.video_job_failed`，消息带上 detail，并保留进程由空闲定时器回收。
3. `_SPLIT_LATENT_UPSCALER_RE = r":[1-9]\d*\+[1-9]\d*(?::|$)"` 只匹配 `<模型>:<S1>+<S2>[:...]` 形态；`off` / `none` / 非字符串一律 False。
4. 守卫条件：preflight 侧用 `role != "image"` 门控，provider 侧用 `kind == "video"` 门控；两者都要求 `frames` 为正整数、`windowFrames` 为正整数、`frames > windowFrames`、`latentUpscaler` 为 split 形态。命中即报错，提示调大 `windowFrames`、缩短 `frames` 或关闭 split。

## 验证方式
- 定向：`ZANE_PYTHON=<dev python> python -B -m unittest scripts.test_backend_tela_serve scripts.test_tela_foundation`。
- 变异：分别去掉 provider 守卫、把 `keep_process` 改回 False、让 `is_tela_split_latent_upscaler` 恒 False，对应测试必须变红；恢复后文件 sha256 一致。
- 门禁：`ZANE_PYTHON=<dev python> bun run check:fast`、`bun run ci:local`、`bun run docs:structure:check`。
- 只做单元与静态验证；不启动真实 Tela、不占用 GPU、不写生产库。

## 风险
- `windowFrames` 若以字符串形式配置，整数守卫不会命中；沿用现有配置类型约定（number），未在本 PR 扩展兼容。
- job 失败后保留 serve 进程：若失败由引擎级异常（OOM/崩溃）导致，进程可能残留在不健康状态；空闲定时器（默认 1800s）会回收，下一次 `ensure_started` 会按身份重建。
- 提交 4xx 仍沿用原有 `sent=True, outcome_unknown=True` 语义，宁可禁止自动重放，也不把可能的部分提交当安全失败。
