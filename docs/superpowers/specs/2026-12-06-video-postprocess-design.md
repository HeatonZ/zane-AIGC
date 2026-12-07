# 独立视频补帧与超分设计

## 意图

在工作台内用独立 runner 替换视频补帧/超分场景对 ComfyUI 的依赖，复用 `core.code` 自定义代码编排，不新增视频专用步骤。处理顺序固定为 RIFE 补帧，再由 SeedVR2 3B FP8 输出 1080p 短边；输出补帧视频与超分视频。

## 目标与约束

- 沙箱只返回严格校验的 JSON 计划；服务端解析授权媒体、调用固定 runner、序列化 GPU 任务并归档结果。
- 模型文件名、RIFE 与 SeedVR2 CLI、Python、runner 路径都由管理员设置或代码常量决定，场景代码不能传路径、命令、URL 或模型。
- 使用已有 SQLite 服务、HTTP/MCP 管理操作、发布快照、运行媒体权限和 GPU 独占队列。
- 保留音轨、裁头帧并默认输出 1080p 短边（竖屏 1080×1920、横屏 1920×1080）；显式输出必须保持源宽高比且短边不小于源视频，FFmpeg 只用于媒体裁切、编码和音轨封装。
- 不调用 ComfyUI HTTP 服务或其进程，不使用 FFmpeg 滤镜替代模型推理。
- RelayVSR 原生非量化推理曾两次触发 Windows BugCheck，version 1 声明只为旧快照兼容，执行时明确拒绝；不尝试 INT8。
- 已发布场景不自动迁移或发布。管理员须检查对应草稿并显式发布 version 2。

## 方案

采用 `core.code` 受限宿主操作：步骤显式声明 `{type:"video_postprocess",version:2}`，返回版本化计划；宿主只接受当前运行或授权来源运行的一项归档视频，并填充 `interpolated` 与 `upscaled` 两个 `video_list` 输出。专用视频步骤与在沙箱运行 Python 都不符合工作台约定和权限边界。

## SeedVR2 运行基线

- CLI 使用 SeedVR2 `inference_cli.py`，通过仓库内 wrapper 预载 `diffusers.loaders.single_file_model` 修复可选 `flash_attn` 导入问题。
- 固定 DiT：`seedvr2_ema_3b_fp8_e4m3fn.safetensors`；固定 VAE：`ema_vae_fp16.safetensors`。服务端 readiness 对长度和 SHA-256 校验。
- SeedVR2 resolution 使用目标短边；batch size 默认 1。实测输入 5 帧、540×960、24 fps，输出 1080×1920、24 fps，用时 202.36 秒，未见新 bugcheck。
- SeedVR2 实测样片不含音频。实现必须在超分结束后重新封装裁切后的源音轨；真实带音视频闭环尚待空闲 GPU 时验证。
- 不在 Tela 或 ComfyUI 占用 GPU 时执行模型测试。RIFE 既有独立实测通过。

## 安全、迁移与验收

runner 接受服务端构造的固定 JSON 请求，只从管理员配置读取 Python、runner、SeedVR2 CLI、模型目录、RIFE 与 ffprobe 路径。输入输出限制在每次运行的隔离目录，输出通过媒体探测后才原子归档；取消和超时终止进程树并删除未发布产物。

管理配置经同一服务支持 HTTP/MCP 和 revision 冲突保护。机器契约、功能发现、AI 指南和生成文档须同步更新。实现验收使用假模型与临时数据测试；模型本机验证已由隔离实测完成。正式工作台切换和已发布场景迁移需先只读核查进程、草稿和空闲任务，再经正常草稿校验与显式发布。
