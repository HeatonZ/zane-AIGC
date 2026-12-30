"""Asset preprocessing helpers for native Vox rendering (PIL + NumPy).

Supports optional external ``rembg`` subprocess via ``VOX_REMBG_CMD`` while providing
a deterministic, dependency-free pure PIL/NumPy fallback for studio cutouts and 2.5D
depth separation so every environment and unit test works reliably.
"""
from __future__ import annotations

import os
from pathlib import Path
import shlex
import subprocess

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter


def make_grain_tile(out_path: Path, width: int = 540, height: int = 960, seed: int = 20261230) -> Path:
    """Create a subtle reusable RGBA film-grain overlay tile."""
    rng = np.random.default_rng(seed)
    g_noise = rng.normal(128.0, 30.0, (height, width)).astype(np.float32)
    g_val = np.clip(g_noise, 0, 255).astype(np.uint8)
    alpha = np.clip(np.abs(g_noise - 128.0) * 1.05, 0, 76).astype(np.uint8)
    rgba = np.dstack([g_val, g_val, np.clip(g_val - 4, 0, 255).astype(np.uint8), alpha])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, mode="RGBA").save(out_path, optimize=True)
    return out_path


def _fill_crop(im: Image.Image, target_w: int, target_h: int) -> Image.Image:
    scale = max(target_w / max(1, im.width), target_h / max(1, im.height))
    rw = max(target_w, int(round(im.width * scale)))
    rh = max(target_h, int(round(im.height * scale)))
    resized = im.resize((rw, rh), Image.Resampling.LANCZOS)
    ox = (rw - target_w) // 2
    oy = (rh - target_h) // 2
    return resized.crop((ox, oy, ox + target_w, oy + target_h))


def prepare_full_frame(
    src_path: Path,
    out_path: Path,
    width: int = 1080,
    height: int = 1920,
    seed: int = 20261230,
) -> Path:
    """Cover-crop a source image to canvas dimensions with gentle editorial grading."""
    im = Image.open(src_path).convert("RGB")
    im = _fill_crop(im, width, height)
    im = ImageEnhance.Contrast(im).enhance(1.06)
    im = ImageEnhance.Color(im).enhance(0.97)
    im = ImageEnhance.Sharpness(im).enhance(1.05)
    rng = np.random.default_rng(seed)
    arr = np.asarray(im, dtype=np.float32)
    grain = rng.normal(0.0, 1.4, (arr.shape[0], arr.shape[1], 1)).astype(np.float32)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.clip(arr + grain, 0, 255).astype(np.uint8), mode="RGB").save(out_path, optimize=True)
    return out_path


def _try_external_rembg(src_path: Path, out_path: Path) -> bool:
    raw_cmd = os.environ.get("VOX_REMBG_CMD", "").strip()
    if not raw_cmd:
        return False
    try:
        argv = shlex.split(raw_cmd)
        argv.extend([str(src_path), str(out_path)])
        res = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False)
        return res.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 100
    except Exception:
        return False


