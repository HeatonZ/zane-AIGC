# 独立视频后处理

`core.code` 可提交 RIFE 补帧与 Tela RelayVSR x2 超分计划（声明和计划均为 version 2）。宿主读取一项已授权的归档视频，经过同一 GPU 独占队列安排两段推理，结果通过两个 `video_list` 端口交给后续步骤。RIFE 使用独立 Python runner；超分使用 Tela 0.5.19 原生 `relayvsr:x2`，不连接 ComfyUI 服务。RIFE runner 负责裁头与补帧，FFmpeg 负责音轨裁剪、封装和必要的确定性缩放。默认超分输出短边为 1080p：竖屏源输出 1080×1920，横屏源输出 1920×1080；显式输出宽高必须保持源宽高比且短边不小于源视频。

## 当前状态

Tela 0.5.19 的 RelayVSR 路径已接入代码，但本次迁移没有在真实 GPU 上运行 RelayVSR 推理，也没有部署生产或迁移已发布场景。真实短片、音轨回封装与显存/稳定性仍需在 GPU 空闲时单独验收。旧 RelayVSR v1 计划永久返回 `VIDEO_POSTPROC_VALIDATION_BLOCKED`；2026-12-06 蓝屏事件记录见 [事件归档](../archive/video-postproc-incident-2026-12-06.md)。Tela 新的 C++/CUDA RelayVSR 是另一条路径，不解除该 v1 阻断。

## 配置与就绪

后处理设置（`get_video_postproc_settings` / `patch_video_postproc_settings`）保存启用开关、Python、RIFE runner、RIFE 根目录与权重、ffprobe 和单次超时。Tela 可执行文件、模型根目录、设备与 serve 开关由 `get_tela_settings` / `update_tela_settings` 提供，不复制到后处理设置。场景不能指定 CLI、模型、Python 或权重路径。Windows 默认 Tela CLI 为 `D:\soft\tela\tela.exe`，模型根目录为 `D:\project\comfyui\models`，实际以本机 Tela 设置和模型目录为准。

`check_video_postproc_readiness` 只读检查并返回 `relayVsr` 对象：

- `ditFound`：RelayVSR DiT 权重存在。候选文件名为 `relayvsr_x2_lightx2v_int8_convrot.safetensors`、`relayvsr_x2_lightx2v_bf16.safetensors` 或 `relayvsr_x2_lightx2v_fp16.safetensors`，可位于模型根目录的 `diffusion_models/` 或 `upscale_models/`。
- `vaeFound`：RelayVSR Flash VAE 权重存在。候选文件名为 `relayvsr_flash_vae_x2_fp32.safetensors`、`relayvsr_flash_vae_x2_bf16.safetensors` 或 `relayvsr_flash_vae_x2_fp16.safetensors`，可位于 `vae/` 或模型根目录。
- `executableExists`：Tela 可执行文件存在。
- `versionSupported`：Tela `--version` 可读且版本不低于 0.5.19。

`ready` 还要求后处理已启用并配置完整，Python、runner、ffprobe 与 RIFE 目录/权重均存在。检查只读取本地文件和 Tela 版本，不启动 RIFE 或 RelayVSR 推理，也不生成媒体。

## 执行与输出

RIFE 由固定 Python runner 完成裁头与补帧，只产出 `interpolated.mp4`；宿主随后通过与 image、fl2va/ref2va 共用的受管 serve 完成超分。`serveEnabled` 缺省为 true；关闭或 manager 未装配都明确失败，不回退 `render` CLI。

超分向 `POST /v1/videos` **multipart** 上传已授权视频到 `ref` 文件字段，并发送表单 `upscaler=<权重文件名>`，不发 prompt/model、不传本地路径。已有真实 Tela 0.5.19 实测证据：128×128 输入生成 256×256 MP4。提交接受 200/202，读取 job，轮询 queued/in_progress/completed/failed，下载 `/v1/videos/<id>/content` 并尽力 DELETE。此证据只确认独立超分契约，不能推广到生成用参考图/视频/音频或首尾帧 data URI；这些未知媒体字段在启动/发送前拒绝。视频生成必须显式 frames，非空 shots 明确失败。

所有发送后断连、取消及停止失败保持 `outcome_unknown`，不得重复提交；清理错误不能覆盖成 sent=False。未确认进程退出时保留进程、Job 与系统租约，禁止第二个实例。Windows 使用 STARTUPINFOEX JOB_LIST 在 CreateProcess 内原子加入 kill-on-close Job，没有晚分配窗口。未知 Tela 进程只检测，不自动终止。启动签名改变时先 free 再重建；空闲默认最后活动/任务结束后 **1800 秒**，既有 DB 设置不在本轮修改范围。

RelayVSR x2 的原始输出是 RIFE 输入的 2 倍尺寸。若与计划目标宽高不同，宿主使用与 ffprobe 同目录的 ffmpeg 确定性缩放到目标宽高（libx264 CRF 14 / slow，先移除音轨），再从 RelayVSR 原始输出复制原音轨回封装；尺寸已匹配时不缩放，无音轨时不做回封装。最终由宿主用 ffprobe 校验宽高、帧率、帧数、时长和音轨，任一不符即失败。RelayVSR 原始输出与宿主后处理单文件输出上限均为 8 GiB。

RIFE 输出使用 libx264 CRF 14 / slow；RIFE 推理按 8 帧分块批量执行，显存占用有界。RIFE 24→30 直接按源时间 `0、0.8、1.6、2.4、3.2、4…` 插值；不要采用先补到 48fps 再抽到 30fps 的间接路径，因为最近帧选择会让相邻输出交替跨 1/2 个 48fps 帧，增加运动步幅不均。本机 4 秒 756×1344 对照样片中，直接补 30 的相邻帧位移逐段波动中位数约 14%，48 抽 30 约 32%。RIFE checkpoint 以 `module.` 前缀保存时，加载器必须规范化键名并严格核对全部张量形状；旧版 `Model.load_model()` 会匹配到 0 个训练参数，属于失败静默回退，不得用其成功退出码当作加载证据。

系统「工作流超时」是单步上限，默认 10 分钟会先于 runner 的 3600 秒设置终止长片，正式处理长视频前须在系统设置里调高到实际需要的时长。

可导入的 v2 场景结构见 [`examples/scenes/video-postproc-seedvr2.json`](../../examples/scenes/video-postproc-seedvr2.json)。文件名保留历史名称，内容使用 Tela RelayVSR 标签。它仅供迁移草稿时参考；保留音轨与输出端口后，须由管理员核对当前草稿、校验并显式发布。

## 隔离回归

```powershell
bun run ci:local
bun run test:python
```

Python 测试覆盖宿主计划校验、RIFE 与 RelayVSR 阶段拆分、serve-only 适配与归档；HTTP MCP 读写仍由 `bun run ai:doctor` 核对同源契约。MCP 测试用临时工作区发布草稿，并在配置响应断开后按原设置 ID 和 revision 对账。`test:python` 已接入 `bun run ci:local`：它用短合成片段和确定性假 RIFE 检查补帧输出、帧率、帧数、音轨存在与音轨时长；本机存在 CUDA、RIFE 源码与权重时，还会加载真实训练检查点验证 RIFE 的加载与末帧边界，否则跳过该集成用例。RelayVSR 的真实 GPU 推理、真实音频样片的音轨回封装和稳定性仍需在 GPU 空闲时单独验收；不要在 Tela 或 ComfyUI 占用 GPU 时测试。
