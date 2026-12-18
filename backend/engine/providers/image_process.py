"""Host-side image normalization for `core.code` imageProcess operations.

The sandbox only returns a closed plan. This module owns every pixel operation:
it reads archived media from the current run, performs a pure crop/resize with
Pillow (no model calls, repaint, watermark, text or padding), and publishes the
result back into this run's ``outputs/media`` using the same hard-link/copy
archive pattern as video post-processing.
"""
from __future__ import annotations

import asyncio
import contextlib
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from hashlib import sha256
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

from backend.core.errors import ApiError
from backend.engine.archived_media import media_collection
from backend.engine.contracts import ProviderContext


IMAGE_PROCESS_DECLARATION_TYPE = "image_process"
IMAGE_CROP_OPERATION = "image_crop"

MAX_IMAGE_PROCESS_ITEMS = 16
MAX_IMAGE_PROCESS_INPUT_BYTES = 64 * 1024 * 1024
MAX_IMAGE_PROCESS_OUTPUT_BYTES = 64 * 1024 * 1024
MAX_IMAGE_PROCESS_PIXELS = 80_000_000
MAX_IMAGE_PROCESS_DIMENSION = 16_384
DEFAULT_RATIO_TOLERANCE = 0.005

# The sandbox owes only `plan`; `images` is filled by the host.
REQUIRED_OUTPUT_PORTS: tuple[tuple[str, str], ...] = (("images", "image_list"),)
HOST_FILLED_PORTS = frozenset({"images"})

_PLAN_FIELDS = frozenset(
    {
        "operation",
        "strategy",
        "targetWidth",
        "targetHeight",
        "ratioTolerance",
        "anchor",
        "protectBox",
        "skipIfAspectMatches",
        "resizeToTarget",
    }
)
_CROP_STRATEGIES = frozenset({"strict", "subject_first"})
_ANCHOR_FIELDS = frozenset({"x", "y"})
_PROTECT_BOX_FIELDS = frozenset({"x", "y", "width", "height"})
_IMAGE_EXTENSIONS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP", ".bmp": "BMP"}
_MEDIA_URL_RE = re.compile(r"/api/(?:v1|workflows)/runs/([^/]+)/media/([A-Za-z0-9_.-]+)")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]")
_BOMB_ERRORS: tuple[type[BaseException], ...] = (Image.DecompressionBombError,)
if getattr(Image, "DecompressionBombWarning", None) is not None:
    _BOMB_ERRORS += (Image.DecompressionBombWarning,)


def parse_image_process_declaration(value: Any) -> dict[str, Any] | None:
    """Accept the closed `{type:'image_process',version:1}` declaration."""
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or set(value) != {"type", "version"}
        or value.get("type") != IMAGE_PROCESS_DECLARATION_TYPE
        or isinstance(value.get("version"), bool)
        or value.get("version") != 1
    ):
        raise ApiError(400, "INVALID_CODE_CONFIG", "imageProcess 声明必须是 {type:'image_process',version:1}")
    return {"type": IMAGE_PROCESS_DECLARATION_TYPE, "version": 1}


def _invalid_plan(message: str) -> ApiError:
    return ApiError(400, "INVALID_CODE_OUTPUT", "image_process 处理计划无效：" + message)


