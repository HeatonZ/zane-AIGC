# Backend v2 真实生成 Provider 实施计划

## 范围

在 Python/FastAPI + PostgreSQL 后端补齐两条真实生成链路：

1. `core.mcp_tool`：通过已配置的 Streamable HTTP MCP 服务真实调用 `generate_image` / `generation_result`，下载并归档图片。
2. `core.tela`：通过已配置的 Tela CLI 真实执行 image / FL2VA / ref2va / storyboard 渲染，归档 PNG/MP4。
3. 让 v2 运行媒体 roots 能稳定读取上述归档文件，并通过 `output-media` 契约验证。
4. 增加隔离单测：用假 MCP/假 Tela 覆盖输入输出、回执、媒体归档和失败语义。

不包含：生产 8799 端口切换、生产数据库写入、清理旧 Node/SQLite 文件。

## 做法

- 在 provider registry 构造时注入系统设置仓库和运行时数据目录。
- MCP provider 遵循生产 Node 的输入模板、异步任务轮询、loopback 允许策略和下载白名单的核心语义；输出使用 run-media URL。
- Tela provider 使用系统设置中的 executable/models/checkpoints/LoRA，渲染到运行输出目录；保留 GPU 独占调度和外部回执语义。
- RunService 增加数据目录运行媒体 root，避免依赖空的项目目录设置。

## 验证

- 针对新 provider 与媒体 root 运行 Python 单测。
- 最终候选运行 `npm run ci:local`。
- 合并后在隔离 PG/端口上提交真实生图和真实生视频，核对输出媒体 HEAD/Range/decode 与事件；记录 runId 和未验证项。

## 风险

- 外部 Magpie MCP / Tela 的可用性取决于本机配置；单测只验证协议与文件语义，不把它当真实生成证据。
- GPU 任务耗时和显存占用可能影响本机其他工作；真实生成只在用户已授权的隔离环境执行。
- 保留 `outcome_unknown` 禁止盲目重发语义，避免重复付费或重复生成。
