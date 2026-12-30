"""Submit-time materialization of asset, cross-run, and inline media inputs into the current run's media archive."""
from __future__ import annotations

import base64
import binascii
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import inspect
from pathlib import Path
import re
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit
import uuid

from backend.core.errors import ApiError
from backend.core.security import Principal, resolve_contained_path
from backend.domains.assets.version_bytes import AssetVersionBytes
from backend.engine.archived_media import media_collection


class AssetMediaReader(Protocol):
    async def read_version_image_bytes(
        self, asset_id: str, version: int, *, principal: Principal
    ) -> AssetVersionBytes: ...


CrossRunImageReader = Callable[..., Awaitable[tuple[bytes, str]]]
CrossRunMediaReader = CrossRunImageReader


@dataclass(frozen=True, slots=True)
class MaterializedAssetMedia:
    input_values: dict[str, Any]
    created_paths: tuple[Path, ...]
    created_dirs: tuple[Path, ...]
    materialized: tuple[tuple[str, int, str], ...]


_LEGACY_IMAGE_KEYS = frozenset(
    {
        "image", "images", "image_list", "input_image", "input_images",
        "reference_image", "reference_images", "references", "first_frame", "last_frame",
    }
)
_LEGACY_AUDIO_KEYS = frozenset(
    {
        "audio", "audios", "audio_list", "input_audio", "input_audios",
        "reference_audio", "reference_audios", "voice_ref", "bgm", "narration_audio",
    }
)
_LEGACY_VIDEO_KEYS = frozenset(
    {
        "video", "videos", "video_list", "input_video", "input_videos",
        "reference_video", "reference_videos", "source_video",
    }
)
_IMAGE_INPUT_TYPES = frozenset({"image", "image_list"})
_MEDIA_TYPE_TO_KIND = {
    "image": "image",
    "image_list": "image",
    "audio": "audio",
    "audio_list": "audio",
    "video": "video",
    "video_list": "video",
}
_UNSAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SAFE_SUFFIX_RE = re.compile(r"^\.[A-Za-z0-9]{1,8}$")
_RUN_MEDIA_URL_RE = re.compile(r"^/api/(?:v1(?:/self)?|workflows)/runs/([^/]+)/media/([^/?#]+)$")
_ASSET_MEDIA_URL_RE = re.compile(r"^/api/v1(?:/self)?/assets/([^/]+)/versions/(\d+)/media$")
_DATA_URL_RE = re.compile(r"^data:([^;,]+);base64,(.+)$", re.IGNORECASE | re.DOTALL)
MAX_INLINE_IMAGE_BYTES = 25 * 1024 * 1024
MAX_INLINE_AUDIO_BYTES = 64 * 1024 * 1024
MAX_INLINE_VIDEO_BYTES = 100 * 1024 * 1024
MAX_CROSS_RUN_IMAGE_BYTES = 50 * 1024 * 1024
MAX_CROSS_RUN_AUDIO_BYTES = 100 * 1024 * 1024
MAX_CROSS_RUN_VIDEO_BYTES = 512 * 1024 * 1024

_INLINE_LIMIT_BY_KIND = {
    "image": MAX_INLINE_IMAGE_BYTES,
    "audio": MAX_INLINE_AUDIO_BYTES,
    "video": MAX_INLINE_VIDEO_BYTES,
}
_CROSS_RUN_LIMIT_BY_KIND = {
    "image": MAX_CROSS_RUN_IMAGE_BYTES,
    "audio": MAX_CROSS_RUN_AUDIO_BYTES,
    "video": MAX_CROSS_RUN_VIDEO_BYTES,
}
_KIND_LABEL = {"image": "图片", "audio": "音频", "video": "视频"}
_DEFAULT_EXT_BY_KIND = {"image": ".png", "audio": ".wav", "video": ".mp4"}

_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "image/svg+xml": ".svg",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/webm": ".webm",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
    "video/x-msvideo": ".avi",
    "video/mpeg": ".mpeg",
}


