# Tela v0.4.4 image generation research

**Research date:** 2026-12-05  
**Question:** What does current official Tela v0.4.4 actually support for native MiniMax H3 Image, zero-shot reference-to-image with the existing hybrid Ref2VA checkpoint, quantization, VAEs, reference semantics, and editing versus Qwen Image Edit?

This is a primary-source desk review only. No weights were downloaded, no model was executed, no production API was written, and no local model/settings inventory is repeated here. Vendor performance numbers below are vendor-authored and are not an acceptance test.

## Bottom line

1. **Native H3 Image is supported in Tela v0.4.4.** Use `minimax-h3-image-int4.safetensors` with `--quant dit=w4a8` on `sm_86`/`sm_89`/`sm_120`/`sm_121`, or `minimax-h3-image-nvfp4.safetensors` with `--quant dit=nvfp4` (or higher-fidelity `dit=nvfp4a8`) only on `sm_120`/`sm_121`. These are separate DiT checkpoints, not the existing hybrid Ref2VA video checkpoint.
2. **Ref2VA has a documented zero-shot reference-to-image path; compatibility of the exact local hybrid checkpoint remains unvalidated.** Tela documents `--frames 1`, an image output extension, `--image-vae auto`, and a 25-step Euler schedule with `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors`, not the local hybrid filename. The zero-shot examples use a 4.09 MP or 8.09 MP still and a face/character reference rendered via `<Picture 1>`.
3. **Tela's `--ref` is visual conditioning through Qwen3-VL, not an edit source latent.** It is repeatable and images become ordered `<Picture 1..N>` tokens. Tela v0.4.4 has no documented target-image VAE encoder path, source-image latent, inpainting mask, or region-edit contract. `--ref-mask` is documented for reference-token pruning, not edit masking.
4. **LoRA support is broader than earlier v0.4.2 notes suggested.** v0.4.4 supports Diffusers and Civitai/Kohya `lora_unet_*` DiT LoRAs, with `:fold` for INT8/BF16 bases and `:branch` required for pre-quantized INT4/NVFP4 bases. This does not turn `--ref` into Qwen Image Edit's editing pipeline.
5. **Keep the current Qwen Image Edit branch for true edits.** Qwen Image Edit feeds the input image through both Qwen2.5-VL and a VAE encoder for semantic and appearance editing, including precise text editing and region/box workflows. Tela should be evaluated for generation/reference conditioning and high-resolution stills, not presented as a drop-in replacement for localized edits.

## Pinned sources