def _integer(value: Any, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise _invalid_plan(f"{field} 必须是 {minimum}–{maximum} 的整数")
    return int(value)


def _unit_number(value: Any, field: str, *, default: float | None = None) -> float:
    if value is None and default is not None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid_plan(f"{field} 必须是 0–1 的数字")
    number = float(value)
    if not 0 <= number <= 1:
        raise _invalid_plan(f"{field} 必须是 0–1 的数字")
    return number


def _anchor(value: Any) -> dict[str, float]:
    if value is None:
        return {"x": 0.5, "y": 0.5}
    if not isinstance(value, dict) or set(value) != _ANCHOR_FIELDS:
        raise _invalid_plan("anchor 只能包含 x/y")
    return {"x": _unit_number(value["x"], "anchor.x"), "y": _unit_number(value["y"], "anchor.y")}


def _protect_box(value: Any) -> dict[str, float] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != _PROTECT_BOX_FIELDS:
        raise _invalid_plan("protectBox 只能包含 x/y/width/height")
    box = {
        "x": _unit_number(value["x"], "protectBox.x"),
        "y": _unit_number(value["y"], "protectBox.y"),
        "width": _unit_number(value["width"], "protectBox.width"),
        "height": _unit_number(value["height"], "protectBox.height"),
    }
    if box["width"] <= 0 or box["height"] <= 0 or box["x"] + box["width"] > 1 or box["y"] + box["height"] > 1:
        raise _invalid_plan("protectBox 必须位于 0–1 归一化坐标内且宽高为正")
    return box


def parse_image_crop_plan(value: Any) -> dict[str, Any]:
    """Validate the sandbox-returned plan against a closed, path-free vocabulary."""
    if not isinstance(value, dict):
        raise _invalid_plan("plan 必须是 JSON 对象")
    extra = sorted(set(value) - _PLAN_FIELDS, key=str)
    if extra:
        raise _invalid_plan("不允许的字段 " + "、".join(str(field) for field in extra))
    if value.get("operation") != IMAGE_CROP_OPERATION:
        raise _invalid_plan("operation 必须是 image_crop")
    width = _integer(value.get("targetWidth"), "targetWidth", 1, MAX_IMAGE_PROCESS_DIMENSION)
    height = _integer(value.get("targetHeight"), "targetHeight", 1, MAX_IMAGE_PROCESS_DIMENSION)
    strategy = value.get("strategy", "strict")
    if strategy not in _CROP_STRATEGIES:
        raise _invalid_plan("strategy 必须是 strict 或 subject_first")
    tolerance_value = value.get("ratioTolerance", DEFAULT_RATIO_TOLERANCE)
    if isinstance(tolerance_value, bool) or not isinstance(tolerance_value, (int, float)) or not 0 <= float(tolerance_value) <= 0.1:
        raise _invalid_plan("ratioTolerance 必须是 0–0.1 的数字")
    skip = value.get("skipIfAspectMatches", True)
    if not isinstance(skip, bool):
        raise _invalid_plan("skipIfAspectMatches 必须是布尔值")
    resize_raw = value.get("resizeToTarget")
    if resize_raw is not None and not isinstance(resize_raw, bool):
        raise _invalid_plan("resizeToTarget 必须是布尔值")
    resize_to_target = (strategy != "subject_first") if resize_raw is None else resize_raw
    return {
        "operation": IMAGE_CROP_OPERATION,
        "strategy": strategy,
        "targetWidth": width,
        "targetHeight": height,
        "ratioTolerance": float(tolerance_value),
        "anchor": _anchor(value.get("anchor")),
        "anchorExplicit": value.get("anchor") is not None,
        "protectBox": _protect_box(value.get("protectBox")),
        "skipIfAspectMatches": skip,
        "resizeToTarget": resize_to_target,
    }


def _inside(root: Path, candidate: Path) -> bool:
    try:
        return candidate.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def _safe_name(value: str) -> str:
    return _SAFE_NAME_RE.sub("_", value)[:60] or "step"


class ImageProcessHost:
    """Owns the Pillow crop/resize pass and the run-local media archive."""

    def __init__(self, *, artifacts_root: Path | None = None) -> None:
        self._artifacts_root = artifacts_root

    def _run_dir(self, ctx: ProviderContext) -> Path:
        if self._artifacts_root is None:
            raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "运行归档目录未配置")
        root = self._artifacts_root.resolve()
        target = (root / str(ctx.run_id)).resolve()
        if target == root or not target.is_relative_to(root):
            raise ApiError(400, "ARTIFACTS_UNAVAILABLE", "运行归档目录越界")
        return target

    def _resolve_sources(self, ctx: ProviderContext, run_dir: Path) -> list[Path]:
        value = ctx.inputs.get("images")
        if not isinstance(value, dict) or not isinstance(value.get("items"), list):
            value = ctx.inputs.get("image")
        items = value.get("items") if isinstance(value, dict) else None
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_IMAGE_PROCESS_ITEMS:
            raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片处理需要 1–16 个 images 输入")
        allowed_roots = (run_dir / "inputs" / "files", run_dir / "outputs" / "media")
        sources: list[Path] = []
        for item in items:
            if not isinstance(item, dict):
                raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片处理输入必须是本次运行归档媒体")
            if str(item.get("kind") or item.get("mediaKind") or "image") != "image":
                raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片处理输入必须是图片")
            if isinstance(item.get("url"), str):
                raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片处理不接受 URL 或外部路径")
            locator = item.get("locator") if isinstance(item.get("locator"), dict) else {}
            candidate: Path | None = None
            locator_type = locator.get("type")
            if locator_type == "url" and isinstance(locator.get("value"), str):
                match = _MEDIA_URL_RE.fullmatch(locator["value"])
                if match is None or match.group(1) != str(ctx.run_id):
                    raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片处理只接受本次运行归档的图片 URL")
                candidate = run_dir / "outputs" / "media" / match.group(2)
            elif locator_type == "path" and isinstance(locator.get("value"), str):
                candidate = Path(locator["value"])
            elif isinstance(item.get("path"), str):
                candidate = Path(item["path"])
            if candidate is None or not candidate.is_absolute():
                raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片处理只接受本次运行归档的绝对路径")
            if candidate.is_symlink() or not any(_inside(root, candidate) for root in allowed_roots) or not candidate.is_file():
                raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片处理输入越出授权归档目录")
            size = candidate.stat().st_size
            if size <= 0 or size > MAX_IMAGE_PROCESS_INPUT_BYTES:
                raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片为空或超过 64MB 输入上限")
            suffix = candidate.suffix.lower()
            if suffix not in _IMAGE_EXTENSIONS:
                raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片格式仅支持 PNG/JPEG/WebP/BMP")
            sources.append(candidate)
        return sources

    @staticmethod
    def _open_base(source: Path) -> tuple[Image.Image, str, bytes | None]:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(source) as opened:
                    width, height = opened.size
                    if width < 1 or height < 1 or width * height > MAX_IMAGE_PROCESS_PIXELS:
                        raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片像素尺寸超过处理上限")
                    image_format = opened.format or ""
                    icc_profile = opened.info.get("icc_profile")
                    base = ImageOps.exif_transpose(opened)
                    base.load()
                    base = base.copy()
        except ApiError:
            raise
        except _BOMB_ERRORS as exc:
            raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片尺寸触发解压炸弹保护") from exc
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片内容无法读取") from exc
        if image_format not in {"PNG", "JPEG", "WEBP", "BMP"}:
            raise ApiError(400, "IMAGE_CROP_INPUT_INVALID", "图片格式仅支持 PNG/JPEG/WebP/BMP")
        return base, image_format, icc_profile if isinstance(icc_profile, bytes) else None

    @staticmethod
    def _flatten_alpha(base: Image.Image) -> Image.Image:
        has_alpha = "A" in base.getbands() or "transparency" in base.info
        if not has_alpha:
            return base
        rgba = base.convert("RGBA")
        white = Image.new("RGB", rgba.size, (255, 255, 255))
        white.paste(rgba, mask=rgba.getchannel("A"))
        return white

    @staticmethod
    def _containment_range(
        subject_start: float,
        subject_end: float,
        crop_size: int,
        source_size: int,
    ) -> tuple[int, int] | None:
        lower = max(0, math.ceil(subject_end - crop_size - 0.5))
        upper = min(source_size - crop_size, math.floor(subject_start + 0.5))
        return None if lower > upper else (lower, upper)

    @staticmethod
    def _floor_decimal(value: Decimal) -> int:
        return int(value.to_integral_value(rounding=ROUND_FLOOR))

    @staticmethod
    def _ceil_decimal(value: Decimal) -> int:
        return int(value.to_integral_value(rounding=ROUND_CEILING))

    @classmethod
    def _subject_edges(
        cls, width: int, height: int, protect: dict[str, float]
    ) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """Return exact decimal pixel edges for the normalized protectBox.

        ``JSON`` normalizes the box as float, so converting the original decimal
        text back with ``str`` avoids float noise at exact pixel boundaries such
        as ``0.1 + 0.2``.  Subject-first crops must contain those edges without
        relying on the strict mode's half-pixel tolerance.
        """
        x = Decimal(str(protect["x"]))
        y = Decimal(str(protect["y"]))
        return (
            x * width,
            (x + Decimal(str(protect["width"]))) * width,
            y * height,
            (y + Decimal(str(protect["height"]))) * height,
        )

    @classmethod
    def _subject_first_crop_box(
        cls, width: int, height: int, plan: dict[str, Any]
    ) -> tuple[int, int, int, int]:
        """Crop the largest window with the closest achievable target ratio.

        The optimization is lexicographic: first minimize the aspect-ratio error
        (``abs(w/h - target)``), then maximize pixel area for that same ratio.
        When the exact target ratio is reachable this therefore selects its
        largest integer multiple, rather than falling back to a larger but less
        accurate window.  The protectBox is contained on exact integer pixel
        edges, not with the legacy half-pixel tolerance.
        """
        target_ratio = plan["targetWidth"] / plan["targetHeight"]
        current_ratio = width / height
        if abs(current_ratio - target_ratio) / target_ratio <= plan["ratioTolerance"] and plan["skipIfAspectMatches"]:
            return (0, 0, width, height)

        protect = plan.get("protectBox")
        if protect is not None:
            subject_left, subject_right, subject_top, subject_bottom = cls._subject_edges(width, height, protect)
            min_width = max(1, cls._ceil_decimal(subject_right) - cls._floor_decimal(subject_left))
            min_height = max(1, cls._ceil_decimal(subject_bottom) - cls._floor_decimal(subject_top))
        else:
            subject_left = subject_right = subject_top = subject_bottom = Decimal(0)
            min_width = min_height = 1
        # Containment always leaves at least the in-bounds protectBox reachable.
        min_width = min(width, min_width)
        min_height = min(height, min_height)

        target_width = plan["targetWidth"]
        target_height = plan["targetHeight"]
        best: tuple[int, int, int, int] | None = None  # (width, height, |cross product|, area)
        for crop_width in range(min_width, width + 1):
            quotient, remainder = divmod(crop_width * target_height, target_width)
            candidate_heights = (quotient,) if remainder == 0 else (quotient, quotient + 1)
            for raw_height in candidate_heights:
                crop_height = min(height, max(min_height, raw_height))
                diff = abs(crop_width * target_height - crop_height * target_width)
                area = crop_width * crop_height
                if best is None:
                    best = (crop_width, crop_height, diff, area)
                    continue
                best_width, best_height, best_diff, best_area = best
                # Compare |w/h - target| without floats: diff/h, where h > 0.
                left = diff * best_height
                right = best_diff * crop_height
                if left < right or (
                    left == right
                    and (area > best_area or (area == best_area and (crop_width, crop_height) > (best_width, best_height)))
                ):
                    best = (crop_width, crop_height, diff, area)
        assert best is not None
        crop_width, crop_height = best[0], best[1]

        max_left = width - crop_width
        max_top = height - crop_height
        left = max(0, min(max_left, int(max_left * plan["anchor"]["x"])))
        top = max(0, min(max_top, int(max_top * plan["anchor"]["y"])))
        if protect is not None:
            left = min(max(left, max(0, cls._ceil_decimal(subject_right - crop_width))), min(max_left, cls._floor_decimal(subject_left)))
            top = min(max(top, max(0, cls._ceil_decimal(subject_bottom - crop_height))), min(max_top, cls._floor_decimal(subject_top)))
        return (left, top, left + crop_width, top + crop_height)

    @staticmethod
    def _crop_box(width: int, height: int, plan: dict[str, Any]) -> tuple[int, int, int, int]:
        if plan["strategy"] == "subject_first":
            return ImageProcessHost._subject_first_crop_box(width, height, plan)
        target_ratio = plan["targetWidth"] / plan["targetHeight"]
        current_ratio = width / height
        if abs(current_ratio - target_ratio) / target_ratio <= plan["ratioTolerance"] and plan["skipIfAspectMatches"]:
            return (0, 0, width, height)
        if current_ratio > target_ratio:
            crop_width = max(1, round(height * target_ratio))
            crop_height = height
            max_offset = width - crop_width
            left = max(0, min(max_offset, int(max_offset * plan["anchor"]["x"])))
            top = 0
        else:
            crop_width = width
            crop_height = max(1, round(width / target_ratio))
            max_offset = height - crop_height
            left = 0
            top = max(0, min(max_offset, int(max_offset * plan["anchor"]["y"])))
        box = (left, top, left + crop_width, top + crop_height)
        protect = plan.get("protectBox")
        if protect is not None:
            subject = (
                protect["x"] * width,
                protect["y"] * height,
                (protect["x"] + protect["width"]) * width,
                (protect["y"] + protect["height"]) * height,
            )
            if not plan.get("anchorExplicit", "anchor" in plan):
                x_range = ImageProcessHost._containment_range(
                    subject[0], subject[2], crop_width, width
                )
                y_range = ImageProcessHost._containment_range(
                    subject[1], subject[3], crop_height, height
                )
                if x_range is not None and y_range is not None:
                    left = min(max(left, x_range[0]), x_range[1])
                    top = min(max(top, y_range[0]), y_range[1])
                    box = (left, top, left + crop_width, top + crop_height)
            if (
                subject[0] < box[0] - 0.5 or subject[1] < box[1] - 0.5
                or subject[2] > box[2] + 0.5 or subject[3] > box[3] + 0.5
            ):
                raise ApiError(400, "IMAGE_CROP_SUBJECT_CLIPPED", "裁切窗口无法完整包含 protectBox 指定的主体")
        return box

    @classmethod
    def _process_one(cls, source: Path, destination: Path, plan: dict[str, Any]) -> tuple[int, int]:
        suffix = source.suffix.lower()
        base, image_format, icc_profile = cls._open_base(source)
        width, height = base.size
        box = cls._crop_box(width, height, plan)
        if box == (0, 0, width, height) and plan["skipIfAspectMatches"]:
            shutil.copyfile(source, destination)
            return base.size
        image = cls._flatten_alpha(base)
        cropped = image.crop(box)
        # Subject-first preserves real crop dimensions by default. When resizeToTarget
        # is explicitly opted in, only scale proportionally if the crop matches target
        # aspect ratio within ratioTolerance so subjects are never stretched.
        should_resize = plan.get("resizeToTarget", plan["strategy"] != "subject_first")
        if should_resize and cropped.size != (plan["targetWidth"], plan["targetHeight"]):
            target_ratio = plan["targetWidth"] / plan["targetHeight"]
            cropped_ratio = cropped.size[0] / cropped.size[1]
            if plan["strategy"] != "subject_first" or abs(cropped_ratio - target_ratio) / target_ratio <= plan["ratioTolerance"]:
                cropped = cropped.resize((plan["targetWidth"], plan["targetHeight"]), Image.Resampling.LANCZOS)
        if image_format == "JPEG" and cropped.mode != "RGB":
            cropped = cropped.convert("RGB")
        save_kwargs: dict[str, Any] = {}
        if icc_profile is not None:
            save_kwargs["icc_profile"] = icc_profile
        if image_format == "JPEG":
            save_kwargs.update({"quality": 95, "subsampling": 0})
        try:
            cropped.save(destination, format=image_format, **save_kwargs)
        except (OSError, ValueError) as exc:
            raise ApiError(400, "IMAGE_CROP_OUTPUT_INVALID", "裁切结果无法写回原图片格式") from exc
        size = destination.stat().st_size
        if size <= 0 or size > MAX_IMAGE_PROCESS_OUTPUT_BYTES:
            raise ApiError(400, "IMAGE_CROP_OUTPUT_INVALID", "裁切输出超过 64MB 上限")
        return cropped.size

    @staticmethod
    def _publish(source: Path, destination: Path) -> None:
        """Hard-link into the run media directory, falling back to a copy off-volume."""
        destination.unlink(missing_ok=True)
        try:
            os.link(source, destination)
        except OSError:
            shutil.copyfile(source, destination)

    async def execute(
        self, ctx: ProviderContext, declaration: dict[str, Any], plan_value: Any
    ) -> dict[str, Any]:
        """Crop all archived input images and return one archived `image_list`."""
        if declaration.get("version") != 1:
            raise ApiError(409, "IMAGE_PROCESS_VALIDATION_BLOCKED", "imageProcess 仅支持 version:1")
        plan = parse_image_crop_plan(plan_value)
        run_dir = self._run_dir(ctx)
        sources = self._resolve_sources(ctx, run_dir)
        media_dir = run_dir / "outputs" / "media"
        if not _inside(run_dir, media_dir):
            raise ApiError(400, "ARTIFACTS_UNAVAILABLE", "运行媒体目录越界")
        slot = sha256(f"{ctx.step_id}|{ctx.item_key}".encode("utf-8")).hexdigest()[:20]
        work_root = run_dir / "image-process"
        work_root.mkdir(parents=True, exist_ok=True)
        work_directory = Path(tempfile.mkdtemp(prefix=f"{slot}-", dir=str(work_root)))
        try:
            media_dir.mkdir(parents=True, exist_ok=True)
            published: list[tuple[str, int, int]] = []
            for index, source in enumerate(sources):
                if ctx.cancel_event.is_set():
                    raise asyncio.CancelledError("Run cancelled during image processing")
                suffix = source.suffix.lower()
                temporary = work_directory / f"{index:02d}-source{suffix}"
                dimensions = await asyncio.to_thread(self._process_one, source, temporary, plan)
                if ctx.cancel_event.is_set():
                    raise asyncio.CancelledError("Run cancelled during image processing")
                name = f"image-process-{_safe_name(ctx.step_id)}-{slot}-{index:02d}{suffix}"
                try:
                    self._publish(temporary, media_dir / name)
                except OSError as exc:
                    for published_name, _width, _height in published:
                        with contextlib.suppress(OSError):
                            (media_dir / published_name).unlink()
                    raise ApiError(400, "IMAGE_CROP_OUTPUT_INVALID", "无法发布裁切后的图片") from exc
                published.append((name, dimensions[0], dimensions[1]))
            value = media_collection("image", [name for name, _width, _height in published], ctx.run_id)
            for item, (_name, item_width, item_height) in zip(value["items"], published):
                # Persist real pixel dimensions next to the archived file; the
                # plan's targetWidth/targetHeight can be a request, not the crop.
                item["width"] = item_width
                item["height"] = item_height
            return value
        finally:
            shutil.rmtree(work_directory, ignore_errors=True)