def _declared_media_field_kinds(
    workflow: dict[str, Any], input_values: dict[str, Any] | None = None
) -> dict[str, str]:
    field_kinds: dict[str, str] = {}
    if isinstance(workflow, dict):
        fields = workflow.get("inputs")
        if isinstance(fields, list):
            for field in fields:
                if not isinstance(field, dict):
                    continue
                key = field.get("key")
                field_type = str(field.get("type") or "").lower()
                kind = _MEDIA_TYPE_TO_KIND.get(field_type)
                if isinstance(key, str) and key and kind is not None:
                    field_kinds[key] = kind
        steps = workflow.get("steps")
        if isinstance(steps, list):
            for step in steps:
                if not isinstance(step, dict):
                    continue
                cfg = step.get("capabilityConfig")
                ref_mappings = cfg.get("referenceImages") if isinstance(cfg, dict) else None
                if not isinstance(ref_mappings, list):
                    continue
                mapped_input_keys = {
                    str(entry.get("inputKey") or "").strip()
                    for entry in ref_mappings
                    if isinstance(entry, dict) and str(entry.get("inputKey") or "").strip()
                }
                if not mapped_input_keys:
                    continue
                step_inputs = step.get("inputs")
                if not isinstance(step_inputs, list):
                    continue
                for item in step_inputs:
                    if not isinstance(item, dict):
                        continue
                    if str(item.get("key") or "").strip() not in mapped_input_keys:
                        continue
                    source_ref = str(item.get("sourceRef") or "").strip()
                    if source_ref.startswith("input."):
                        root_key = source_ref[len("input.") :].split(".", 1)[0].strip()
                        if root_key and root_key not in field_kinds:
                            field_kinds[root_key] = "image"
    if isinstance(input_values, dict):
        for key in input_values:
            if key in field_kinds:
                continue
            if key in _LEGACY_IMAGE_KEYS:
                field_kinds[key] = "image"
            elif key in _LEGACY_AUDIO_KEYS:
                field_kinds[key] = "audio"
            elif key in _LEGACY_VIDEO_KEYS:
                field_kinds[key] = "video"
    return field_kinds


def _is_mismatched_media_dict(value: dict[str, Any], expected_kind: str) -> bool:
    raw_kind = value.get("kind") or value.get("mediaKind")
    return isinstance(raw_kind, str) and raw_kind not in ("", expected_kind, "media")


def _extract_api_path(raw: str) -> str | None:
    text = raw.strip()
    if not text:
        return None
    if text.startswith("/"):
        return urlsplit(text).path
    if text.lower().startswith(("http://", "https://")):
        parsed = urlsplit(text)
        if parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username and not parsed.password:
            return parsed.path
    return None


def _extract_url_value(
    value: Any, *, expected_kind: str = "image", include_preview_url: bool = False
) -> str | None:
    if isinstance(value, str):
        return value
    if not isinstance(value, dict) or _is_mismatched_media_dict(value, expected_kind):
        return None
    locator = value.get("locator")
    if isinstance(locator, dict):
        if locator.get("type") == "url" and isinstance(locator.get("value"), str):
            return locator["value"]
        return None
    if isinstance(value.get("url"), str):
        return value["url"]
    if include_preview_url and isinstance(value.get("previewUrl"), str):
        return value["previewUrl"]
    return None


def _asset_reference(value: Any, *, field: str, expected_kind: str = "image") -> tuple[str, int] | None:
    raw_url = _extract_url_value(value, expected_kind=expected_kind, include_preview_url=True)
    if isinstance(raw_url, str):
        api_path = _extract_api_path(raw_url)
        if api_path:
            match = _ASSET_MEDIA_URL_RE.fullmatch(api_path)
            if match is not None:
                asset_id = unquote(match.group(1)).strip()
                version = int(match.group(2))
                if not asset_id or version < 1:
                    raise ApiError(
                        400,
                        "INVALID_ASSET_REFERENCE",
                        f"输入字段 {field} 的参考素材必须同时提供 assetId 与正整数 assetVersion",
                    )
                return asset_id, version
    if not isinstance(value, dict):
        return None
    # An existing path/url/dataUrl locator is not an asset reference; never replace it as one.
    if any(key in value for key in ("locator", "path", "url", "dataUrl")):
        return None
    has_id = isinstance(value.get("assetId"), str) and bool(value["assetId"])
    has_version = "assetVersion" in value
    if not has_id and not has_version:
        return None
    asset_id = value.get("assetId")
    version = value.get("assetVersion")
    if (
        not isinstance(asset_id, str) or not asset_id
        or isinstance(version, bool) or not isinstance(version, int) or version < 1
    ):
        raise ApiError(
            400,
            "INVALID_ASSET_REFERENCE",
            f"输入字段 {field} 的参考素材必须同时提供 assetId 与正整数 assetVersion",
        )
    return asset_id, version


