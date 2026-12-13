# PR #92 Tela serve 媒体与生命周期续作

**目标：** 同一个受管 serve 接入 image、fl2va/ref2va 与 RelayVSR x2；默认最后任务结束后空闲 1800 秒释放。

## 约束与依据

- 不改生产 DB（当前 1200 秒保持不动），不部署、不合并、不新建 PR。
- 不接管或杀其他进程；本轮不启动真实 GPU 模型，不写业务输出目录，测试只用临时目录与 mock。
- 保留参考输入、negative、seed、采样、模型/LoRA、幂等 marker 与归档。请求发送后错误禁止 one-shot 重放。
- **契约以用户本次真实 Tela 0.5.19 serve 实测为准**：images generations 200 PNG；edits prompt 必填；videos POST 200 直接 job 对象（queued），不可写成 202；无 prompt 的 upscaler 可 queued；GET job/DELETE 存在，DELETE 实测 200；health 含 jobs_queued/jobs_in_progress。
- 本轮只读运行安装版 `tela render --help`：列出 `-i/--input <path>`、`--canvas <image|video|latent.safetensors>`、`--upscaler <name|path|off>...`。这不等于 HTTP input 端到端验证。
- 不依赖 `--allow-local-paths`，它未列于 serve help，用户实测传入不报错但未验证生效。

## 任务与进展

- [x] 读取现有修改、输入校验、marker/归档与共享 manager 接线。
- [x] 修改 mock 为 POST 200、queued→completed；先观察原实现报“视频提交返回 200”，超分字段测试失败。
- [x] 修正 videos POST 状态码、解析提交状态，poll/content/DELETE 共用操作锁；失败时先尽力 DELETE 再停自身进程。
- [x] 接入 fl2va/ref2va；保留 shots 和缺 frames 的原 CLI 行为（HTTP 默认帧数未实测），CLI 前 yield_gpu 不带旧参数。
- [x] 超分仅发送顶层 input（单个视频路径）与 upscaler（宿主选定权重文件名），不发 prompt/model，不自动回退。
- [x] 保留发送后 outcome_unknown，补齐忙/queued/free 失败重试、parked 重建与 1800 秒计时测试。
- [x] 更新操作手册，明确真实实测、help 与 mock 的边界，不再以其他来源覆盖实测契约。
- [x] 用外置 dev Python 运行定向测试、docs:ai 重生成与完整 ci:local；核对最终差异与中间产物。

## 本轮验证记录

基线 HEAD：`b754886b94b4f06c8c2c2f3281e8832b1fefb117`；验证对象为本轮未提交工作树，不冒充已提交或已推送的 PR HEAD。

- 定向命令：`python -B -m unittest scripts.test_backend_tela_serve scripts.test_backend_video_postproc -q`，62 项通过（2026-12-13）。新增 Tela 用例均为 HTTP/进程 mock，不加载模型。
- 使用外置 dev Python 执行 `bun run docs:ai`，生成成功；最终 `docs:ai:check` 通过。
- 最终 `ZANE_PYTHON=<dev Python> bun run ci:local` 返回 0；Python 全发现测试门禁通过，Bun 70 pass / 0 fail，typecheck、lint、worktree 与文档结构门禁均通过。
- `git diff --check` 通过。未创建编译二进制、下载文件或测试脚手架；新增计划与源码/测试/手册为交付内容。
- 本轮未启动真实 serve 推理，未修改生产设置，未部署、合并、提交或推送。当前工具集无 Task 子代理工具，未取得独立评审，不将自查冒充独立评审。

## 未验证与限制

HTTP 单视频 input、本地 refs/首尾帧/音频路径、multipart 上传、canvas/latent 输入没有真实端到端验证。serve 可能拒绝本地路径，此时返回失败并保留未知结果，禁止自动重放。用户未实测 content 下载，本轮只 mock 验证其路径与 MP4 检查。真实视频/RelayVSR 推理、音轨与 GPU 稳定性不在本轮验证范围。
