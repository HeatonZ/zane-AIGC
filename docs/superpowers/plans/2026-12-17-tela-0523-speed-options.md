# Tela 0.5.23 提速与显存策略参数透传计划

## 范围
在 `core.tela` 步骤配置中新增 5 个可选透传字段（默认省略时不发送，保持旧场景完全兼容）：
- `spectral`（`--spectral`）：支持 `bool` 或 `off` / `on[:delta[:min_scale]]` / `fixed:<schedule>`，走每次请求 `options`。
- `sparkReblockReuse`（`--spark-reblock-reuse on|off`）：布尔开关，走每次请求 `options`。
- `swigluQuant`（`--swiglu-quant on|off`）：布尔开关，走每次请求 `options`。
- `cudaGraph`（`--cuda-graph auto|on|off`）：枚举选择，走每次请求 `options`。
- `refinerResidency`（`--refiner-residency auto|host`）：枚举选择，走 `tela serve` 启动参数 `startup_options`（变更时自动随签名切换重启）。

## 改动文件
- `backend/engine/providers/core.py`：`validate_config` 严格校验、`_step_option_arguments` 映射、`_TELA_STARTUP_STEP_FLAGS` 分流。
- `src/lib/contracts/capabilities.ts`：`core.tela` 配置字段声明。
- `backend/contracts/guide/operator.md`（并执行 `bun run docs:ai` 同步 `docs/ai-operator.md`）。
- `scripts/test_backend_tela_serve.py`：新增透传、省略兼容与非法值拒绝单测。
- `package.json`：升版至 `0.2.35`。

## 验证与风险
- 运行 `docs:ai`、`docs:ai:check`、`worktree:check`、`docs:structure:check`、`lint`、`typecheck`、`bun run test` 及针对性 Python 单测。
- 风险：仅在场景显式配置新字段时生效，旧场景不发送任何新增参数。