def _inline_data_url(value: Any, *, expected_kind: str = "image") -> str | None:
    if isinstance(value, str):
        return value if value.lstrip().lower().startswith("data:") else None
    if not isinstance(value, dict) or _is_mismatched_media_dict(value, expected_kind):
        return None
    raw_data_url = value.get("dataUrl")
    if isinstance(raw_data_url, str) and raw_data_url.lstrip().lower().startswith("data:"):
        return raw_data_url
    locator = value.get("locator")
    if isinstance(locator, dict):
        loc_type = locator.get("type")
        loc_val = locator.get("value")
        if (
            loc_type in ("data_url", "dataUrl", "url")
            and isinstance(loc_val, str)
            and loc_val.lstrip().lower().startswith("data:")
        ):
            return loc_val
    raw_url = value.get("url")
    if isinstance(raw_url, str) and raw_url.lstrip().lower().startswith("data:"):
        return raw_url
    return None


def _cross_run_media_ref(
    value: Any, *, current_run_id: str, expected_kind: str = "image"
) -> tuple[str, str] | None:
    url = _extract_url_value(value, expected_kind=expected_kind)
    if not isinstance(url, str):
        return None
    api_path = _extract_api_path(url)
    if not api_path:
        return None
    match = _RUN_MEDIA_URL_RE.fullmatch(api_path)
    if match is None:
        return None
    src_run_id = match.group(1)
    if src_run_id == current_run_id:
        return None
    filename = unquote(match.group(2)).strip()
    if not filename or "/" in filename or "\\" in filename or filename in (".", "..") or "\0" in filename:
        raise ApiError(400, "INVALID_MEDIA_REFERENCE", "跨运行媒体文件名无效")
    return src_run_id, filename


