# audio.cpp TTS provider 与设置接入

## 范围

新增 core.audiocpp_tts（IndexTTS2 / Ming3），一次整段台词与单条参考音生成一条已归档 WAV；新增 audiocpp-tts 设置 GET/PATCH/check 和同源 MCP。沿用 compat 提交、媒体解析、GPU exclusive 和受控子进程。禁止修改 scene-packages、生产数据/设置和手工重启。

## 实施

1. 先补 provider / 设置路由 / 核心能力一致性红测。
2. 实现 family、语言、text、reference_audio、reference_text、seed 严格校验；检查 CLI/模型文件；临时目录 one-shot CLI，取消/超时/失败归一化；真实 WAV 校验和媒体归档。
3. 实现 revision CAS 设置、后端白名单及 CLI --version 只读探测，补契约生成物。
4. 至少三组变异全部 KILLED 后恢复；C 级全量 bun run ci:local；独立 reviewer 核对精确 HEAD 并评论。
5. 评审通过后在合并窗口以最新 main 升 patch 版本并同步锁文件，最终候选全量门禁，squash 合并与清理。

## 验证与风险

测试使用临时资源与 mock run_process，不接触 8799。Python 使用主仓库现有 v2-real-venv；typecheck 使用当前仓库 --force 防止 tsbuildinfo 假绿。contracts.py 为热更新 protected 文件，不能纯热更；由总协调在空闲窗口安排既有部署重启与生产验收。

## 验证证据（实施完成后）

- `F:/code/zane-drama/.local/v2-real-venv/Scripts/python.exe -B -m unittest scripts.test_backend_audiocpp_tts scripts.test_backend_capability_catalog -q`：12 tests OK（新增 9 个 TTS/设置测试 + 能力目录一致性）。
- `ZANE_PYTHON=F:/code/zane-drama/.local/v2-real-venv/Scripts/python.exe bun run ci:local`：EXIT=0；`test:python` ok；Bun 367 pass / 0 fail（42 files）。
- 变异 4 组全部 KILLED 后恢复：放开 family 白名单、删除 provider 注册、移除模型文件存在校验、移除 WAV 完整性校验。
- 真实 CLI（只读本机模型/样音，不触生产）：`audiocpp_cli.exe --task clon --family index_tts2 --backend cpu ...` 成功，0.9.8 输出 PCM16 WAV；再用同一 provider 对真实 CLI 冒烟返回 `completed`，归档 1 条 audio_list。
- 未验证：Ming3 模型文件不存在，未做 Ming3 真实推理；未创建/修改生产场景与设置；未重启 8799；未验证生产 compat 提交全链路。

## 调研裁决

- 基线 origin/main 为 0.15.41；当前 tracked tree 没有 mvp.js、_WORKBENCH_* 白名单或 server_py.version 模块，现有 music 直接经 OperationRegistry 注册。以当前 main 的真实权限与路由契约接入，不恢复已不存在的旧入口；合并窗口入口待核实。
- 本机 models 目录没有 Ming3 模型目录；不猜文件名、不设置生产行，保留 ming3TtsModelPath 可配置字段，缺失模型 fail closed。IndexTTS2 已有实测材料不等于本次 provider 的真实推理验收。
- 本次不创建 voice_audiocpp_tts 场景（交付纪律禁止 scene-packages 与生产场景修改），由总协调负责上线后场景接线与验收。