def _studio_border_alpha_mask(arr: np.ndarray, tol: float = 34.0) -> np.ndarray:
    """Compute foreground alpha (0..255) by comparing pixel color distance to image border median."""
    h, w, _ = arr.shape
    border_pixels = np.concatenate([
        arr[: max(1, h // 40), :, :].reshape(-1, 3),
        arr[-max(1, h // 40) :, :, :].reshape(-1, 3),
        arr[:, : max(1, w // 40), :].reshape(-1, 3),
        arr[:, -max(1, w // 40) :, :].reshape(-1, 3),
    ], axis=0)
    bg_color = np.median(border_pixels.astype(np.float32), axis=0)
    diff = np.linalg.norm(arr.astype(np.float32) - bg_color[None, None, :], axis=2)
    alpha = np.clip((diff - tol * 0.55) / max(1.0, tol * 0.9), 0.0, 1.0)
    # Soft feather to avoid jagged edges
    alpha_img = Image.fromarray((alpha * 255.0).astype(np.uint8), mode="L").filter(ImageFilter.GaussianBlur(radius=1.2))
    return np.asarray(alpha_img, dtype=np.uint8)


def extract_alpha_cutout(src_path: Path, out_path: Path, target_h: int = 460) -> Path:
    """Produce a transparent PNG prop cutout cropped tightly to its subject bounds."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_rgba = out_path.with_suffix(".rembg.png")
    if _try_external_rembg(src_path, tmp_rgba):
        im = Image.open(tmp_rgba).convert("RGBA")
        tmp_rgba.unlink(missing_ok=True)
    else:
        tmp_rgba.unlink(missing_ok=True)
        with Image.open(src_path) as opened:
            has_alpha = opened.mode in ("RGBA", "LA") or (opened.mode == "P" and "transparency" in opened.info)
            if has_alpha:
                rgba_in = opened.convert("RGBA")
                a_arr = np.asarray(rgba_in.split()[3], dtype=np.uint8)
                if int((a_arr < 245).sum()) >= int(a_arr.size * 0.02):
                    im = rgba_in
                else:
                    rgb = rgba_in.convert("RGB")
                    arr = np.asarray(rgb, dtype=np.uint8)
                    alpha = _studio_border_alpha_mask(arr, tol=36.0)
                    if int((alpha > 64).sum()) < int(alpha.size * 0.02):
                        alpha = np.full(alpha.shape, 255, dtype=np.uint8)
                    im = Image.fromarray(np.dstack([arr, alpha]), mode="RGBA")
            else:
                rgb = opened.convert("RGB")
                arr = np.asarray(rgb, dtype=np.uint8)
                alpha = _studio_border_alpha_mask(arr, tol=36.0)
                if int((alpha > 64).sum()) < int(alpha.size * 0.02):
                    # If the image has almost no border contrast, preserve the full centered card softly
                    alpha = np.full(alpha.shape, 255, dtype=np.uint8)
                im = Image.fromarray(np.dstack([arr, alpha]), mode="RGBA")

    bbox = im.split()[3].getbbox()
    if bbox:
        im = im.crop(bbox)
    if target_h > 0 and im.height > 0:
        scale = target_h / float(im.height)
        nw = max(1, int(round(im.width * scale)))
        im = im.resize((nw, int(target_h)), Image.Resampling.LANCZOS)
    im.save(out_path, optimize=True)
    return out_path


def make_depth_pair(
    src_path: Path,
    fg_out: Path,
    bg_out: Path,
    width: int = 1080,
    height: int = 1920,
) -> tuple[Path, Path]:
    """Split a frame into transparent foreground layer + softly blurred full-bleed background."""
    fg_out.parent.mkdir(parents=True, exist_ok=True)
    bg_out.parent.mkdir(parents=True, exist_ok=True)

    full = _fill_crop(Image.open(src_path).convert("RGB"), width, height)
    bg = full.filter(ImageFilter.GaussianBlur(radius=4.5))
    bg = ImageEnhance.Brightness(bg).enhance(0.84)
    bg.save(bg_out, optimize=True)

    if _try_external_rembg(src_path, fg_out):
        fg_raw = Image.open(fg_out).convert("RGBA")
        if fg_raw.size != (width, height):
            fg_raw = _fill_crop(fg_raw, width, height)
            fg_raw.save(fg_out, optimize=True)
        return fg_out, bg_out

    # Pure PIL/NumPy fallback: keep lower-center subject via soft elliptical matte combined with border contrast
    arr = np.asarray(full, dtype=np.uint8)
    border_alpha = _studio_border_alpha_mask(arr, tol=30.0).astype(np.float32) / 255.0
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    nx = (xx / float(width) - 0.5) / 0.44
    ny = (yy / float(height) - 0.62) / 0.44
    radial = np.clip(1.0 - np.maximum(0.0, nx * nx + ny * ny - 0.55) / 0.45, 0.0, 1.0)
    fg_alpha = np.clip(np.maximum(border_alpha * 0.9, radial * 0.85), 0.0, 1.0)
    # Keep top band transparent so behind-character depth typography reads clearly
    top_fade = np.clip((yy / float(height) - 0.14) / 0.16, 0.0, 1.0)
    fg_alpha = fg_alpha * top_fade
    fg_alpha_img = Image.fromarray((fg_alpha * 255.0).astype(np.uint8), mode="L").filter(ImageFilter.GaussianBlur(radius=2.0))
    rgba = np.dstack([arr, np.asarray(fg_alpha_img, dtype=np.uint8)])
    Image.fromarray(rgba, mode="RGBA").save(fg_out, optimize=True)
    return fg_out, bg_out