def _decode_media_data_url(
    data_url: str, *, field: str, expected_kind: str = "image"
) -> tuple[bytes, str]:
    invalid_code = "INVALID_IMAGE_DATA_URL" if expected_kind == "image" else "INVALID_MEDIA_DATA_URL"
    too_large_code = "IMAGE_TOO_LARGE" if expected_kind == "image" else "MEDIA_TOO_LARGE"
    label = _KIND_LABEL[expected_kind]
    max_bytes = _INLINE_LIMIT_BY_KIND[expected_kind]
    max_mb = max(1, max_bytes // (1024 * 1024))

    match = _DATA_URL_RE.fullmatch(data_url.strip())
    if match is None:
        raise ApiError(
            400,
            invalid_code,
            f"输入字段 {field} 的 data URL 格式无效，仅支持 base64 编码的{label}",
        )
    mime = match.group(1).strip().lower()
    ext = _EXT_BY_MIME.get(mime)
    if not ext or not mime.startswith(f"{expected_kind}/"):
        raise ApiError(
            400,
            invalid_code,
            f"输入字段 {field} 的 data URL {label}类型不支持：{mime}",
        )
    payload_b64 = re.sub(r"\s+", "", match.group(2))
    if not payload_b64:
        raise ApiError(
            400,
            invalid_code,
            f"输入字段 {field} 的 base64 {label}内容为空",
        )
    if (len(payload_b64) * 3) // 4 > max_bytes + 4:
        raise ApiError(
            413,
            too_large_code,
            f"输入字段 {field} 的内联{label}超过 {max_mb}MB 上限",
        )
    try:
        raw = base64.b64decode(payload_b64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ApiError(
            400,
            invalid_code,
            f"输入字段 {field} 的 base64 {label}解码失败",
        ) from exc
    if not raw:
        raise ApiError(
            400,
            invalid_code,
            f"输入字段 {field} 的 base64 {label}内容为空",
        )
    if len(raw) > max_bytes:
        raise ApiError(
            413,
            too_large_code,
            f"输入字段 {field} 的内联{label}超过 {max_mb}MB 上限",
        )
    return raw, ext


def _safe_filename(payload: AssetVersionBytes, *, expected_kind: str = "image") -> str:
    original = Path(str(payload.filename or "")).name
    stem = Path(original).stem
    suffix = Path(original).suffix.lower()
    if not _SAFE_SUFFIX_RE.fullmatch(suffix):
        suffix = _EXT_BY_MIME.get(
            payload.mime_type.split(";")[0].strip().lower(),
            _DEFAULT_EXT_BY_KIND.get(expected_kind, ""),
        )
    safe_stem = _UNSAFE_NAME_RE.sub("-", stem).strip("-._")[:48] or expected_kind
    safe_asset = _UNSAFE_NAME_RE.sub("-", payload.asset_id).strip("-._")[:40] or "asset"
    return f"{safe_asset}-v{payload.version}-{safe_stem}{suffix}"[:120]


def _safe_cross_run_filename(
    src_run_id: str, filename: str, *, expected_kind: str = "image"
) -> str:
    original = Path(str(filename or "")).name
    stem = Path(original).stem
    suffix = Path(original).suffix.lower()
    if not _SAFE_SUFFIX_RE.fullmatch(suffix):
        suffix = _DEFAULT_EXT_BY_KIND.get(expected_kind, ".png")
    safe_stem = _UNSAFE_NAME_RE.sub("-", stem).strip("-._")[:48] or expected_kind
    safe_run = _UNSAFE_NAME_RE.sub("-", src_run_id).strip("-._")[:12] or "run"
    return f"run-{safe_run}-{safe_stem}{suffix}"[:120]


def _cleanup(created_paths: list[Path], created_dirs: list[Path]) -> None:
    for path in reversed(created_paths):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    for directory in reversed(created_dirs):
        try:
            directory.rmdir()
        except OSError:
            pass


def contains_asset_references(input_values: dict[str, Any], workflow: dict[str, Any]) -> bool:
    """Detect (and validate the shape of) asset references in image/audio/video fields."""
    if not isinstance(input_values, dict):
        return False
    field_kinds = _declared_media_field_kinds(workflow, input_values)

    def visit(value: Any, *, field: str, expected_kind: str) -> bool:
        if _asset_reference(value, field=field, expected_kind=expected_kind) is not None:
            return True
        if isinstance(value, list):
            return any(visit(item, field=field, expected_kind=expected_kind) for item in value)
        if isinstance(value, dict):
            return any(visit(item, field=field, expected_kind=expected_kind) for item in value.values())
        return False

    return any(
        visit(input_values[key], field=key, expected_kind=kind)
        for key, kind in field_kinds.items()
        if key in input_values
    )


def contains_inline_or_cross_run_media(
    input_values: dict[str, Any],
    workflow: dict[str, Any],
    *,
    current_run_id: Any,
) -> bool:
    """Detect inline data: URLs or cross-run /api/.../runs/.../media/... URLs in media fields."""
    if not isinstance(input_values, dict):
        return False
    field_kinds = _declared_media_field_kinds(workflow, input_values)
    current_id = str(current_run_id)

    def visit(value: Any, *, expected_kind: str) -> bool:
        if _inline_data_url(value, expected_kind=expected_kind) is not None:
            return True
        if _cross_run_media_ref(value, current_run_id=current_id, expected_kind=expected_kind) is not None:
            return True
        if isinstance(value, list):
            return any(visit(item, expected_kind=expected_kind) for item in value)
        if isinstance(value, dict):
            return any(visit(item, expected_kind=expected_kind) for item in value.values())
        return False

    return any(
        visit(input_values[key], expected_kind=kind)
        for key, kind in field_kinds.items()
        if key in input_values
    )


def _run_reader_accepts_kind(run_reader: CrossRunMediaReader) -> bool:
    try:
        sig = inspect.signature(run_reader)
    except (TypeError, ValueError):
        return False
    params = list(sig.parameters.values())
    if any(p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD) for p in params):
        return True
    if "expected_kind" in sig.parameters:
        return True
    positional = [
        p for p in params if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    return len(positional) >= 3


async def materialize_asset_references(
    input_values: dict[str, Any],
    *,
    workflow: dict[str, Any],
    reader: AssetMediaReader | None = None,
    run_reader: CrossRunMediaReader | None = None,
    principal: Principal | None = None,
    run_id: Any,
    data_dir: Path,
) -> MaterializedAssetMedia:
    """Materialize asset refs, cross-run media URLs, and inline data URLs into this run's media archive."""
    values = deepcopy(input_values) if isinstance(input_values, dict) else {}
    field_kinds = _declared_media_field_kinds(workflow, values)
    if not field_kinds:
        return MaterializedAssetMedia(values, (), (), ())

    current_id = str(run_id)
    files_to_write: dict[str, bytes] = {}
    asset_filenames: dict[tuple[str, int, str], str] = {}
    cross_run_filenames: dict[tuple[str, str, str], str] = {}
    pass_kind_to_run_reader = run_reader is not None and _run_reader_accepts_kind(run_reader)

    async def resolve_asset(ref: tuple[str, int], *, expected_kind: str) -> str:
        cache_key = (ref[0], ref[1], expected_kind)
        if cache_key not in asset_filenames:
            if reader is None:
                raise ApiError(503, "ASSET_SERVICE_UNAVAILABLE", "素材服务未配置，无法解析参考素材")
            if principal is None:
                raise ApiError(403, "ASSET_ACCESS_DENIED", "缺少提交用户身份，无法读取素材")
            asset_id, version = ref
            read_media = getattr(reader, "read_version_media_bytes", None)
            if callable(read_media):
                payload = await read_media(
                    asset_id, version, expected_kind=expected_kind, principal=principal
                )
            elif expected_kind == "image":
                payload = await reader.read_version_image_bytes(
                    asset_id, version, principal=principal
                )
            else:
                raise ApiError(503, "ASSET_SERVICE_UNAVAILABLE", "当前素材服务不支持读取非图片素材")
            filename = _safe_filename(payload, expected_kind=expected_kind)
            asset_filenames[cache_key] = filename
            files_to_write[filename] = payload.content
        return asset_filenames[cache_key]

    async def resolve_cross_run(ref: tuple[str, str], *, expected_kind: str) -> str:
        cache_key = (ref[0], ref[1], expected_kind)
        if cache_key not in cross_run_filenames:
            if run_reader is None:
                raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "无法读取跨运行媒体归档")
            src_run_id, src_filename = ref
            if pass_kind_to_run_reader:
                content, actual_name = await run_reader(src_run_id, src_filename, expected_kind)
            else:
                content, actual_name = await run_reader(src_run_id, src_filename)
            filename = _safe_cross_run_filename(src_run_id, actual_name, expected_kind=expected_kind)
            cross_run_filenames[cache_key] = filename
            files_to_write[filename] = content
        return cross_run_filenames[cache_key]

    def resolve_inline(data_url: str, *, field: str, expected_kind: str) -> str:
        content, ext = _decode_media_data_url(data_url, field=field, expected_kind=expected_kind)
        digest = hashlib.sha256(content).hexdigest()[:16]
        filename = f"inline-{digest}{ext}"
        files_to_write[filename] = content
        return filename

    async def rewrite(value: Any, *, field: str, expected_kind: str) -> Any:
        ref = _asset_reference(value, field=field, expected_kind=expected_kind)
        if ref is not None:
            filename = await resolve_asset(ref, expected_kind=expected_kind)
            return media_collection(expected_kind, [filename], run_id)["items"][0]
        data_url = _inline_data_url(value, expected_kind=expected_kind)
        if data_url is not None:
            filename = resolve_inline(data_url, field=field, expected_kind=expected_kind)
            return media_collection(expected_kind, [filename], run_id)["items"][0]
        cross_ref = _cross_run_media_ref(value, current_run_id=current_id, expected_kind=expected_kind)
        if cross_ref is not None:
            filename = await resolve_cross_run(cross_ref, expected_kind=expected_kind)
            return media_collection(expected_kind, [filename], run_id)["items"][0]
        if isinstance(value, list):
            return [await rewrite(item, field=field, expected_kind=expected_kind) for item in value]
        if isinstance(value, dict):
            return {
                key: await rewrite(item, field=field, expected_kind=expected_kind)
                for key, item in value.items()
            }
        return value

    for key in sorted(field_kinds):
        if key not in values:
            continue
        values[key] = await rewrite(values[key], field=key, expected_kind=field_kinds[key])

    if not files_to_write:
        return MaterializedAssetMedia(values, (), (), ())

    run_root = resolve_contained_path(data_dir / "runs", current_id)
    runs_root = (data_dir / "runs").resolve()
    candidates = [runs_root, run_root, run_root / "outputs", run_root / "outputs" / "media"]
    created_dirs: list[Path] = []
    created_paths: list[Path] = []
    try:
        for directory in candidates:
            if not directory.exists():
                created_dirs.append(directory)
                directory.mkdir(parents=True, exist_ok=True)
        for filename, content in files_to_write.items():
            target = resolve_contained_path(candidates[-1], filename)
            if target.exists():
                try:
                    existing = target.read_bytes()
                except OSError as exc:
                    raise ApiError(502, "RUN_MEDIA_UNREADABLE", "运行媒体字节不可读") from exc
                if existing != content:
                    raise ApiError(409, "RUN_MEDIA_CONFLICT", "运行媒体与指定素材版本不一致")
                continue
            temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
            try:
                temp.write_bytes(content)
                temp.replace(target)
            finally:
                if temp.exists():
                    temp.unlink(missing_ok=True)
            created_paths.append(target)
    except Exception:
        _cleanup(created_paths, created_dirs)
        raise

    materialized = tuple(
        (key[0], key[1], asset_filenames[key]) for key in asset_filenames
    )
    return MaterializedAssetMedia(
        values, tuple(created_paths), tuple(created_dirs), materialized
    )


materialize_input_media = materialize_asset_references
