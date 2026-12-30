# Fix Audio/Video Media Inputs Without Archived-Only Restriction

## Root Cause
1. `backend/domains/runs/asset_media.py` only materialized `image` / `image_list` fields at run submission and rerun time (`_IMAGE_INPUT_TYPES`, `read_version_image_bytes`, `_read_cross_run_image_bytes`). Workflow inputs of type `video`, `video_list`, `audio`, and `audio_list` (such as `video_audio_review`'s `video` asset reference `{assetId, assetVersion}` or `voice_qwen3_tts`'s cross-run `reference_audio` URL) were left unmaterialized.
2. `backend/engine/providers/audiocpp_asr.py`, `audiocpp_tts.py`, and `music.py` called `resolve_media_files(...)`, which strictly required media to be pre-archived under the current run's directory and raised `TELA_INVALID_INPUT` (`Tela video 需要本次运行已归档的 video 媒体`).

## Changes
1. **Submit-time media materialization (`backend/domains/runs/asset_media.py`, `service.py`, `service_stream_media.py`)**:
   - Generalize field discovery to support `image`/`image_list`, `audio`/`audio_list`, and `video`/`video_list` inputs (plus legacy untyped audio/video/image keys), enforcing per-field expected media kind so kind mismatches (e.g., video asset in an image field) are still rejected.
   - Use `AssetService.read_version_media_bytes(..., expected_kind=...)` (with backwards-compatible fallback to `read_version_image_bytes` for image-only fake readers).
   - Generalize `_read_cross_run_image_bytes` to `_read_cross_run_media_bytes(..., expected_kind=...)` with per-kind MIME validation and size caps (50MB image / 100MB audio / 512MB video), preserving `_read_cross_run_image_bytes` as a wrapper.
   - Support inline base64 `data:` URLs for audio and video in addition to images.
2. **Execution-time direct media resolution (`backend/engine/archived_media.py`, `audiocpp_asr.py`, `audiocpp_tts.py`, `music.py`)**:
   - Add `resolve_or_fetch_media_file(...)` to resolve current-run archived media first, and otherwise accept inline `data:` URLs and `http(s)://` media URLs (with SSRF check for non-loopback hosts and size cap) directly into the provider scratch directory without requiring prior run archiving.
   - Replace leaked `"Tela ..."` error messages in `audiocpp_asr`, `audiocpp_tts`, and `music` with provider-accurate messages while preserving host filesystem isolation.
3. **Tests & Versioning**:
   - Add unit tests in `tests/test_backend_run_asset_media.py` and `tests/test_backend_audiocpp_asr.py` covering video/audio asset refs, asset URLs, cross-run URLs, inline `data:` URLs, direct `http(s)://` URLs, and kind-mismatch / SSRF / local-path-traversal rejection.
   - Bump `package.json` version `0.16.35` -> `0.16.36`.
