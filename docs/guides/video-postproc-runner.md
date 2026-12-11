# 独立视频后处理

`core.code` 可提交 RIFE 补帧与 Tela RelayVSR x2 超分计划（声明和计划均为 version 2）。宿主读取一项已授权的归档视频，经过同一 GPU 独占队列安排两段推理，结果通过两个 `video_list` 端口交给后续步骤。RIFE 使用独立 Python runner；超分使用 Tela 0.5.19 原生 `relayvsr:x2`，不连接 ComfyUI 服务。RIFE runner 负责裁头与补帧，FFmpeg 负责音轨裁剪、封装和必要的确定性缩放。默认超分输出短边为 1080p：竖屏源输出 1080×1920，横屏源输出 1920×1080；显式输出宽高必须保持源宽高比且短边不小于源视频。

## 当前状态

Tela 0.5.19 的 RelayVSR 路径已接入代码，但本次迁移没有在真实 GPU 上运行 RelayVSR 推理，也没有部署生产或迁移已发布场景。真实短片、音轨回封装与显存/稳定性仍需在 GPU 空闲时单独验收。旧 RelayVSR v1 计划永久返回 `VIDEO_POSTPROC_VALIDATION_BLOCKED`；2026-12-06 蓝屏事件记录见 [事件归档](../archive/video-postproc-incident-2026-12-06.md)。Tela 新的 C++/CUDA RelayVSR 是另一条路径，不解除该 v1 阻断。

## 配置与就绪

后处理设置（`get_video_postproc_settings` / `update_video_postproc_settings`）保存启用开关、Python、RIFE runner、RIFE 根目录与权重、ffprobe 和单次超时。Tela 可执行文件、模型根目录、设备与 serve 开关由 `get_tela_settings` / `update_tela_settings` 提供，不复制到后处理设置。场景不能指定 CLI、模型、Python 或权重路径。Windows 默认 Tela CLI 为 `D:\soft\tela\tela.exe`，模型根目录为 `D:\project\comfyui\models`，实际以本机 Tela 设置和模型目录为准。

`check_video_postproc_readiness` 只读检查并返回 `relayVsr` 对象：

- `ditFound`：RelayVSR DiT 权重存在。候选文件名为 `relayvsr_x2_lightx2v_int8_convrot.safetensors`、`relayvsr_x2_lightx2v_bf16.safetensors` 或 `relayvsr_x2_lightx2v_fp16.safetensors`，可位于模型根目录的 `diffusion_models/` 或 `upscale_models/`。
- `vaeFound`：RelayVSR Flash VAE 权重存在。候选文件名为 `relayvsr_flash_vae_x2_fp32.safetensors`、`relayvsr_flash_vae_x2_bf16.safetensors` 或 `relayvsr_flash_vae_x2_fp16.safetensors`，可位于 `vae/` 或模型根目录。
- `executableExists`：Tela 可执行文件存在。
- `versionSupported`：Tela `--version` 可读且版本不低于 0.5.19。

`ready` 还要求后处理已启用并配置完整，Python、runner、ffprobe 与 RIFE 目录/权重均存在。检查只读取本地文件和 Tela 版本，不启动 RIFE 或 RelayVSR 推理，也不生成媒体。

## 执行与输出

RIFE 由固定 Python runner 完成裁头与补帧，只产出 `interpolated.mp4`；TypeScript 宿主随后调用 Tela 完成超分。`serveEnabled` 开启时优先使用常驻 Tela serve 的独立视频超分接口：请求只带一个输入绝对路径 `refs`，不发送 prompt 或 model，`options` 固定为 `upscaler=relayvsr:x2`。仅当 serve 明确返回能力级不支持（`TELA_SERVE_UNSUPPORTED`）时才回退到固定 CLI；其他启动失败、超时、状态错误或进程失败不会静默降级。`serveEnabled` 关闭时直接使用固定 CLI 参数 `render --models <modelsPath> --device <device> --input <input> --upscaler relayvsr:x2 --output <output>`。

RelayVSR x2 的原始输出是 RIFE 输入的 2 倍尺寸。若与计划目标宽高不同，宿主使用与 ffprobe 同目录的 ffmpeg 确定性缩放到目标宽高（libx264 CRF 14 / slow，先移除音轨），再从 RelayVSR 原始输出复制原音轨回封装；尺寸已匹配时不缩放，无音轨时不做回封装。最终由宿主用 ffprobe 校验宽高、帧率、帧数、时长和音轨，任一不符即失败。RelayVSR 原始输出与宿主后处理单文件输出上限均为 8 GiB。

RIFE 输出使用 libx264 CRF 14 / slow；RIFE 推理按 8 帧分块批量执行，显存占用有界。RIFE 24→30 直接按源时间 `0、0.8、1.6、2.4、3.2、4…` 插值；不要采用先补到 48fps 再抽到 30fps 的间接路径，因为最近帧选择会让相邻输出交替跨 1/2 个 48fps 帧，增加运动步幅不均。本机 4 秒 756×1344 对照样片中，直接补 30 的相邻帧位移逐段波动中位数约 14%，48 抽 30 约 32%。RIFE checkpoint 以 `module.` 前缀保存时，加载器必须规范化键名并严格核对全部张量形状；旧版 `Model.load_model()` 会匹配到 0 个训练参数，属于失败静默回退，不得用其成功退出码当作加载证据。

系统「工作流超时」是单步上限，默认 10 分钟会先于 runner 的 3600 秒设置终止长片，正式处理长视频前须在系统设置里调高到实际需要的时长。

可导入的 v2 场景结构见 [`examples/scenes/video-postproc-seedvr2.json`](../../examples/scenes/video-postproc-seedvr2.json)。文件名保留历史名称，内容使用 Tela RelayVSR 标签。它仅供迁移草稿时参考；保留音轨与输出端口后，须由管理员核对当前草稿、校验并显式发布。

## 隔离回归

```powershell
npm run test:file -- server/domain/videoPostprocContracts.test.ts server/execution/videoPostprocProcess.test.ts server/services/videoPostprocService.test.ts server/api/videoPostprocRoutes.test.ts server/mcp/videoPostproc.test.ts server/execution/telaServe.test.ts server/execution/relayVsrUpscaler.test.ts
npm run test:python
```

前一组覆盖宿主计划校验、RIFE 与 RelayVSR 阶段拆分、serve/CLI 适配、归档和真实 stdio MCP 进程。MCP 测试用临时工作区发布草稿，并在配置响应断开后按原设置 ID 和 revision 对账。`test:python` 已接入 `npm run check`：它用短合成片段和确定性假 RIFE 检查补帧输出、帧率、帧数、音轨存在与音轨时长；本机存在 CUDA、RIFE 源码与权重时，还会加载真实训练检查点验证 RIFE 的加载与末帧边界，否则跳过该集成用例。RelayVSR 的真实 GPU 推理、真实音频样片的音轨回封装和稳定性仍需在 GPU 空闲时单独验收；不要在 Tela 或 ComfyUI 占用 GPU 时测试。
