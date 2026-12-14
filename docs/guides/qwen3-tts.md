# Qwen3-TTS 本机步骤

工作台通过 `core.qwen_tts` 直接启动独立 Python runner，不经过 ComfyUI。仓库提供标准 runner：`scripts/qwen3_tts_runner.py`。

## 安装依赖

在要执行 Qwen3-TTS 的既有独立 Python 环境中安装官方包及音频写入依赖，不在源码目录内创建 venv。模型文件由管理员按本机磁盘规划准备，工作台不会自动下载模型。以下是布局模板；请按实际安装位置设置环境变量（例如 Python 3.11 + CUDA 12.8 + qwen-tts 0.1.1 环境）：

```text
QWEN3_TTS_PYTHON=<既有 Qwen3-TTS 环境的 Python 可执行文件绝对路径>
QWEN3_TTS_HOME=<Qwen3-TTS 安装根目录>
ZANE_REPO_ROOT=<当前工作台仓库绝对路径>

<QWEN3_TTS_HOME>/models/Qwen3-TTS-12Hz-1.7B-CustomVoice
<QWEN3_TTS_HOME>/models/Qwen3-TTS-12Hz-1.7B-VoiceDesign
<QWEN3_TTS_HOME>/models/Qwen3-TTS-12Hz-1.7B-Base
```

管理员应按官方仓库的 SHA256 校验三个模型的 safetensors 与 speech_tokenizer 权重；下载时不要用多源混合下载，否则可能得到大小正确但内容损坏的文件（表现为生成全零静音）。

```powershell
& $env:QWEN3_TTS_PYTHON -m pip install -U qwen-tts soundfile numpy
```

如果使用 CUDA，请按本机 CUDA 版本先安装匹配的 PyTorch。FlashAttention 属于可选优化，runner 不把它作为硬依赖。

## 工作台配置

在「集成连接 → Qwen3-TTS」保存以下配置。环境变量只用于在终端计算路径；配置框应填写计算后的实际绝对路径，不直接填写变量或占位符（工作台不自动展开它们）：

- Python 路径填写 `$env:QWEN3_TTS_PYTHON` 的值
- runner 脚本填写 `Join-Path $env:ZANE_REPO_ROOT 'scripts/qwen3_tts_runner.py'` 的结果
- 模型路径填写 `Join-Path $env:QWEN3_TTS_HOME 'models/Qwen3-TTS-12Hz-1.7B-CustomVoice'` 的结果；步骤的 `model` 只能填仓库式模型标识（例如 `Qwen/Qwen3-TTS-12Hz-1.7B-Base`），不能填绝对路径或包含 `..`，避免场景配置越过管理员设定的模型边界。runner 会按模式在同目录自动选择 CustomVoice / VoiceDesign / Base 模型
- 设备填写 `cuda:0`，CPU 环境填写 `cpu`
- 保存后先点击「检查已保存配置」，再在流程中使用步骤

## 步骤模式

- `custom_voice` 使用 CustomVoice 模型，`voice` 输入填写官方支持的 speaker，例如 `vivian`（大小写不敏感）
- `voice_design` 使用 VoiceDesign 模型，`instruct` 描述声音特征和表达方式
- `voice_clone` 使用 Base 模型，必须连接一个当前运行的 `audio_list` 参考音频。提供 `reference_text` 时使用参考文本增强克隆效果，省略时使用仅 speaker embedding 模式

步骤还可以声明 `mode` 输入并在运行时覆盖配置：

- `auto`：有当前运行的参考音频时用 `voice_clone`；没有参考音频但 `voice_description` 非空时用 `voice_design`；两者都没有时回退到 `custom_voice` 并使用 `voice` 选择的预设声线。
- 显式填写 `custom_voice` / `voice_design` / `voice_clone` 时按指定模式执行，但仍会校验该模式的必需输入。

`voice_design` 优先使用 `voice_description` 输入，其次使用配置里的 `instruct`；`custom_voice` 使用 `instruct` 作为语气指令。

runner 从标准输入读取一次 JSON，生成一个 WAV 后在标准输出写入 `{ "audioPath": "..." }`。工作台会再次检查输出路径、WAV 头和当前运行归档边界。
