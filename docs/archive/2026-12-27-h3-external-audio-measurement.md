# PR357 返工：固定参数 CPU 音轨测量

## 精确候选与范围

Tested SHA：`576fad3822958c100b93eaf3ff1e40ae0294ca2f`。测量时工作树 diff 的 SHA256 为 `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`（空差异）；不是旧 #353 或其它 PR 的证据。

原基线至当前 base 的定向核对：`eba890fd1ebe9456e57777eb7e55eaa9553eb389` → `753e47f94f76baa6c595b6a9f1a829dd94db1409` 没有修改 produce、package runtime、episode mixer、core provider。新增的是 #352 的 manifest HTTP/MCP 入参与返回校验（`input_validation.py`、package service/routes/MCP 等）和版本0.15.47，均保留，不能为本轮新字段绕过它。

## 可复验命令与产物

在本 worktree 的有效 Python 环境执行；输出目录必须是仓库内一个不存在的新目录，不覆盖或删除既有产物：

```bash
"$ZANE_PYTHON" scripts/measure_external_audio.py --output .superpowers/sdd/2026-12-27-h3-external-audiocpp/measured-new
```

此次产物：`.superpowers/sdd/2026-12-27-h3-external-audiocpp/measured-576fad3/`。包含两个原 WAV、完整prepared.wav、H3raw、lossless-mix.wav、mixed.mp4、独立reference-prepared/reference-mix和measurement.json；命令/原始probe/阈值结果在同目录及 `measurement-576fad3.log`。这是CPU声学信号代理，不是GPU、真实模型、ASR或真人实听验收。

参数预先固定：48kHz、stereo、PCM16、gain=-6dB（linear0.501187）、第二speaker延迟1250ms、whole-duration补静音、`alimiter=limit=0.794:attack=1:release=50:level=false:latency=true`；视频73帧/24fps（合法5+17n格，≥3s）。独立参考从两个原始WAV重建，不拿生产filter字符串直接当参考。

## 真实数值

| 指标 | 实测 |
| --- | --- |
| raw audio stream | **0** |
| mixed audio stream | **1** |
| raw video duration | **3.041667s** |
| mixed format duration | **3.041667s** |
| speaker starts | **0s、1.25s** |
| 无损PCM逐样本一致 | **true** |
| PCM channel samples | **292000** |
| PCM SHA256 | `85f2eaec8df56ebcd67eac7f45e24213a502a77288413dfa26959d8f972df129` |
| AAC 对齐 delay | **0 samples** |
| AAC correlation | **0.9999209432158179** |
| AAC normalized residual | **0.00016300081130674287** |
| 末句窗口1.8–2.2s RMS | **1025.4044043947165** |
| 尾部补静音2.6–3s RMS | **0.0** |

AAC阈值在测试前固定为延迟±64样本、correlation>0.995、normalized residual<0.01。没有比较有损sha作为音质/完整性证据。

| 产物 | 字节 | SHA256 |
| --- | ---: | --- |
| h3-raw.mp4 | 3519 | `8a09568da8b593fcf1acfd26651b91aa03abf19cff8aaa01296a332b268344d8` |
| prepared.wav | 432078 | `e9c9b4a6a7022f515fec85fa8a45c3acb04236fecb9b0724447b84ad4cbbd516` |
| lossless-mix.wav / reference-mix.wav | 584078 | `03f79d6e0c2413874b77d6b3786c9a5ce36648ba8806f870d0753a1bdee2a37d` |
| mixed.mp4 | 54426 | `3a13d3af7877ef99a2a334d4e3abe9649e70e830a3db3925b13a55dd3a8f74ce` |

## 此候选已验证与未验证

- 新host票据/真实mixed字节/指纹/owner校验、逐clip保留mixed及raw静音+dub、重叠对白拒绝有公共write_export CPU断言；不是只信包层/客户端mixedAudioVerified。
- quality抽帧只能回传派生字段，不能替换file/ref/来源回执；公共host回归先红后绿。
- produce混音后保留可读文本输出；先running落账、自动视听审片返回后才completed。新Bun时序断言验证审片时take仍running。
- 本次失败票据清理拒绝跨owner和已提交历史票据；child运行中取消透传已测。上传时取消、TTS/H3 process timeout矩阵、幂等mixed重放仍需继续补齐，不能称C级完成。
- 段内用户SFX当前显式报 `SEGMENT_SFX_UNSUPPORTED`，不静默忽略；用户SFX可以在整集混入并返回来源。这是仍需按验收补齐的功能缺口，不降低要求。
- 真实nested scene/最终HTTP序列化与旧全量回归还在返工。阶段candidate已先提交；本报告落盘后才跑长CI。未升版、merge、deploy、scene发布、GPU、restart或删除历史/生产数据。
