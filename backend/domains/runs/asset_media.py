"""Submit-time materialization of asset references into the current run's media archive."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Protocol
import uuid

from backend.core.errors import ApiError
from backend.core.security import Principal, resolve_contained_path
from backend.domains.assets.version_bytes import AssetVersionBytes
from backend.engine.archived_media import media_collection


class AssetMediaReader(Protocol):
    async def read_version_image_bytes(
        self, asset_id: str, version: int, *, principal: Principal
    ) -> AssetVersionBytes: ...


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
_IMAGE_INPUT_TYPES = frozenset({"image", "image_list"})
_UNSAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SAFE_SUFFIX_RE = re.compile(r"^\.[A-Za-z0-9]{1,8}$")
_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "image/svg+xml": ".svg",
}


def _declared_image_keys(workflow: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    fields = workflow.get("inputs") if isinstance(workflow, dict) else None
    if not isinstance(fields, list):
        return keys
    for field in fields:
        if not isinstance(field, dict):
            continue
        key = field.get("key")
        field_type = str(field.get("type") or "").lower()
        if isinstance(key, str) and key and field_type in _IMAGE_INPUT_TYPES:
            keys.add(key)
    return keys


def _asset_reference(value: Any, *, field: str) -> tuple[str, int] | None:
    if not isinstance(value, dict):
        return None
    # An existing path/url locator is already run-local; never replace it silently.
    if any(key in value for key in ("locator", "path", "url")):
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


def _safe_filename(payload: AssetVersionBytes) -> str:
    original = Path(str(payload.filename or "")).name
    stem = Path(original).stem
    suffix = Path(original).suffix.lower()
    if not _SAFE_SUFFIX_RE.fullmatch(suffix):
        suffix = _EXT_BY_MIME.get(payload.mime_type.split(";")[0].strip().lower(), "")
    safe_stem = _UNSAFE_NAME_RE.sub("-", stem).strip("-._")[:48] or "image"
    safe_asset = _UNSAFE_NAME_RE.sub("-", payload.asset_id).strip("-._")[:40] or "asset"
    return f"{safe_asset}-v{payload.version}-{safe_stem}{suffix}"[:120]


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
    """Detect (and validate the shape of) asset references in image fields."""
    if not isinstance(input_values, dict):
        return False
    image_keys = _declared_image_keys(workflow)
    image_keys.update(key for key in _LEGACY_IMAGE_KEYS if key in input_values)

    def visit(value: Any, *, field: str) -> bool:
        if _asset_reference(value, field=field) is not None:
            return True
        if isinstance(value, list):
            return any(visit(item, field=field) for item in value)
        if isinstance(value, dict):
            return any(visit(item, field=field) for item in value.values())
        return False

    return any(visit(input_values[key], field=key) for key in image_keys if key in input_values)


async def materialize_asset_references(
    input_values: dict[str, Any],
    *,
    workflow: dict[str, Any],
    reader: AssetMediaReader,
    principal: Principal,
    run_id: Any,
    data_dir: Path,
) -> MaterializedAssetMedia:
    """Read exact asset versions and return submit values with run-local image locators."""
    values = deepcopy(input_values) if isinstance(input_values, dict) else {}
    image_keys = _declared_image_keys(workflow)
    image_keys.update(key for key in _LEGACY_IMAGE_KEYS if key in values)
    if not image_keys:
        return MaterializedAssetMedia(values, (), (), ())

    payloads: dict[tuple[str, int], AssetVersionBytes] = {}
    filenames: dict[tuple[str, int], str] = {}

    async def resolve(ref: tuple[str, int]) -> str:
        if ref not in payloads:
            asset_id, version = ref
            payloads[ref] = await reader.read_version_image_bytes(
                asset_id, version, principal=principal
            )
            filenames[ref] = _safe_filename(payloads[ref])
        return filenames[ref]

    async def rewrite(value: Any, *, field: str) -> Any:
        ref = _asset_reference(value, field=field)
        if ref is not None:
            filename = await resolve(ref)
            return media_collection("image", [filename], run_id)["items"][0]
        if isinstance(value, list):
            return [await rewrite(item, field=field) for item in value]
        if isinstance(value, dict):
            return {key: await rewrite(item, field=field) for key, item in value.items()}
        return value

    for key in sorted(image_keys):
        if key not in values:
            continue
        values[key] = await rewrite(values[key], field=key)

    if not payloads:
        return MaterializedAssetMedia(values, (), (), ())

    run_root = resolve_contained_path(data_dir / "runs", str(run_id))
    runs_root = (data_dir / "runs").resolve()
    candidates = [runs_root, run_root, run_root / "outputs", run_root / "outputs" / "media"]
    created_dirs: list[Path] = []
    created_paths: list[Path] = []
    try:
        for directory in candidates:
            if not directory.exists():
                created_dirs.append(directory)
                directory.mkdir(parents=True, exist_ok=True)
        for ref, payload in payloads.items():
            target = resolve_contained_path(candidates[-1], filenames[ref])
            if target.exists():
                try:
                    existing = target.read_bytes()
                except OSError as exc:
                    raise ApiError(502, "RUN_MEDIA_UNREADABLE", "运行媒体字节不可读") from exc
                if existing != payload.content:
                    raise ApiError(409, "RUN_MEDIA_CONFLICT", "运行媒体与指定素材版本不一致")
                continue
            temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
            try:
                temp.write_bytes(payload.content)
                temp.replace(target)
            finally:
                if temp.exists():
                    temp.unlink(missing_ok=True)
            created_paths.append(target)
    except Exception:
        _cleanup(created_paths, created_dirs)
        raise

    materialized = tuple(
        (ref[0], ref[1], filenames[ref]) for ref in payloads
    )
    return MaterializedAssetMedia(
        values, tuple(created_paths), tuple(created_dirs), materialized
    )
