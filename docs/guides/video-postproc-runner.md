# 独立视频后处理

`core.code` 可提交 RIFE 补帧与 SeedVR2 超分计划（声明和计划均为 version 2）。宿主读取一项已授权的归档视频，经过同一 GPU 独占队列安排两段推理，结果通过两个 `video_list` 端口交给后续步骤。推理使用独立 RIFE 和 SeedVR2 3B FP8 CLI，不连接 ComfyUI 服务。FFmpeg 负责裁剪和封装音轨。默认超分输出短边为 1080p：竖屏源输出 1080×1920，横屏源输出 1920×1080；显式输出宽高必须保持源宽高比且短边不小于源视频。

## 当前状态

SeedVR2 已在不连接 ComfyUI 服务的情况下实测：5 帧 540×960、24 fps 输入放大到 1080×1920，用时 202 秒（`--batch_size 1`），未出现 Windows bugcheck。DiT 为 `seedvr2_ema_3b_fp8_e4m3fn.safetensors`（3,391,544,696 字节，SHA-256 `3bf1e43ebedd570e7e7a0b1b60d6a02e105978f505c8128a241cde99a8240cff`），VAE 为 `ema_vae_fp16.safetensors`（501,324,814 字节，SHA-256 `20678548f420d98d26f11442d3528f8b8c94e57ee046ef93dbb7633da8612ca1`）。旧 RelayVSR v1 计划永久返回 `VIDEO_POSTPROC_VALIDATION_BLOCKED`；事件记录见 [蓝屏事件](../archive/video-postproc-incident-2026-12-06.md)。

当前本机 runner 使用 `D:\project\comfyui\new\ComfyUI\.venv\Scripts\python.exe` 执行仓库内 `scripts/seedvr2_cli_wrapper.py`；包装器只预加载 diffusers 的 lazy single-file loader，再运行管理员配置的 SeedVR2 `inference_cli.py`。场景不能指定 CLI、模型、Python 或包装器路径。生产部署应继续锁定 Python/Torch/diffusers/transformers、RIFE 源码与权重、SeedVR2 CLI 与模型版本。

本机管理员配置路径：Python `D:\project\comfyui\new\ComfyUI\.venv\Scripts\python.exe`；runner `F:\code\zane-drama\scripts\video_postproc_runner.py`；SeedVR2 CLI `D:\project\comfyui\new\ComfyUI\custom_nodes\seedvr2_videoupscaler\inference_cli.py`；模型目录 `D:\soft\seedvr2-models`；RIFE 包根目录 `D:\soft\relayvsr\verification`、权重 `D:\soft\relayvsr\verification\rife\train_log\flownet.pkl`；ffprobe `F:\soft\ffmpeg-8.1.2-full_build-shared\bin\ffprobe.exe`；当前 batch size `1`。这些路径在实现时均已确认存在，服务启用后可通过管理员 `update_video_postproc_settings` 写入并运行 `check_video_postproc_readiness`。

RIFE 输出使用 libx264 CRF 14 / slow，不再使用默认 CRF 23 重新编码，避免补帧素材在送给 SeedVR2 前丢失细节；RIFE 推理按 8 帧分块批量执行，显存占用有界。SeedVR2 低显存配置采用 3B FP8、batch size 5、BlockSwap 32、I/O component swap、DiT/VAE CPU offload、VAE 编/解码 tiled（512 tile / 64 overlap）、5 帧流式 chunk 与 1 帧 temporal overlap。社区低显存示例分别给出 8–12 GB 使用 3B Q8 + batch 5 + 720 短边，以及 16 GB 使用 3B FP8 + VAE tiled + batch 5；BlockSwap 32 主要示例用于 8 GB 或 4K。本机 1080×1920 工作台实测中，batch 5 + BlockSwap 32 + VAE tiling 耗时约 217 秒，峰值约 9.7 GB；只把 batch 提到 9、仍保持 chunk_size 5 时耗时约 196 秒，峰值约 11.7 GB，吞吐提升很小。因此 batch 不应单独提高；若继续调优，应同步提高 chunk_size 与 batch 再测。系统「工作流超时」是单步上限，默认 10 分钟会先于 runner 的 3600 秒设置终止长片，正式处理长视频前须在系统设置里调高到实际需要的时长。

RIFE 24→30 直接按源时间 `0、0.8、1.6、2.4、3.2、4…` 插值；不要采用先补到 48fps 再抽到 30fps 的间接路径，因为最近帧选择会让相邻输出交替跨 1/2 个 48fps 帧，增加运动步幅不均。本机 4 秒 756×1344 对照样片中，直接补 30 的相邻帧位移逐段波动中位数约 14%，48 抽 30 约 32%。RIFE checkpoint 以 `module.` 前缀保存时，加载器必须规范化键名并严格核对全部张量形状；旧版 `Model.load_model()` 会匹配到 0 个训练参数，属于失败静默回退，不得用其成功退出码当作加载证据。

可导入的 v2 场景结构见 [`examples/scenes/video-postproc-seedvr2.json`](../../examples/scenes/video-postproc-seedvr2.json)。它仅供迁移草稿时参考；保留音轨与输出端口后，须由管理员核对当前草稿、校验并显式发布。

## 隔离回归

```powershell
npm run test:file -- server/domain/videoPostprocContracts.test.ts server/execution/videoPostprocProcess.test.ts server/services/videoPostprocService.test.ts server/api/videoPostprocRoutes.test.ts server/mcp/videoPostproc.test.ts
npm run test:python
```

前一组覆盖宿主计划校验、归档和真实 stdio MCP 进程。MCP 测试用临时工作区发布草稿，并在配置响应断开后按原设置 ID 和 revision 对账。`test:python` 已接入 `npm run check`：它用短合成片段和假模型检查两路输出、帧率、帧数、音轨存在与音轨时长；本机存在 CUDA、RIFE 源码与权重时，还会加载真实训练检查点验证 RIFE 的加载与末帧边界，否则跳过该集成用例。真实音频样片的 SeedVR2 CLI 音轨回封装仍需在 GPU 空闲时单独验收；不要在 Tela 或 ComfyUI 占用 GPU 时测试。