| Source | Pin |
| --- | --- |
| Tela release/tag | [`v0.4.4`](https://github.com/sfumato-ai/tela/releases/tag/v0.4.4), annotated tag resolves to [`2692f88a815a436cb1c4069384c9eba5ac1cccbd`](https://github.com/sfumato-ai/tela/tree/2692f88a815a436cb1c4069384c9eba5ac1cccbd); the commit at that tag is `439b7c0c303338112151887e67bbd440133438c6` |
| Pinned README | [`README.md`](https://github.com/sfumato-ai/tela/blob/2692f88a815a436cb1c4069384c9eba5ac1cccbd/README.md) |
| Pinned CLI contract | [`docs/cli.md`](https://github.com/sfumato-ai/tela/blob/2692f88a815a436cb1c4069384c9eba5ac1cccbd/docs/cli.md) |
| Pinned agent skill | [`skills/tela/SKILL.md`](https://github.com/sfumato-ai/tela/blob/2692f88a815a436cb1c4069384c9eba5ac1cccbd/skills/tela/SKILL.md) |
| Pinned LoRA loader | [`native/src/lora/stack.cpp`](https://github.com/sfumato-ai/tela/blob/2692f88a815a436cb1c4069384c9eba5ac1cccbd/native/src/lora/stack.cpp), [`native/tests/cpu/lora_kohya.cpp`](https://github.com/sfumato-ai/tela/blob/2692f88a815a436cb1c4069384c9eba5ac1cccbd/native/tests/cpu/lora_kohya.cpp) |
| Pinned reference tokenization | [`native/src/models/qwen3vl/qwen3vl_tokens.cpp`](https://github.com/sfumato-ai/tela/blob/2692f88a815a436cb1c4069384c9eba5ac1cccbd/native/src/models/qwen3vl/qwen3vl_tokens.cpp) |
| INT4 weight repo | [`sfumato-ai/MiniMax-H3-INT4`](https://huggingface.co/sfumato-ai/MiniMax-H3-INT4), repo commit [`afafd7d89fa349fd1cd18e4ef9b3745b08522776`](https://huggingface.co/sfumato-ai/MiniMax-H3-INT4/tree/afafd7d89fa349fd1cd18e4ef9b3745b08522776), [pinned README](https://huggingface.co/sfumato-ai/MiniMax-H3-INT4/raw/afafd7d89fa349fd1cd18e4ef9b3745b08522776/README.md), [pinned tree API](https://huggingface.co/api/models/sfumato-ai/MiniMax-H3-INT4/tree/afafd7d89fa349fd1cd18e4ef9b3745b08522776?recursive=true&expand=true) |
| NVFP4 weight repo | [`sfumato-ai/MiniMax-H3-NVFP4`](https://huggingface.co/sfumato-ai/MiniMax-H3-NVFP4), repo commit [`10a77d08dde3111d99c5f5cb20206183dd826333`](https://huggingface.co/sfumato-ai/MiniMax-H3-NVFP4/tree/10a77d08dde3111d99c5f5cb20206183dd826333), [pinned README](https://huggingface.co/sfumato-ai/MiniMax-H3-NVFP4/raw/10a77d08dde3111d99c5f5cb20206183dd826333/README.md), [pinned tree API](https://huggingface.co/api/models/sfumato-ai/MiniMax-H3-NVFP4/tree/10a77d08dde3111d99c5f5cb20206183dd826333?recursive=true&expand=true) |
| Official H3 Image model | [`MiniMaxAI/MiniMax-H3-Image`](https://huggingface.co/MiniMaxAI/MiniMax-H3-Image), repo commit [`8ced60068623def5b74b4d10558117cb61d6482d`](https://huggingface.co/MiniMaxAI/MiniMax-H3-Image/tree/8ced60068623def5b74b4d10558117cb61d6482d) |
| ComfyUI H3 / H3 Image pack | [`Comfy-Org/MiniMax-H3`](https://huggingface.co/Comfy-Org/MiniMax-H3), repo commit [`4b53a35191437de05370da548e59aeabe2a5a09a`](https://huggingface.co/Comfy-Org/MiniMax-H3/tree/4b53a35191437de05370da548e59aeabe2a5a09a); [`Comfy-Org/MiniMax-H3-Image`](https://huggingface.co/Comfy-Org/MiniMax-H3-Image), repo commit [`a70325ac34ca5c0c83df578bb5e02237460c1d8d`](https://huggingface.co/Comfy-Org/MiniMax-H3-Image/tree/a70325ac34ca5c0c83df578bb5e02237460c1d8d) |
| Ostris 2D image VAE | [`ostris/ostris_h3_image_vae`](https://huggingface.co/ostris/ostris_h3_image_vae), repo commit [`98d01c458011fb20f48c27a81ec260729daf4a3f`](https://huggingface.co/ostris/ostris_h3_image_vae/tree/98d01c458011fb20f48c27a81ec260729daf4a3f), [pinned tree API](https://huggingface.co/api/models/ostris/ostris_h3_image_vae/tree/98d01c458011fb20f48c27a81ec260729daf4a3f?recursive=true&expand=true) |
| Qwen Image Edit comparison | [`Qwen/Qwen-Image-Edit`](https://huggingface.co/Qwen/Qwen-Image-Edit), [model card](https://huggingface.co/Qwen/Qwen-Image-Edit/raw/main/README.md) |

HF "SHA-256" values below are the LFS object hashes exposed by Hugging Face's first-party tree API, not locally computed hashes. No files were fetched to verify them.

## Native MiniMax H3 Image in v0.4.4

Tela explicitly includes MiniMax-H3-Image alongside Ref2VA and FL2VA. Its pinned README describes native `3552×4736` (16.82 MP) stills, six-step PDD auto defaults for the image checkpoint, and an Ostris 2D image VAE default. The CLI documentation records `--size` default `16mp` for `MiniMax-H3-Image`, automatic `--frames 1` for image extensions, and `--image-vae auto` for stills.

Documented native-image command shape:

```bash
tela render \
  --checkpoint minimax-h3-image-int4.safetensors --quant dit=w4a8 \
  --lora none --image-vae auto \
  --ref face.png:640x768 --size 3552x4736 --seed -1 \
  --prompt "Candid 35mm portrait of the woman from <Picture 1> in Milan." \
  -o portrait_16mp.png
```

Blackwell uses the analogous `minimax-h3-image-nvfp4.safetensors`; the auto-selected precision is `dit=nvfp4`, with `--quant dit=nvfp4a8` available on the same file for 8-bit MXFP8 activations and higher reported fidelity.

### Compatible checkpoints and quantization

| Role | File | Runtime quantization | Hardware from first-party docs | Notes |
| --- | --- | --- | --- | --- |
| Native image, universal | `dit/minimax-h3-image-int4.safetensors` | auto `dit=w4a8` | `sm_86`, `sm_89`, `sm_120`, `sm_121` | Full-Hessian HSVDQuant + Hadamard-GPTQ; 8–16 MP T2I and `--ref`; model card reports 13.3 GiB peak at 16.82 MP on RTX 4090 |
| Native image, Blackwell | `dit/minimax-h3-image-nvfp4.safetensors` | auto `dit=nvfp4`; optional `dit=nvfp4a8` | `sm_120`, `sm_121` only | SmoothQuant + AWQ + rank-32 SVDQuant + Four-Over-Six / Schur-Replay GPTQ; model card reports 14.1–14.3 GiB at 16.82 MP on RTX PRO 6000 |
| Native image oracle, ComfyUI pack | `diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors` | `dit=int8` | Tela lists INT8 base support | Used by the pinned README as the 16.82 MP INT8 comparison oracle; not the same as the Sfumato INT4/NVFP4 artifacts |
| Native image W4A8, ComfyUI pack | `diffusion_models/minimax_h3_image_pruned_w4a8.safetensors` | documented ComfyUI W4A8 artifact | Not established as a Tela v0.4.4 recommended path | Included for provenance/size metadata; do not assume interchangeability with Sfumato `*-int4.safetensors` |
| Existing hybrid video checkpoint | `minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors` | `dit=int8` | Tela v0.4.4 supports INT8 video checkpoints | Video DiT; not a native H3 Image checkpoint and not a source latent for editing |

Quantization is checkpoint-format specific:

- `--quant dit=w4a8` is the intended runtime for Sfumato INT4 files.
- `--quant dit=nvfp4` / `dit=nvfp4a8` require `sm_120`/`sm_121`; Tela states NVFP4 checkpoint loading fails fast elsewhere.
- `:fold` LoRAs apply to INT8/BF16 bases; pre-quantized INT4/NVFP4 bases require `:branch`.
- `tela quantize --format int4|nvfp4` can bake LoRAs and optional empirical Hessians into a self-contained checkpoint; this is a separate workflow from choosing a pre-calibrated download.
- For video checkpoints, Tela's documented default includes `vae-video-dec=int8`; for stills with `--image-vae auto`, the 2D image VAE is selected independently of the video VAE.

## Zero-shot reference-to-image from the hybrid Ref2VA checkpoint

The pinned skill has a dedicated "4–8 MP Zero-Shot Ref-to-Image" recipe using `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors`:

```bash
tela render \
  --checkpoint Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors \
  --quant dit=int8 --spark on --frames 1 --audio none --image-vae auto \
  --lora none --sampler euler --cfg 1.0 \
  --knots 1.0,0.986,0.972,0.957,0.940,0.923,0.905,0.885,0.864,0.842,0.818,0.792,0.765,0.735,0.702,0.667,0.628,0.585,0.538,0.486,0.429,0.364,0.290,0.207,0.111,0.0 \
  --ref face.png:640x768 --size 2432x3328 --seed -1 \
  --prompt "Candid 35mm portrait of the woman from <Picture 1> at a Milanese sidewalk cafe." \
  -o portrait_8mp.png
```

Important boundaries:

- Tela's documented oracle is the **Singularity Ref2VA INT8** checkpoint, not the local hybrid filename. A hybrid FL2VA+Ref2VA checkpoint may load as an INT8 DiT, but no first-party Tela source examined here certifies hybrid-specific one-frame still quality or semantics. Treat reuse as an unvalidated compatibility hypothesis requiring an isolated test, not a documented feature guarantee.
- This path generates a new still conditioned on the reference; it is **zero-shot reference-to-image**, not image-to-image translation and not editing the supplied image.
- The documented scale is 4.09 MP (`1216×1664` / `1728×2368` examples) or 8.09 MP (`2432×3328`). Native H3 Image is the documented path for 16.82 MP stills.
- Without a distilled LoRA, use 25-step Euler and the published knot schedule. The six-step `lcm` defaults require a distilled LoRA; the pinned skill says not to use six-step `lcm` with `--lora none`.
- Image output extensions auto-set `--frames 1 --audio none --image-vae auto`; `--size` must still be given for the intended still dimensions.

## Reference semantics

The pinned CLI contract says `--ref <path[:size]>` is repeatable; image references become `<Picture 1..N>`, guide videos become `<Video 1>`, and audio references become `<Audio 1>`. Prompt text must name the corresponding tag to use the reference. The pinned tokenizer source prepends a `<Picture N>` label and image tokens before the prompt tokens, and smart-resizes images to an allowed vision-token grid.

Consequences:

- **One-shot identity/composition:** A face sheet or object image can condition a new image; the prompt should explicitly say "the woman from `<Picture 1>`" or equivalent.
- **Multi-reference:** Repeat `--ref`; tags are assigned in argument order. The CLI documents multi-image composition for video and uses the same `<Picture N>` mechanism for stills.
- **No source-target pair:** There is no documented argument that means "this is the image to edit." `--first-frame` / `--last-frame` are FL2VA video keyframes, require `--frames >= 5`, and are mutually exclusive with `--ref` images/video; they are not still-editing inputs.
- **No edit mask:** `--ref-mask` is documented as an optional foreground keep-mask for CodecOPSD/PCRG reference-token pruning. It does not define unchanged/edited regions in the output latent.
- **No automatic reference fidelity guarantee:** The image examples intentionally show reference-conditioned generation; the source does not promise pixel preservation outside a region.

## VAE alternatives and still decode path

`--image-vae <mode|path>` applies to `--frames 1` stills only. `--image-vae auto` resolves in this order:

1. `ostris_h3_image_vae_fp16.safetensors` (recommended default; first-party docs say it reduces 16 px ViT patch seams by 85–100% at no added decode cost);
2. `minimax_h3_image_vae_fp16.safetensors` (official 2D image VAE fallback);
3. the 3D Video VAE.

`--image-vae off` forces the 3D Video VAE. An explicit filename can override the auto choice. Video always uses the 3D Video VAE. These are decoder/format alternatives, not different diffusion backbones; swapping them does not make the Ref2VA checkpoint equivalent to native H3 Image.

## Image editing limitations versus Qwen Image Edit

| Capability | Tela v0.4.4 | Qwen Image Edit (first-party model card) |
| --- | --- | --- |
| Source image as edit latent | Not documented; `--ref` is Qwen3-VL visual conditioning | Input image is fed to Qwen2.5-VL **and** a VAE encoder |
| Localized edit / preserve unchanged regions | No documented mask or region contract; `--ref-mask` is reference-token pruning | Explicit semantic and appearance editing; card shows local additions/removals and region-box prompt workflows |
| Precise text-in-image editing | No documented text-edit capability | Advertised precise Chinese/English text editing preserving font, size, and style |
| Multi-image editing | Repeatable references are supported as conditioning; no source-target edit contract | Qwen Image Edit model card documents multi-image/edit workflows; Qwen Image 2.1 card advertises up to 10 references plus circles/annotations/masks |
| Native 16 MP still generation | Yes, via dedicated H3 Image checkpoints and 2D image VAE | Not the comparison axis; this is a different model family |
| Kohya/Diffusers DiT LoRA | Yes, with fold/branch/ref modes tied to base quantization | Separate Diffusers ecosystem; not interchangeable simply because both read safetensors |

Therefore, Tela can replace the current image generation branch only for generation/reference-conditioning use cases after task-matched validation. It cannot be represented as an equivalent or drop-in replacement for the existing Qwen Image Edit path when the user supplies a target image and expects local changes while preserving the rest.

## First-party file metadata (exact sizes and LFS SHA-256)

No file was downloaded. Values are from pinned HF tree APIs identified above.

### Tela-quantized image DiTs

| Repository / pinned commit | File | Bytes | LFS SHA-256 |
| --- | --- | ---: | --- |
| `sfumato-ai/MiniMax-H3-INT4` @ `afafd7d8…` | `dit/minimax-h3-image-int4.safetensors` | 11,785,306,586 | `4dadf4aaef6200671e774066249eaa2faf06aa3184bef11f913f4230930ffa05` |
| `sfumato-ai/MiniMax-H3-INT4` @ `afafd7d8…` | `dit/minimax-h3-ref2va-int4.safetensors` | 11,773,628,456 | `158ea7d687b3d91a71a99eb6ebbac342b11a651d8c34481331be88ecac69d7ea` |
| `sfumato-ai/MiniMax-H3-NVFP4` @ `10a77d08…` | `dit/minimax-h3-image-nvfp4.safetensors` | 12,839,052,920 | `30a4154ec5f1ccf6ddff5f03f1e0d08b27c82425a2e05a08d090d544ffb615b8` |
| `sfumato-ai/MiniMax-H3-NVFP4` @ `10a77d08…` | `dit/minimax-h3-ref2va-nvfp4.safetensors` | 12,827,374,648 | `060c38e988c9796789fe6c1934bad439912112d2f3a33f520af7edc4bbda82ac` |

### Required / optional support assets

| Repository / pinned commit | File | Bytes | LFS SHA-256 |
| --- | --- | ---: | --- |
| `Comfy-Org/MiniMax-H3` @ `4b53a351…` | `text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors` | 27,141,342,152 | `bc2ced0fbea64757fa9acddccfc0b3f4819d1dcf1da6c124d690d368be283923` |
| `Comfy-Org/MiniMax-H3` @ `4b53a351…` | `diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors` | 20,970,379,616 | `9255f52b6677845ad238f20dfaafa94727053694127ab7f255c048f0f9365779` |
| `Comfy-Org/MiniMax-H3-Image` @ `a70325ac…` | `diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors` | 20,979,314,802 | `83eb140f1ff95c068f8a6886e6d3f3d0d4ab2e07bb2fe6d2ef992a51146ee622` |
| `Comfy-Org/MiniMax-H3-Image` @ `a70325ac…` | `diffusion_models/minimax_h3_image_pruned_w4a8.safetensors` | 12,549,794,530 | `517cc19b85348386f4df7c806dce80d839d0899e7cdaa3e1dbb09de964381dbb` |
| `ostris/ostris_h3_image_vae` @ `98d01c45…` | `ostris_h3_image_vae_fp16.safetensors` | 1,168,505,512 | `4df6e2d4f36682c1c3c61bb11fcf862467a1ac261033cd520ec9a873d73a029c` |
| `Comfy-Org/MiniMax-H3-Image` @ `a70325ac…` | `vae/minimax_h3_image_vae_fp16.safetensors` | 1,168,505,312 | `d80e9c2e5cfc9844869961ff5a58c9a9e52182df6bfb30b26018dd7f348721af` |

### Exact hybrid checkpoint filename

The exact local-style filename `minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors` was not found in `Comfy-Org/MiniMax-H3` at its pinned commit. Multiple community HF mirrors expose the same bytes:

| Repository / pinned commit | File | Bytes | LFS SHA-256 |
| --- | --- | ---: | --- |
| `smhfacct/Minimax-H3-fl2va-ref2va-hybrid-models` @ `a36feb17…` | `minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors` | 20,970,379,632 | `a629cfea8d89a071b140c6e1935dc9a23e72de6badc18975a2bb9e6d1423d76d` |
| `OREDDoug18792/Minimax-H3-fl2va-ref2va-hybrid-models` @ `cbed63ff…` | same filename | 20,970,379,632 | `a629cfea8d89a071b140c6e1935dc9a23e72de6badc18975a2bb9e6d1423d76d` |
| `yantongrui/Minimax-H3-fl2va-ref2va-hybrid-models` @ `f41faa53…` | same filename | 20,970,379,632 | `a629cfea8d89a071b140c6e1935dc9a23e72de6badc18975a2bb9e6d1423d76d` |

These are community mirrors, not Sfumato/Comfy-Org first-party artifacts. Record the chosen repository, repo revision, byte count, and hash before any isolated evaluation; do not conflate this hybrid file with `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors` or the native `*-image-*` checkpoints.

## Evaluation boundary

No isolated generation was performed for this research. Before any product decision, a separately authorized test would need pinned software and weight revisions, checksum verification, fixed prompts/references/seeds/sizes, and a clear comparison of:

- native H3 Image W4A8 or NVFP4 versus the current image provider;
- hybrid/Singularity Ref2VA one-frame stills versus native H3 Image at matched dimensions;
- Ostris versus official 2D VAE artifacts and seams;
- reference-conditioned generation versus Qwen Image Edit on edits requiring unchanged regions or text.

Vendor README tables are useful for selecting candidates but are not proof of local quality, hardware fit, license fit, or workbench integration behavior.
