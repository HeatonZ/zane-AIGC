# Tela and MiniMax H3 provider evidence

**Assessment date:** 2026-12-04

**Scope:** Desktop/local assessment of `sfumato-ai/tela` as a MiniMax H3 execution provider, including source review, a Windows CLI readiness check, and one minimal end-to-end render. Performance validation on production workloads is pending.

## Native Tela features and workbench compatibility (2026-12-09)

- **Storyboard input.** The [Tela v0.5.8 CLI](https://github.com/sfumato-ai/tela/blob/v0.5.8/docs/cli.md#L491-L504) and [v0.5.18 CLI](https://github.com/sfumato-ai/tela/blob/v0.5.18/docs/cli.md#L491-L504) support `--shots @storyboard.json`: one invocation renders the shots in order into one video. In [workbench revision `7f55218`](https://github.com/HeatonZ/zane-AIGC/blob/7f552185afc6888718b15313002b03f22553b553/server/execution/telaStep.ts#L183-L190), the `core.tela` CLI adapter passes a prompt file with `--prompt`, not a native storyboard.
- **Video server API.** [Tela v0.5.18](https://github.com/sfumato-ai/tela/blob/v0.5.18/docs/cli.md#L609-L623) provides asynchronous video jobs: submit with `POST /v1/videos`, poll by job ID, then download the result. The [workbench serve adapter at `7f55218`](https://github.com/HeatonZ/zane-AIGC/blob/7f552185afc6888718b15313002b03f22553b553/server/execution/telaServe.ts#L404-L426) sends `POST /render` and expects a synchronous result. Upgrading Tela alone does not switch the adapter to the new API.

This source comparison does not verify an installed Tela release, a three-minute 1080p render, output quality, or GPU performance.

## Tela 0.5.19 compatibility verification (2026-12-11)

- **Release pin.** Upstream `v0.5.19` was published 2026-12-10T14:25:13Z; the tag object is `50037fdcfda361b57d44fd814c416247b3c82a12` and its commit is `1210246cb48f50a7d24c2b3cb9001fd1392fdbe8`. The Windows x86_64 CU134 asset is `tela-windows-x86_64-cu134.zip`, 523,669,918 bytes, SHA-256 `1c328d872eb660052d00bacc461a8aa99a33a66af8dccd65aa86fc667d748f50`; the downloaded archive hash matched.
- **API compatibility.** The 0.5.19 server keeps the same `/v1/videos` (202 submit, status poll, content, DELETE), `/v1/images/generations`, `/v1/images/edits`, `/free`, and deprecated `/render` surfaces used by the workbench. `--allow-local-paths`, `--allow-legacy-render`, loopback `--listen`, and `--preview off` still work. `--api-key` is optional and off by default, so the loopback serve configuration needs no credential. No workbench source change was required for this release.
- **Isolated executable check.** `tela --version` reported `sfumato tela 0.5.19 (abi v5)`. `doctor --json` reported RTX 5070 Ti, compute capability 120, `support: supported`, 16,275 MB VRAM, and working ffmpeg/ffprobe. The extracted package was run from its own directory with workspace-local `TEMP`/`TMP`/`TELA_CACHE`, not from the production install.
- **Configured video stack.** A direct serve used the current hybrid INT8 checkpoint, NVFP4 text encoder, video/audio VAEs, and `h3/pika_h3_flex_fl2va_v1_bf16.safetensors:1`. Tela reported `LoRAs pika_h3_flex_fl2va_v1_bf16 1.0 fold`, loaded in about 134 s, and was ready with `preload_codecs=true`.
- **Video API smoke.** `POST /v1/videos` at 320x320, 5 frames, seed 20261211, `steps=4`, `sampler=lcm` returned 202, completed, downloaded 31,058 bytes, and decoded as H.264 320x320 at 24 fps with 5 frames (SHA-256 `808897a09b55b5434a93d17b2c40c0cd6569f9e9db7f6b63a975796a0db6d157`). DELETE returned 200; `/free` returned 15,033 MB free.
- **Legacy FP4 smoke.** The current video scene uses `attnQuant=fp4`, which the workbench sends through the legacy `/render` fallback. `POST /render` with `options: ["steps=4","sampler=lcm","quant=attn=fp4"]` returned `ok:true` and wrote 31,107 bytes of H.264 320x320/5-frame video (SHA-256 `927c028b996aa9823b6abd115796b5db822a3e337bc7e2f1d7cfd06d68bae76f`).
- **Image API smoke.** With the image INT8 checkpoint and image VAE, `POST /v1/images/generations` at 512x512, seed 20261211, `response_format=b64_json`, `output_format=png`, `steps=4`, `sampler=lcm` returned 200 and a valid 512x512 RGB PNG of 466,250 bytes (SHA-256 `39c790ecac49c342373b54ce347eaced58625718a49a3d8ce592984dc6983445`).
- **Production binary switch.** After confirming the production workbench and Tela serve were idle, the running 0.5.18 serve was stopped and the install directory was copied to a timestamped backup (26 files, 1,658,895,859 bytes). The 0.5.19 `tela.exe`, `tela.dll`, and `h3.dll` were installed in both the install root and `bin`; both executables report `sfumato tela 0.5.19 (abi v5)`, and `doctor --json --models ...` reports `ok:true`. The first production render started a fresh serve with `version:"0.5.19"`, `ready:true`, and the same startup flags and model/LoRA configuration as 0.5.18.
- **Production workbench smoke.** A controlled run on the published “AI视频生成” scene (version `02d5bc3a-c4af-41f7-838f-61178d9804be`, run `5e02efd7-39e4-40c2-ae44-40a05b0e2c9a`) used `mp=0.4`, `1:1 (Square)`, 3 seconds, and no references. The parameter step produced 640x640/73 frames; `tela_first_last_video` (FL2VA with `attnQuant=fp4`, which uses the legacy `/render` fallback) completed in 108.9 s, and the run completed. The downloaded output is 923,526 bytes, SHA-256 `8c314064d025b0d87e4b358b807e2a44f8b59db204337f9bfa363306fb094f8f`, H.264 640x640 at 24 fps with 73 frames plus an AAC track of 97 frames, duration 3.042 s. Tela `/health` remained `ok:true`, `ready:true`, with zero queued or in-progress jobs; `/free` returned 15,033 MB. The production workbench process and release ID were unchanged (`05d25f3a-14f9-4462-8526-a4494a8eb3d9`); only the Tela binaries changed.
- **Still unverified.** Image edits with real reference files, long-running multi-window video, subjective audio quality, and a production image-generation smoke.

## Tela 0.5.21 compatibility verification (2026-12-15)

- **Release pin.** Upstream `v0.5.21` was published 2026-12-14T16:36:25Z (skipping `v0.5.20`, published 2026-12-12). The Windows x86_64 CU134 asset is `tela-windows-x86_64-cu134.zip`, 479,485,050 bytes, SHA-256 `44669d715816fa1e16beb6280f7038b1ba4117d0d5d1da2921e0be25feae996b`; the downloaded archive hash matched.
- **Isolated executable check.** Extracted to its own directory with workspace-local `TEMP`/`TMP`/`TELA_CACHE` (production install untouched). `tela --version` reported `sfumato tela 0.5.21 (abi v5)`; `doctor --json --models …` reported RTX 5070 Ti, compute capability 120, `support: supported`, CUDA 13.4 (`cuda_architectures 86,89,120`), 16,275 MB VRAM, ffmpeg/ffprobe working, and all model components found (4 checkpoints, 51 LoRAs, 15 text encoders, 17 VAEs, `missing_components: 0`).
- **API compatibility.** 0.5.21 keeps the same `/health`, `/free`, `/v1/images/generations`, `/v1/images/edits`, `/v1/videos` (submit/poll/content/DELETE) surfaces and the same `serve` startup flags (`--preview`, `--models`, `--checkpoint`, `--listen`, `--api-key`, `--preset`, `--device`, `--lora`, `--quant`, `--text-encoder`, `--image-vae`/`--video-vae`/`--audio-vae`/`--video-vae-decode`, `--vram-budget`). Additions in this release (`--dub`, `--extend`, `--guidance/--slg`, `--metadata`, `--from`, `/v1/refmods`, `/livez`, `/readyz`, `/metrics`, RelayVSR `x4`) are additive; the workbench's fixed `relayvsr:x2` selector and its CLI/HTTP paths are unchanged. No workbench source change was required.
- **Serve health.** Isolated serve on a temporary loopback port reported `/health` 200 immediately, `version:"0.5.21"`, `ready:true` after model load (~55 s image, ~70 s video), `preload_codecs:true`, and `/livez` 200. On this 16 GB card `--vram-budget auto` parks the router/aux weights on host (`host_resident_bytes ≈ 25.8 GB`) as in 0.5.19.
- **Image API smoke.** `POST /v1/images/generations` (image INT8 checkpoint, image VAE), 512x512, `steps=4`, `response_format=b64_json` returned 200 in 6.0 s and a valid 512x512 RGB PNG (282,973 bytes, SHA-256 `174fc42512deea4fe7a22c00414485081cf8711e560635af16347bf4a2bba043`).
- **Video API smoke.** `POST /v1/videos` (hybrid INT8 checkpoint, NVFP4 text encoder, video/audio VAEs, `pika_h3_flex_fl2va_v1_bf16:1` LoRA, `quant attn=fp4`), 320x320, 5 frames, `steps=4` returned 202, polled to `completed`, content 200 (45,105 bytes, SHA-256 `7f9b1c78c9a0442761941450ba68bfe077ced04df07ac1c953e307726f721fbe`), decoded as H.264 320x320 5 frames + AAC, DELETE 200.
- **CLI one-shot paths.** `tela render` with `--ref` produced a valid 512x512 PNG (222,625 bytes, SHA-256 `51aba951f3f1e037ac620a40e66dbf2558c0c547c896df66213e71ac6e0b565a`) and a valid 320x320 5-frame H.264+AAC video (48,760 bytes, SHA-256 `ebaaf4c459a411bf2f87c36e9dca19a9463e7cc89485cca11368c7d2574fc158`), confirming the workbench's CLI fallback for local reference media.
- **RelayVSR x2 upscale.** CLI `--upscaler relayvsr:x2` upscaled the 320x320 clip to 640x640 (132,615 bytes, SHA-256 `495e7ed6eb526d490057554bb6964135d45e4d2e162453f40cecc476e6c0ffe9`); serve multipart (`ref` upload + `upscaler=relayvsr_x2_lightx2v_int8_convrot.safetensors`) upscaled to 640x640 (130,802 bytes, SHA-256 `141673282d58db0563deb43a8d2110490a58d1fcf504a187fb23e9f56cdf5de2`). Both outputs are H.264 640x640 5 frames + AAC.
- **Expected non-regression.** `POST /v1/images/edits` with a local `refs` path is rejected (`local file paths are not allowed over HTTP for 'refs'`) — the same 0.5.19 behavior; the workbench already routes any local reference media to CLI one-shot (`has_local_refs` → serve = None). `--video-vae`/`--audio-vae`/`--video-vae-decode` are hidden CLI flags accepted by serve/render in both 0.5.19 and 0.5.21.
- **Production untouched.** Production Tela at `<TELA_INSTALL_DIR>` remained `sfumato tela 0.5.19 (abi v5)` and the workbench `/api/health` stayed ok; only the isolated candidate was exercised. **Still unverified until production switch:** production binary replacement, production serve `/health` on 0.5.21, and a production workbench smoke run.

## Tela 0.5.22 compatibility verification (2026-12-16)

- **Release pin.** Upstream `v0.5.22` was published 2026-12-16T00:01:37Z. The Windows x86_64 CU134 asset is `tela-windows-x86_64-cu134.zip`, 479,937,854 bytes, SHA-256 `7de7cda1ccf16f6b56bc30c4e139a428a7bb791be1f83a6e863446692374efbc`; the downloaded archive matched the upstream `SHA256SUMS.txt`.
- **Isolated executable check.** Extracted to an isolated directory with workspace-local `TEMP`/`TMP`/`TELA_CACHE` (production install untouched). `tela --version` reported `sfumato tela 0.5.22 (abi v5)`. `doctor --json` reported RTX 5070 Ti, compute capability 120, `support: supported`, CUDA 13.4, ffmpeg/ffprobe available, and 4 checkpoints / 51 LoRAs / 15 text encoders / 17 VAEs with `missing_components: []`.
- **API compatibility.** The 0.5.22 release changes H3 quantization, VAE decoding, HTTP API compliance, CUDA race handling, and Windows VRAM reservations, but the workbench's current serve flags, `/health`, `/livez`, `/free`, `/v1/images/generations`, `/v1/images/edits`, `/v1/videos` (submit/poll/content/DELETE), and CLI `render` paths were rechecked end to end on the candidate. No workbench source change was required.
- **Serve health and VRAM.** Isolated serve on a temporary loopback port reported `version:"0.5.22"`, `status:"ok"`, `ready:true` after model load (about 55 s image, 50 s video), `preload_codecs:true`, `/livez` 200, and `host_resident_bytes` about 25.9 GB with about 2.8 GB free VRAM on this 16 GB card. `POST /free` returned `ok:true` with about 15.0 GB free VRAM.
- **Image API smoke.** `POST /v1/images/generations` (image INT8 checkpoint, image VAE), 512x512, `steps=4`, `response_format=b64_json` returned 200 in 6.0 s and a valid 512x512 RGB PNG (328,673 bytes, SHA-256 `96d62bb991af07217f7cc5c17a77636236b33f64751a1b684643294292a30234`). The response added `model` and `background:"opaque"` fields; the workbench's `data[0].b64_json` path is unchanged.
- **Video API smoke.** `POST /v1/videos` (hybrid INT8 checkpoint, NVFP4 text encoder, FL2VA LoRA, `quant attn=fp4`, video/audio VAEs), 320x320, 5 frames, `steps=4` returned 202, polled to `completed`, content 200 (26,922 bytes, SHA-256 `53b10937342213ecfa122a3a2d2fe8a23b6833b63a172fd5da43d3aa96b22c78`), decoded as H.264 320x320 5 frames, and DELETE 200.
- **CLI one-shot paths.** `tela render` with `--ref` produced a valid 512x512 PNG (177,896 bytes, SHA-256 `063af509c1ebe56731d6999eaa1767637384e57a1b9876e784898dd31cecc037`) and a valid 320x320 5-frame H.264 video (SHA-256 `bab4db18dd9f2de050ba22e4a0fc250cb087c26a2ac6a979d81d7451934bd02c`), confirming the workbench's CLI fallback for local reference media.
- **RelayVSR x2 upscale.** CLI `--upscaler relayvsr:x2` with explicit `--size 320x320` upscaled the 320x320 clip to 640x640 (SHA-256 `42851a484bcb99ce4a16c4aff7a06ce784bd9838508b44cd0d82208311c08a27`). The workbench's actual serve multipart path (`ref` upload plus form `upscaler=relayvsr_x2_lightx2v_int8_convrot.safetensors`) returned a 202 job and a valid H.264 640x640 5-frame MP4 (69,443 bytes, SHA-256 `176b5425ae8710b5ca40db050521c30e74503c181074b15b046b0f7dc3938054`).
- **Expected non-regression.** `POST /v1/images/edits` with a local `refs` path is still rejected with `local file paths are not allowed over HTTP for 'refs'`; the workbench already routes local reference media to CLI one-shot. The new `text=int4 → W4A8` routing and native FP16 video VAE decoder are opt-in flags not used by the current workbench configuration.
- **Production untouched.** Production Tela at `<TELA_INSTALL_DIR>` remained `sfumato tela 0.5.21 (abi v5)`, no Tela process was left running, and the workbench `/api/health` stayed ok. **Still unverified until production switch:** production binary replacement, production serve `/health` on 0.5.22, and a production workbench smoke run.

## Tela 0.5.23 compatibility verification (2026-12-16)

- **Release pin.** Upstream `v0.5.23` was published 2026-12-16T15:08:31Z. The Windows x86_64 CU134 asset is `tela-windows-x86_64-cu134.zip`, 480,180,803 bytes, SHA-256 `7b345092fd3275c417b1a3fb90b2b7b94cc9ca97d015395399b573aedf60bc0a`; the downloaded archive matched the upstream `SHA256SUMS.txt`. CU134 is the CUDA 13.4 toolkit build with `L2::cache_hint`; this host runs driver 621.47 (CUDA UMD 13.5) with local nvcc 13.3.
- **Isolated executable check.** Extracted to an isolated directory with workspace-local `TEMP`/`TMP`/`TELA_CACHE` (production install untouched). `tela --version` reported `sfumato tela 0.5.23 (abi v5)`. `doctor --json` reported `ok:true`, RTX 5070 Ti, compute capability 120, `support:"supported"`, runtime 13050, `build.cuda_toolkit:"13.4"`, `l2_hints:true`, ffmpeg/ffprobe available, 4 checkpoints / 51 LoRAs / 15 text encoders / 17 VAEs, and `missing_components: []`.
- **Serve windows.** Four sequential single-process loopback serves (no concurrent Tela; each terminated after its checks): image (78.7 s to ready), hybrid FL2VA-LoRA video (78.7 s), hybrid REF2VA-LoRA reference video (71.1 s), and RelayVSR upscale (44.4 s). Each `/health` reported `version:"0.5.23"`, `status:"ok"`, `ready:true`, `preload_codecs:true`, with about 2.08 GB free of 16,275 MB VRAM after load; `/livez` and `/readyz` returned 200; `POST /free` returned `ok:true` with about 14.8–15.0 GB free VRAM. Existing workbench serve flags (`--preview off`, `--models`, `--checkpoint`, `--listen`, `--device 0`, `--vram-budget auto`, `--quant attn=fp4`, `--spark on`, VAE/text-encoder/LoRA options) were accepted unchanged.
- **Image API smoke.** `POST /v1/images/generations` (image INT8 checkpoint, image VAE, no LoRA), 512x512, 1 frame, `steps=4`, `sampler=lcm`, seed 20261211, `response_format=b64_json` returned 200 in 4.2 s and a valid 512x512 rgb24 PNG (441,208 bytes, SHA-256 `b9a9cf2e3516da3aefa08ec9f65ddd8e7dfc2d388476a1322c9e8b89aea2a326`). Response keys were `background`, `created`, `data`, `model`, `output_format`, `size`.
- **Video API smoke.** `POST /v1/videos` (hybrid INT8 checkpoint, NVFP4 text encoder, FL2VA LoRA, `quant attn=fp4`, video/audio VAEs), 320x320, 5 frames, `steps=4`, `sampler=lcm`, `spark=on`, audio generate returned 202 (`queued`), completed in ~6.1 s, content 200 `video/mp4` (23,836 bytes, SHA-256 `632a9e08b02dde63fc966cebe81f97bf4d29033c3a153ebbe3882945072cf8f3`), H.264 320x320 yuv420p 5 frames at 24 fps with AAC 32 kHz stereo audio, and DELETE 200 (`deleted:true`). The MP4 carries BT.709 colour tags (`color_space`/`color_transfer`/`color_primaries` `bt709`, `tv` range).
- **Reference video API smoke.** `POST /v1/videos` with `refs[0]` as a data URI (the 512x512 PNG above), REF2VA LoRA, 320x320, 5 frames returned 202, completed in ~6.1 s, content 200 (25,805 bytes, SHA-256 `6be10e28f535f897eece322cf43ffd29b14ca6ac92cb2788e6bdc4b18fe41364`), H.264 320x320 5 frames with audio, DELETE 200.
- **RelayVSR x2 upscale.** The workbench serve multipart path (`ref` upload of the 320x320 clip plus form `upscaler=relayvsr_x2_lightx2v_int8_convrot.safetensors`) returned 202, completed in ~14.1 s, content 200 (72,090 bytes, SHA-256 `27c9fe681d9271fbd0a0f62427f83c2d5dd1a10669beb24f60d776cd1a0fd56b`), H.264 640x640 5 frames with AAC audio, DELETE 200.
- **Release-note applicability.** #423/#411 reverts the Windows WDDM static VRAM floor added in 0.5.22 for >=15 GiB cards; this round records compatibility and VRAM readings only, not an A/B benchmark, so it makes no claim about the ~10% DiT improvement reported on a 24 GB card. #408 re-applies the default preset stack only when an explicit checkpoint matches the default preset's checkpoint (`Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors`); the workbench's configured checkpoints (`minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors`, `minimax_h3_image_pruned_int8_convrot.safetensors`) do not match it, so that fix does not trigger for the current workbench configuration. #413 adds BT.709 matrix/VUI colour tags to new MP4 outputs (observed above; no visual comparison was made). #419 (per-request LoRA switching), #289 (`--spectral`), #415 (AdaLN LoRA warning), #410 (installer detection) and #424 (internal C++ source renames) are not used by the current integration.
- **Not retested this round.** CLI one-shot paths and the `POST /v1/images/edits` local-path rejection were not re-run because the workbench routes local reference media to CLI and the 0.5.23 changes do not name those surfaces; the earlier 0.5.19–0.5.22 results remain the reference.
- **Production untouched.** Production Tela at `<TELA_INSTALL_DIR>` remained `sfumato tela 0.5.22 (abi v5)`; the verified candidate archive and extraction were kept in their staging directory for a later approved production switch. No `tela.exe` process was left running after the serve windows, and the workbench `/api/health` stayed ok. **Still unverified until production switch:** production binary replacement and a production workbench smoke run on 0.5.23.

## Assessment

Tela is a plausible local inference backend for a narrowly scoped H3 provider experiment, particularly where the deployment target is a supported NVIDIA GPU and the user explicitly accepts the model and software licenses. It should not yet be treated as a validated production provider on the strength of its README benchmark tables alone.

The main blockers to broad deployment are licensing and environment fit. Tela is source-available under a custom license, not a standard permissive open-source license. MiniMax H3's own community license imposes a geographic exclusion including the United States, EU, UK, and South Korea in the reviewed revision; an intended deployment in those territories needs separate written authorization. Tela also targets CUDA/NVIDIA; its release binaries advertise Linux/Windows x86-64 and CUDA-capable NVIDIA architectures, while the vendor's H3 deployment guide describes larger multi-GPU baselines and community ROCm routes separately.

## Tela software and license

- The reviewed Tela repository HEAD is commit [`8b16ecdc08013ab1792ce9fefaa8ae0cf8682935`](https://github.com/sfumato-ai/tela/tree/8b16ecdc08013ab1792ce9fefaa8ae0cf8682935), with the README at that revision: [`README.md`](https://github.com/sfumato-ai/tela/blob/8b16ecdc08013ab1792ce9fefaa8ae0cf8682935/README.md) and [`LICENSE`](https://github.com/sfumato-ai/tela/blob/8b16ecdc08013ab1792ce9fefaa8ae0cf8682935/LICENSE). The repository's top-level license text identifies itself as “Sfumato Source-Available Community License v1.0” (December 2026).
- The grant is no-charge for personal/non-commercial use, qualifying academic/nonprofit research, or legal entities whose annual gross revenue **and** cumulative external funding are each below USD 1M. A legal entity at or above USD 1M on either measure must obtain a paid commercial license before production or commercial use, integration, hosting, or distribution. This threshold aggregates parents, subsidiaries, and affiliates. The text calls the license revocable and requires redistribution to preserve the license and indicate modifications.
- Tela's license only covers Tela software; pretrained weights, including MiniMax H3 and Qwen3-VL, retain their own licenses. Therefore, satisfying Tela's threshold does not grant H3 rights, and H3 authorization does not grant Tela commercial rights.
- The README claims a single-binary C++20/CUDA engine, persistent HTTP server, and CLI for H3 Ref2VA, FL2VA, and H3-Image. A release page exists for [`v0.4.2`](https://github.com/sfumato-ai/tela/releases/tag/v0.4.2). Pin a specific release or commit for any later evaluation; do not use a floating `main` build as a reproducible integration target.

## MiniMax H3 availability and license

- MiniMax announced H3 as an open release on 2026-08-03. The official [announcement](https://www.minimaxi.com/news/minimax-h3-open-source) and [official GitHub repository](https://github.com/MiniMax-AI/MiniMax-H3/tree/42ed227ee7df40d41602854ae760620d6eb651fe) describe downloadable H3-Base FL2VA and Ref2VA checkpoints. The official Hugging Face repository is [`MiniMaxAI/MiniMax-H3`](https://huggingface.co/MiniMaxAI/MiniMax-H3/tree/42ed227ee7df40d41602854ae760620d6eb651fe).
- Availability is not equivalent to permissive licensing. The official H3 license, pinned to the Hugging Face revision observed in search, is [`LICENSE` at bfc8ed0353f5a9733be73e6b2c98ec0948195b86](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/bfc8ed0353f5a9733be73e6b2c98ec0948195b86/LICENSE). It defines the excluded territories as the EU, UK, Republic of Korea, and USA, and restricts use of H3 works and outputs outside the “Applicable Territory”; it also restricts using H3 works or outputs to improve other AI models and imposes acceptable-use conditions. The license text can change: resolve and review the current pinned license before deployment, especially for hosted services, distribution, or output use.
- MiniMax's [local deployment guide](https://platform.minimaxi.com/docs/guides/local-deploy-h3) says open weights include H3-Base, but not hosted H3-Context-IR or H3-Regenerate-2K. Accordingly, local Tela inference should not be represented as the full hosted H3 workflow or as guaranteed to reproduce MiniMax's complete 2K pipeline. The guide's tested ComfyUI, SGLang, and vLLM-Omni paths provide alternatives and useful baselines, but their outputs/configurations are not interchangeable with Tela's quantized checkpoints.
- The official guide states H3-Base outputs 768p video/audio, at 24 FPS with 32 kHz stereo audio, and references a 4–15 second range. The guide treats 2K regeneration as a separate hosted component. It also says exact minimum hardware is not published for ComfyUI; absence of a published floor is not evidence that a given desktop GPU will fit.

## Hardware and prerequisites

- Tela README release binaries are advertised for Linux and Windows x86-64, with CUDA fatbins for NVIDIA `sm_86`, `sm_89`, and `sm_120`. It states an NVIDIA driver supporting CUDA 12.8+ and `ffmpeg` on `PATH` are required. Building from source calls for CUDA Toolkit 12.8+, CMake 3.28+, Ninja, and either GCC 13/15 on Linux or MSVC 2022 on Windows. Check Tela's pinned release/install documentation before translating these into product prerequisites.
- README presents its pre-calibrated INT4/W4A8 checkpoint as compatible with `sm_86`/`sm_89`/`sm_120`/`sm_121`, with NVFP4 checkpoint targeting Blackwell `sm_120`/`sm_121`. The README also claims 6 GB streaming, but that is a workload-specific claim, not a general minimum VRAM guarantee. Its sample configurations list larger resident VRAM for common video workloads (roughly 16–26 GiB depending on task, precision, and GPU), with 6 GB requiring streaming and compromises.
- The vendor's official [H3 local deployment guide](https://platform.minimaxi.com/docs/guides/local-deploy-h3) uses 8× B200 for its pinned SGLang quickstart (explicitly a reference topology, not a minimum). It reports a community vLLM-Omni route with 2× RTX 5090/4090 requiring at least 200 GiB available host RAM for the described offload setup. The guide further lists 4× MI300X ROCm results for vLLM-Omni, which does not establish Tela/ROCm compatibility. There is no evidence here that Tela runs on AMD, Apple silicon, CPU-only systems, or NVIDIA GPUs below its stated architectures.
- H3's stack is large: the official guide reports about 108 GB weights in the upstream SGLang cookbook and about 135 GiB per checkpoint partition in its vLLM-Omni section. Tela's README offers quantized DiT weights around 11.8 GB (INT4) or 12.8 GB (NVFP4), but also requires text encoder, VAE, and potentially LoRA assets. Disk capacity, host RAM, GPU VRAM, model placement, and supported CUDA architecture all need verification for the exact chosen mode.

## Performance evidence and reproducibility

- Tela README reports RTX 4090 comparisons against ComfyUI 0.45 and rented RTX PRO 6000 Blackwell (`sm_120`) measurements. Examples include 3-second Ref2VA workloads in roughly 17–20 seconds of DiT time on the PRO 6000 with NVFP4 and 27–28 seconds on the 4090 for Tela INT8 plus Spark, versus a cited ComfyUI 0.45 INT8 dense 34.6-second result. The README also gives quantized-vs-INT8 PSNR/SSIM comparisons and duration-scaling measurements. These are vendor-authored results and are not an independent benchmark.
- Some underlying evidence is linked publicly: raw [`metrics_r18_nvfp4_v2.json`](https://huggingface.co/datasets/sfumato-ai/tela-showcase/blob/main/metrics/metrics_r18_nvfp4_v2.json), [`metrics_rtx_pro_6000.json`](https://huggingface.co/datasets/sfumato-ai/tela-showcase/blob/main/metrics/metrics_rtx_pro_6000.json), and [`quant_eval_summary.json`](https://huggingface.co/datasets/sfumato-ai/tela-showcase/blob/main/metrics/quant_eval_summary.json), plus the [showcase dataset](https://huggingface.co/datasets/sfumato-ai/tela-showcase). These URLs use a mutable dataset `main` branch; preserve exact dataset revisions and file hashes before relying on results. README identifies matching prompts/seeds/inputs for some rows, but a reviewer still needs to inspect the raw files and scripts to establish complete end-to-end reproducibility, including exact software/build commits, GPU clocks/power state, warm/cold definition, repetitions, latency boundaries, and failure cases.
- The strongest source-reviewed external reference is MiniMax's [local deployment guide](https://platform.minimaxi.com/docs/guides/local-deploy-h3), which pins model and SGLang revisions and gives workload shapes. It reports e.g. 4× H200, 1344×768, 124 frames, 50 steps: 75.10 s mean over three prompts/seeds for a stated topology; a separate vLLM-Omni recipe reports 2× RTX 5090 with CPU offload at 8m38s end-to-end for one validation run and ~22.6 GiB sampling peak per card. These figures are not directly comparable with Tela's DiT-only timings or workloads; they do establish that full local H3 deployment has substantial hardware and latency costs.
- Official MiniMax announcement material describes capabilities, not a numerical comparative quality benchmark. Neither vendor benchmark should substitute for a local, task-matched acceptance test using fixed prompts, references, seeds, output settings, and a declared timing boundary. The present assessment did not inspect or execute benchmark artifacts, so claims such as “faster than ComfyUI across every modality” remain unverified here.

## Integration implications

On this Windows host, the SHA-256-verified v0.4.2 CLI is installed in
`D:\soft\tela`. The command below tested the real CLI without starting a render.

```powershell
& 'D:\soft\tela\tela.exe' doctor --json --models 'D:\project\comfyui\models' --device 0
```

The initial doctor check reported a supported RTX 5070 Ti, FFmpeg and FFprobe,
the release's default preset and calibration assets, video and audio VAEs, and
one discovered hybrid INT8 checkpoint, but exited with code 1 while the
recognized text encoder was absent. The documented
[`qwen3vl_32b_minimax_h3_int8_convrot.safetensors`](https://huggingface.co/Comfy-Org/MiniMax-H3/blob/main/text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors)
was installed in `text_encoders`. Its observed size was 27,141,342,152 bytes
and SHA-256 was
`bc2ced0fbea64757fa9acddccfc0b3f4819d1dcf1da6c124d690d368be283923`, matching
the Hugging Face LFS metadata. `tela doctor --json` then exited 0 with
`ok=true`, recognizing the text encoder, hybrid INT8 checkpoint, video/audio
VAEs, RTX 5070 Ti (`sm_120`), FFmpeg, and FFprobe.

For a provider assessment, the next useful gate is a source-only contract review followed by a user-authorized isolated technical evaluation on eligible hardware and within the applicable license territories. Pin Tela commit/release and all weight revisions; document model assets and checksums; validate HTTP API behavior, cancellation/error reporting, output media shape, and resource cleanup; then measure cold load and steady-state end-to-end time on representative inputs. Do not infer that Tela's custom HTTP API is compatible with existing providers solely because both expose HTTP.

This note is evidence for the main integration owner, not an implementation recommendation or legal opinion. Confirm current licenses with the rights holders before deployment.

## First local CLI acceptance run

The existing ComfyUI model root has the FP16 Video VAE, INT8 Video VAE decoder,
FP32 Audio VAE, and the community `minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors`
checkpoint. The hybrid checkpoint is a candidate for the first load test. Its
presence in `doctor` confirms discovery only. Tela v0.4.2 requires the INT8
ConvRot encoder on disk for both `text=int8` and `text=int4`. The latter packs
INT8 weights into W4A16 at load time. The existing ComfyUI NVFP4 AWQ encoder
has a different tensor layout. [Tela v0.4.2 encoder loader](https://github.com/sfumato-ai/tela/blob/v0.4.2/native/src/models/qwen3vl/qwen3vl_weights.cpp)

The expected byte count and SHA-256 below are the Hugging Face LFS object
metadata. The hash verifies the contents of the download, and `doctor` checks
for the default encoder filename. [Encoder file metadata](https://huggingface.co/api/models/Comfy-Org/MiniMax-H3/tree/main/text_encoders)

```powershell
$telaCli = 'D:\soft\tela\tela.exe'
$modelsRoot = 'D:\project\comfyui\models'
$encoderName = 'qwen3vl_32b_minimax_h3_int8_convrot.safetensors'
$encoder = Get-Item -LiteralPath (Join-Path $modelsRoot "text_encoders\$encoderName") -ErrorAction Stop
if ($encoder.Length -ne 27141342152) { throw 'Unexpected encoder file size' }
if ((Get-FileHash -LiteralPath $encoder.FullName -Algorithm SHA256).Hash -ne 'bc2ced0fbea64757fa9acddccfc0b3f4819d1dcf1da6c124d690d368be283923') {
    throw 'Encoder SHA-256 mismatch'
}
& $telaCli doctor --json --models $modelsRoot --device 0
if ($LASTEXITCODE -ne 0) { throw 'Tela doctor reported a readiness failure' }
```

The first authorized local generation test used five 320 × 320 frames, two
Euler steps, a fixed seed, and no LoRA or audio to exercise text encoding,
sampling, Video VAE decode, and MP4 muxing. At launch, ComfyUI was already
using about 9 GiB of the 16 GiB GPU, so Tela used its 6 GB streaming budget.
The direct CLI run was outside the workbench GPU queue. Tela loaded the hybrid
checkpoint with 39/50 blocks streamed, mmap-loaded the 25.59 GB encoder, and
completed without OOM. CLI wall time was 140.42 s, including 90.2 s cold
startup; Tela reported 24.57 s prompt encoding, 10.54 s sample stage, 5.06 s
decode, and 47.87 s total render time. FFprobe decoded a 320 × 320 MP4 with
five frames. This verifies end-to-end compatibility for this small streaming
workload. The timing is not a production benchmark: the workload is tiny and
uses low-VRAM streaming while ComfyUI is resident.

The test used five 320 × 320 frames, two Euler steps (`--knots 1,0.5,0`), seed
42, no LoRA, and no audio. It wrote to a unique temporary MP4 and verified
dimensions and frame count with FFprobe.
[Tela CLI flag reference](https://github.com/sfumato-ai/tela/blob/v0.4.2/docs/cli.md#core-flags)

```powershell
$smokeOutput = Join-Path ([System.IO.Path]::GetTempPath()) "tela-smoke-$([guid]::NewGuid()).mp4"
$renderArgs = @(
    'render', '--models', $modelsRoot, '--device', '0', '--vram-budget', '6gb',
    '--checkpoint', 'minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors',
    '--text-encoder', $encoderName,
    '--video-vae', 'minimax_h3_video_vae_fp16.safetensors',
    '--video-vae-decode', 'minimax_h3_video_vae_int8_convrot.safetensors',
    '--audio-vae', 'minimax_h3_audio_vae_fp32.safetensors',
    '--quant', 'dit=int8', '--quant', 'text=int8', '--lora', 'none',
    '--preview', 'off', '--sampler', 'euler', '--knots', '1,0.5,0',
    '--size', '320x320', '--frames', '5', '--seed', '42', '--audio', 'none',
    '--prompt', 'A yellow mug on a wooden table, fixed camera, soft daylight.',
    '-o', $smokeOutput
)
$elapsed = Measure-Command {
    & $telaCli @renderArgs | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "Tela render failed with exit code $LASTEXITCODE" }
}
$elapsed.TotalSeconds
ffprobe -v error -select_streams v:0 -count_frames `
    -show_entries stream=width,height,nb_read_frames -of json $smokeOutput
if ($LASTEXITCODE -ne 0) { throw 'FFprobe could not read the smoke output' }
```

Record Tela's encode, sample, and decode timings alongside the CLI wall time.
Verify that FFprobe reads five 320 × 320 frames. The completed run makes the
existing hybrid checkpoint a usable starting point for the tested mode.

A second acceptance run exercised a representative ten-second text-to-video
shape: 1280 × 768 (0.94 MP), 243 frames, eight Euler steps, seed 42, generated
audio, and a 12 GB budget. Tela split the clip into three 124-frame windows
with 33-frame overlap and `pin` blending. The GPU was otherwise idle. The run
produced an H.264 1280 × 768 video with 243 frames plus AAC audio, duration
10.125 s, and no OOM. Tela reported 44.91 s encoding, 305.46 s DiT, 11.28 s
decode, and 370.18 s total render time; CLI wall time was 420.86 s. The
average sample step was about 12.4 s across all three windows. A nine-frame
contact sheet showed a continuous forward camera move and a drifting red paper
boat without visible window seams. The generated file is 15,464,218 bytes
with SHA-256
`4df08d32e65f1c3e8ef3a6a16350639c6df04746b94d735e481e8da596b9a9a6`.

## Pika FL2VA LoRA speed check

A later check loaded the Pika FL2VA LoRA on the existing hybrid checkpoint to
see whether the posted short-clip settings reduce generation time. The CLI was
upgraded from v0.4.2 to v0.4.4 after an v0.4.2 `--vram-budget auto` run stalled
during host-memory staging and had to be stopped. [v0.4.3 fixed Windows host
memory quarantine, lazy commit, and stage-scoped pin lifetimes](https://github.com/sfumato-ai/tela/pull/39),
which matched the observed symptom. The successful run used:

```powershell
& 'D:\soft\tela-0.4.4\bin\tela.exe' render `
  --models 'D:\project\comfyui\models' `
  --checkpoint 'minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors' `
  --quant dit=int8 --quant vae-video-dec=int8 --vram-budget 15gb --spark on `
  --lora none --lora 'h3\pika_h3_flex_fl2va_v1_bf16.safetensors:1.0' `
  --knots '1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0' --steps 6 `
  --size 1280x704 --frames 121 --audio none --seed 1489 --preview off `
  --prompt 'A red paper boat drifts forward along a narrow stream in a quiet autumn forest, gentle camera push-in, dappled afternoon sunlight, falling leaves, calm water reflections.' `
  -o 'D:\project\comfyui\output\tela-pika-044-15gb-1280x704-121f.mp4'
```

Tela reported `LoRAs pika_h3_flex_fl2va_v1_bf16 1.0 fold`, so the LoRA was
folded into the INT8 DiT at load time. Model readiness took 94.6 s. Render
stages were prompt 10.14 s, DiT 52.00 s, decode 4.24 s, and total 74.67 s;
the CLI printed 73.9 s excluding process startup and shutdown. The output was
H.264 1280 × 704 at 24 fps with 124 frames and a duration of 5.166667 s.
The file is 11,028,345 bytes with SHA-256
`cfc5faeef9af4825c56f5cc0b6b41c7d526008f5676089ca2e65364dcbad7904`.

This is not an apples-to-apples speed comparison with the prior ten-second
run: this check used a shorter 121-frame clip, six sigma knots, folded LoRA,
v0.4.4, and a 15 GB budget. Its useful finding is that the LoRA path works on
the hybrid checkpoint under v0.4.4 and produces a valid MP4. Final wall time
still included a large one-time model load, so a persistent `tela serve`
process is the next step if repeated short renders need a fair steady-state
measurement.

### Ten-second automatic-budget run

After installing Tela v0.4.4 alongside the original v0.4.2 binary, the same
Pika LoRA and hybrid checkpoint were tested with `--vram-budget auto` at
1280 × 704 for 243 frames, no audio, and seed 1489. Tela selected
`budget_mib=14269`, streamed 23 of 50 DiT blocks, and loaded the model in
109.2 s. This run completed without the v0.4.2 stall. The Pika LoRA again
loaded at strength 1.0 with `fold` mode.

Tela reported prompt encoding 9.65 s, DiT sampling 126.65 s, decode 8.72 s,
and render total 148.41 s; the final per-clip event reported 149.57 s. The
result is H.264 at 1280 × 704 and 24 fps, 243 frames, 10.125 s, with no audio.
The MP4 is 10,513,674 bytes with SHA-256
`acb1ec06dcac254b795328d85844cfee07aae0abaa5f29dec2f8a691d0057858`.

The v0.4.4 ten-second run took about 2.0× the sampling time and 2.0× the
render time of the earlier v0.4.4 5.17-second run, consistent with the doubled
frame count. It does not establish a regression or speedup versus the original
ten-second v0.4.2 run, because resolution, audio, sampler schedule, LoRA, and
Tela version differ. The v0.4.4 run also began with about 15.7 GB free VRAM,
whereas the earlier stalled v0.4.2 attempt began with ComfyUI occupying about
4.4 GB.

## Workbench video rollout

The workbench originally published two video scenes: `AI视频生成` (`abca9735`) with Tela FL2VA and
`AI参考生视频` (`b4640e28`) with Tela Ref2VA for requests containing reference
images. The two scenes are merged into one `AI视频生成` scene contract that routes text/first/last frames to FL2VA and ordered reference media
to Ref2VA through `core.code` start conditions; historical version IDs and run
IDs remain unchanged. When users provide voice references, the existing ComfyUI branch
handles `<Audio N>` conditioning. Both Tela roles use the shared hybrid INT8
checkpoint, their corresponding Pika H3 Flex LoRA at strength 1, the tested
six-step sigma schedule, and the automatic VRAM budget. The scenes request
generated audio and keep the existing form fields. Tela and ComfyUI share
the workbench GPU pool, currently limited to one active run.

The isolated run test used simulated providers to verify draft publication,
text-to-video, first and last frames, ordered reference images, voice-reference
routing, and MP4 archiving. The deployed settings passed `check_tela` against
the installed v0.4.4 CLI. The deployed stdio MCP exposed both published
versions and accepted the text-to-video preflight. No production model run was
submitted during rollout. The workbench's two image scenes still use their
existing published providers. Native Tela image evaluation requires the H3
image checkpoint and a compatible image VAE.

## Primary source index

- Tela source, pinned README and license: [`sfumato-ai/tela` at `8b16ecdc08013ab1792ce9fefaa8ae0cf8682935`](https://github.com/sfumato-ai/tela/tree/8b16ecdc08013ab1792ce9fefaa8ae0cf8682935)
- Tela release: [`v0.4.2`](https://github.com/sfumato-ai/tela/releases/tag/v0.4.2)
- Official H3 source: [`MiniMax-AI/MiniMax-H3` pinned revision](https://github.com/MiniMax-AI/MiniMax-H3/tree/42ed227ee7df40d41602854ae760620d6eb651fe)
- Official H3 license: [`LICENSE` pinned revision](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/bfc8ed0353f5a9733be73e6b2c98ec0948195b86/LICENSE)
- Official H3 local deployment and benchmark guide: [MiniMax Platform](https://platform.minimaxi.com/docs/guides/local-deploy-h3)
- Official H3 announcement: [MiniMax News](https://www.minimaxi.com/news/minimax-h3-open-source)
- Tela benchmark raw files: [`metrics_r18_nvfp4_v2.json`](https://huggingface.co/datasets/sfumato-ai/tela-showcase/blob/main/metrics/metrics_r18_nvfp4_v2.json), [`metrics_rtx_pro_6000.json`](https://huggingface.co/datasets/sfumato-ai/tela-showcase/blob/main/metrics/metrics_rtx_pro_6000.json), [`quant_eval_summary.json`](https://huggingface.co/datasets/sfumato-ai/tela-showcase/blob/main/metrics/quant_eval_summary.json)
