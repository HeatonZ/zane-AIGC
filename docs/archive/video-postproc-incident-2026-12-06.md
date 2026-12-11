# 视频后处理模型验证蓝屏事件（2026-12-06）

## 结论

非量化 RelayVSR x2 在当前 Windows 主机上未能完成一次独立推理。两次启动都在模型加载后出现 Windows 内核崩溃并重启。真实推理停用，代码集成使用假模型验证。

这不是普通的 Python 异常或显存不足错误；它是 Windows BugCheck。没有证据指向 `core.code` 或工作台运行状态机，因为这两个组件尚未接入本次模型验证。

## 已验证

- 官方非量化 `wan_x2.safetensors` 已完整下载，长度 10,127,172,392 字节，SHA-256 为 `12c0469ee5cdeb7adc180eb8704d074fa078f73332ee08827fc1ed932132cb4d`。
- 官方 `flash_x2.safetensors` 长度为 127,759,464 字节，SHA-256 为 `b5bb0339acb5b52545911ea29a51b4c5b805776a779222b5a14591571f42e21c`。
- RIFE 独立运行通过：合成 540×960 素材从 24 fps 补到 30 fps、输出 20 帧、音画时长差约 0.7 毫秒；官方 benchmark 1024×768 素材从 24 fps 补到 30 fps、输出 60 帧、原声保留。RIFE 峰值显存约 771 MiB。
- RIFE runner 不导入 ComfyUI；官方 RelayVSR runner 能导入并加载非量化 x2 模型（日志记录加载约 10–12 秒）。

## 崩溃证据

- 2026-12-06 08:34：`BugCheck 0x00020001`，参数 `(0x28, 0x1, 0x29b92701, 0xfc810000)`，minidump `C:\Windows\Minidump\120626-11187-01.dmp`。该签名在 2026-09-27 和 2026-10-31 也出现过，说明主机此前已有同类不稳定记录。
- 2026-12-06 09:25：`BugCheck 0x0000005c`，minidump `C:\Windows\Minidump\120626-9453-01.dmp`。
- 两次都伴随未正常关机 `Kernel-Power 41`，并在重启后出现 WHEA 硬件事件记录；WHEA 原始记录包含 `PCIROOT(0x0)` 设备路径。
- 当前显卡：NVIDIA GeForce RTX 5070 Ti，驱动 `621.40`，显存 16,303 MiB；系统启用了 Hyper-V/WSL。

上述证据只能确认“重 GPU 推理与重启强相关”，不能仅凭事件日志断言唯一根因。要确认具体故障驱动/硬件组件，需要对 minidump 执行 `!analyze -v`，并结合 NVIDIA 驱动、供电与 PCIe 状态检查。

## 当前安全状态

- 已停止 RelayVSR；当前没有模型推理或下载进程。
- 未重启工作台、Hermes Gateway 或 ComfyUI。
- 未删除 minidump、模型权重或验证样片。
- `core.code`、管理员设置和 MCP 已接入代码环境，工作台与 Python runner 均阻断实际推理。

## 建议的下一步

1. 先在这台主机之外或用另一张/另一台 GPU 完成非量化 RelayVSR 验证；在根因未明确前不要再次运行该模型。
2. 安装 Windows Debugging Tools，对两个 minidump 运行 `!analyze -v`，确认异常模块、堆栈和 WHEA 记录类型。
3. 检查 NVIDIA 驱动版本兼容性、12VHPWR/供电连接、PCIe 插槽与电源余量；如驱动有已知 50 系崩溃问题，换用经验证的版本后再做受控小尺寸测试。
4. 只有硬件稳定性验证通过后，才恢复本设计的 Task 1 gate。即使恢复，也先跑单帧/极短低分辨率样片并监控 GPU 功耗、温度和 WHEA 事件，再考虑完整视频。
5. 正式工作台场景迁移仍需单独业务授权；当前没有自动替换任何已发布版本或历史运行。

## 2026-12-11 补记

2026-12-11 的 RelayVSR 迁移改用 Tela 0.5.19 自带的 C++/CUDA 原生 RelayVSR（`relayvsr:x2`），与本文记录的 Python/ComfyUI custom-node 路径不是同一条实现。新路径已接入 v2 `video_postprocess`，但本次迁移没有在真实 GPU 上执行 RelayVSR 推理，也没有进行生产部署或场景发布。

本补记不改变本文结论：旧 v1 RelayVSR 计划仍返回 `VIDEO_POSTPROC_VALIDATION_BLOCKED`，Tela 新路径不解除该阻断；在完成受控真实验证前，仍按上述建议处理。
