"""BlenderProvider (core.blender): headless Workbench 3D greybox previs renderer.

Runs local Blender in background mode (`--background --factory-startup`) using
parameterized template scripts under `backend/engine/blender_templates/`.
Workbench rendering is lightweight and CPU-scheduled (`gpu_mode = "none"`) so
it does not contend with Tela/Music/TTS on the exclusive GPU lock.
"""

from __future__ import annotations

from hashlib import sha256
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any

from backend.core.errors import ApiError
from backend.engine.archived_media import media_collection
from backend.engine.contracts import (
    ExternalReceiptState,
    GpuMode,
    ProviderContext,
    ProviderOutcome,
)
from backend.engine.providers.video_postproc import run_process

_DEFAULT_TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "blender_templates"

_ASPECT_RATIOS = frozenset({"9:16", "16:9", "1:1"})
_FPS_VALUES = frozenset({16, 24, 30})
_ENV_PRESETS = frozenset({"open_ground", "corridor", "street", "room", "bridge", "stairs"})
_PROP_TYPES = frozenset({"box", "pillar", "table", "wall", "car"})
_ACTOR_COLORS = frozenset({"white", "blue", "orange", "green"})
_ACTOR_ACTIONS = frozenset({"idle", "walk", "run", "turn", "confront", "slash", "sit", "kneel"})
_FRAMINGS = frozenset({"wide", "medium", "close_up", "ots", "low_angle", "high_angle"})
_CAMERA_MOVES = frozenset({"static", "dolly_in", "dolly_out", "orbit_left", "orbit_right", "pan", "track"})
_ACTOR_ID_RE = re.compile(r"^[a-zA-Z0-9_]+$")


def _failure(code: str, message: str) -> ProviderOutcome:
    return ProviderOutcome(
        status="failed",
        outputs={},
        error_code=code,
        error_message=message,
        receipt_state=ExternalReceiptState.FAILED,
    )


def _safe_message(value: Any, limit: int = 400) -> str:
    return re.sub(r"[\0\r\n\t]+", " ", str(value or ""))[:limit]


def _is_valid_mp4(data: bytes) -> bool:
    return len(data) >= 12 and data[4:8] == b"ftyp"


def _is_valid_png(data: bytes) -> bool:
    return data.startswith(b"\x89PNG\r\n\x1a\n")


def _num(value: Any, name: str, *, min_val: float | None = None, max_val: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ApiError(400, "BLENDER_INVALID_SPEC", f"预演规格字段 {name} 必须为数字")
    val = float(value)
    if not math.isfinite(val):
        raise ApiError(400, "BLENDER_INVALID_SPEC", f"预演规格字段 {name} 必须为有限数值")
    if min_val is not None and val < min_val:
        raise ApiError(400, "BLENDER_INVALID_SPEC", f"预演规格字段 {name} 不能小于 {min_val}")
    if max_val is not None and val > max_val:
        raise ApiError(400, "BLENDER_INVALID_SPEC", f"预演规格字段 {name} 不能大于 {max_val}")
    return val


def _vec(value: Any, name: str, *, min_len: int, max_len: int) -> list[float]:
    if not isinstance(value, list) or not (min_len <= len(value) <= max_len):
        raise ApiError(400, "BLENDER_INVALID_SPEC", f"预演规格字段 {name} 必须为长度 {min_len}..{max_len} 的数值数组")
    return [_num(item, f"{name}[{idx}]") for idx, item in enumerate(value)]


def validate_previs_spec(
    raw_spec: Any,
    *,
    max_duration_seconds: float = 15.0,
    max_fps: int = 30,
) -> dict[str, Any]:
    """Validate and normalize a previs_video spec according to the v1 contract."""
    if isinstance(raw_spec, str):
        try:
            raw_spec = json.loads(raw_spec)
        except json.JSONDecodeError as err:
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"预演规格 spec 不是合法 JSON：{err.msg}") from err
    if not isinstance(raw_spec, dict):
        raise ApiError(400, "BLENDER_INVALID_SPEC", "预演规格 spec 必须为 JSON 对象")

    aspect = str(raw_spec.get("aspectRatio") or "9:16").strip()
    if aspect not in _ASPECT_RATIOS:
        raise ApiError(400, "BLENDER_INVALID_SPEC", f"不支持的画幅比例 aspectRatio：{aspect}")

    duration_limit = max(2.0, min(float(max_duration_seconds), 60.0))
    duration_sec = _num(raw_spec.get("durationSec"), "durationSec", min_val=2.0, max_val=duration_limit)

    raw_fps = raw_spec.get("fps", 24)
    if isinstance(raw_fps, bool) or not isinstance(raw_fps, int) or raw_fps not in _FPS_VALUES or raw_fps > max_fps:
        raise ApiError(400, "BLENDER_INVALID_SPEC", f"不支持的帧率 fps：{raw_fps}（允许 16/24/30 且不超过 {max_fps}）")

    env_raw = raw_spec.get("environment")
    if not isinstance(env_raw, dict):
        raise ApiError(400, "BLENDER_INVALID_SPEC", "预演规格缺少 environment 对象")
    preset = str(env_raw.get("preset") or "").strip()
    if preset not in _ENV_PRESETS:
        raise ApiError(400, "BLENDER_INVALID_SPEC", f"不支持的场景预设 environment.preset：{preset}")

    props_out: list[dict[str, Any]] = []
    props_raw = env_raw.get("props")
    if props_raw is not None:
        if not isinstance(props_raw, list) or len(props_raw) > 8:
            raise ApiError(400, "BLENDER_INVALID_SPEC", "environment.props 必须为最多 8 项的数组")
        for idx, prop in enumerate(props_raw):
            if not isinstance(prop, dict):
                raise ApiError(400, "BLENDER_INVALID_SPEC", f"environment.props[{idx}] 必须为对象")
            p_type = str(prop.get("type") or "").strip()
            if p_type not in _PROP_TYPES:
                raise ApiError(400, "BLENDER_INVALID_SPEC", f"不支持的道具类型：{p_type}")
            pos = _vec(prop.get("pos"), f"environment.props[{idx}].pos", min_len=3, max_len=3)
            item: dict[str, Any] = {
                "type": p_type,
                "pos": pos,
                "yawDeg": _num(prop.get("yawDeg", 0.0), f"environment.props[{idx}].yawDeg"),
            }
            if prop.get("size") is not None:
                size = _vec(prop.get("size"), f"environment.props[{idx}].size", min_len=3, max_len=3)
                if any(v <= 0 for v in size):
                    raise ApiError(400, "BLENDER_INVALID_SPEC", f"environment.props[{idx}].size 各轴必须大于 0")
                item["size"] = size
            props_out.append(item)

    actors_raw = raw_spec.get("actors")
    if not isinstance(actors_raw, list) or not (1 <= len(actors_raw) <= 4):
        raise ApiError(400, "BLENDER_INVALID_SPEC", "actors 必须为 1 到 4 个角色的数组")
    actors_out: list[dict[str, Any]] = []
    actor_ids: set[str] = set()
    for idx, actor in enumerate(actors_raw):
        if not isinstance(actor, dict):
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"actors[{idx}] 必须为对象")
        actor_id = str(actor.get("id") or "").strip()
        if not actor_id or not _ACTOR_ID_RE.fullmatch(actor_id):
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"actors[{idx}].id 格式无效（仅允许字母/数字/下划线）")
        if actor_id in actor_ids:
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"actors 中存在重复角色 id：{actor_id}")
        actor_ids.add(actor_id)

        label = str(actor.get("label") or "").strip()
        if not label or len(label) > 40:
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"actors[{idx}].label 不能为空且不超过 40 字")
        color = str(actor.get("color") or "white").strip()
        if color not in _ACTOR_COLORS:
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"actors[{idx}].color 不支持：{color}")
        action = str(actor.get("action") or "idle").strip()
        if action not in _ACTOR_ACTIONS:
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"actors[{idx}].action 不支持：{action}")

        start_pos = _vec(actor.get("startPos"), f"actors[{idx}].startPos", min_len=2, max_len=3)
        end_pos_raw = actor.get("endPos")
        end_pos = _vec(end_pos_raw, f"actors[{idx}].endPos", min_len=2, max_len=3) if end_pos_raw is not None else list(start_pos)
        actors_out.append(
            {
                "id": actor_id,
                "label": label,
                "color": color,
                "heightM": _num(actor.get("heightM", 1.72), f"actors[{idx}].heightM", min_val=1.0, max_val=2.3),
                "startPos": start_pos,
                "endPos": end_pos,
                "facingDeg": _num(actor.get("facingDeg", 0.0), f"actors[{idx}].facingDeg"),
                "action": action,
                "actionStartSec": _num(actor.get("actionStartSec", 0.0), f"actors[{idx}].actionStartSec", min_val=0.0, max_val=duration_sec),
            }
        )

    shots_raw = raw_spec.get("shots")
    if not isinstance(shots_raw, list) or not (1 <= len(shots_raw) <= 4):
        raise ApiError(400, "BLENDER_INVALID_SPEC", "shots 必须为 1 到 4 个镜头的数组")
    shots_out: list[dict[str, Any]] = []
    prev_end = 0.0
    for idx, shot in enumerate(shots_raw):
        if not isinstance(shot, dict):
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"shots[{idx}] 必须为对象")
        start_sec = _num(shot.get("startSec"), f"shots[{idx}].startSec", min_val=0.0, max_val=duration_sec)
        end_sec = _num(shot.get("endSec"), f"shots[{idx}].endSec", min_val=0.0, max_val=duration_sec)
        if end_sec <= start_sec:
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"shots[{idx}] endSec 必须大于 startSec")
        if abs(start_sec - prev_end) > 1e-3:
            raise ApiError(
                400,
                "BLENDER_INVALID_SPEC",
                f"shots[{idx}] 时间轴必须首尾连续衔接（期望 startSec={prev_end:g}，实际 {start_sec:g}）",
            )
        prev_end = end_sec

        framing = str(shot.get("framing") or "").strip()
        if framing not in _FRAMINGS:
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"shots[{idx}].framing 不支持：{framing}")
        move = str(shot.get("cameraMove") or "").strip()
        if move not in _CAMERA_MOVES:
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"shots[{idx}].cameraMove 不支持：{move}")
        target_id = str(shot.get("targetActorId") or "").strip()
        if target_id not in actor_ids:
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"shots[{idx}].targetActorId 未在 actors 中声明：{target_id}")
        secondary_raw = shot.get("secondaryActorId")
        secondary_id: str | None = None
        if secondary_raw not in (None, ""):
            secondary_id = str(secondary_raw).strip()
            if secondary_id not in actor_ids:
                raise ApiError(400, "BLENDER_INVALID_SPEC", f"shots[{idx}].secondaryActorId 未在 actors 中声明：{secondary_id}")
        if framing == "ots" and not secondary_id:
            raise ApiError(400, "BLENDER_INVALID_SPEC", f"shots[{idx}] 为 ots 过肩镜头时必须提供 secondaryActorId")

        shot_item: dict[str, Any] = {
            "startSec": start_sec,
            "endSec": end_sec,
            "framing": framing,
            "cameraMove": move,
            "targetActorId": target_id,
            "angleDeg": _num(shot.get("angleDeg", 0.0), f"shots[{idx}].angleDeg"),
            "lensMm": _num(shot.get("lensMm", 35.0), f"shots[{idx}].lensMm", min_val=18.0, max_val=135.0),
        }
        if secondary_id is not None:
            shot_item["secondaryActorId"] = secondary_id
        shots_out.append(shot_item)

    if abs(prev_end - duration_sec) > 1e-3:
        raise ApiError(
            400,
            "BLENDER_INVALID_SPEC",
            f"shots 末镜 endSec（{prev_end:g}）必须等于总时长 durationSec（{duration_sec:g}）",
        )

    return {
        "aspectRatio": aspect,
        "durationSec": duration_sec,
        "fps": raw_fps,
        "environment": {
            "preset": preset,
            "props": props_out,
        },
        "actors": actors_out,
        "shots": shots_out,
    }


def resolve_template_entry(settings: dict[str, Any]) -> Path:
    raw = str(settings.get("templateDir") or "").strip()
    base = Path(raw).resolve() if raw else _DEFAULT_TEMPLATE_DIR
    return base / "render_previs.py"


class BlenderProvider:
    """Headless Blender Workbench provider for `core.blender`."""

    capability_id = "core.blender"
    gpu_mode: GpuMode = "none"
    external_receipt_required = False

    def __init__(
        self,
        *,
        settings_repo: Any | None = None,
        artifacts_root: Path | None = None,
    ) -> None:
        self._settings = settings_repo
        self._artifacts_root = artifacts_root

    async def validate_config(self, config: dict[str, Any]) -> None:
        engine = config.get("renderEngine")
        if engine is not None:
            if not isinstance(engine, str) or engine.strip().upper() != "WORKBENCH":
                raise ApiError(400, "BLENDER_INVALID_CONFIG", "core.blender v1 仅支持 WORKBENCH 渲染引擎")
        gen_cs = config.get("generateContactSheet")
        if gen_cs is not None and not isinstance(gen_cs, bool):
            raise ApiError(400, "BLENDER_INVALID_CONFIG", "generateContactSheet 必须为布尔值")
        timeout = config.get("timeoutSeconds")
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, int) or not 10 <= timeout <= 180:
                raise ApiError(400, "BLENDER_INVALID_CONFIG", "timeoutSeconds 必须为 10 到 180 的整数")

    async def _settings_snapshot(self) -> dict[str, Any]:
        if self._settings is None:
            raise ApiError(503, "BLENDER_NOT_CONFIGURED", "Blender 设置仓库未装配")
        row = await self._settings.get("blender")
        if row is None or not isinstance(row.value, dict):
            raise ApiError(409, "BLENDER_NOT_CONFIGURED", "Blender 尚未配置")
        value = row.value
        if not value.get("enabled"):
            raise ApiError(409, "BLENDER_DISABLED", "Blender 未启用")
        return value

    async def _generate_contact_sheet(
        self,
        *,
        mp4_path: Path,
        out_png: Path,
        duration_sec: float,
        cancel_event: Any,
    ) -> bool:
        ffmpeg_exe = shutil.which("ffmpeg")
        if not ffmpeg_exe:
            return False
        tiles = max(1, min(16, int(math.ceil(duration_sec))))
        cols = min(4, tiles)
        rows = max(1, int(math.ceil(tiles / cols)))
        argv = [
            ffmpeg_exe,
            "-y",
            "-i",
            str(mp4_path),
            "-vf",
            f"fps=1,scale=384:-1,tile={cols}x{rows}",
            "-frames:v",
            "1",
            str(out_png),
            "-loglevel",
            "error",
        ]
        try:
            rc, _out, _err = await run_process(
                argv,
                cwd=mp4_path.parent,
                timeout_seconds=30.0,
                cancel_event=cancel_event,
            )
        except ApiError:
            return False
        if rc != 0 or not out_png.is_file():
            return False
        return _is_valid_png(out_png.read_bytes())

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        try:
            await self.validate_config(ctx.config)
            settings = await self._settings_snapshot()
            if self._artifacts_root is None:
                raise ApiError(503, "BLENDER_NOT_CONFIGURED", "Blender 归档目录未装配")

            exe_raw = str(settings.get("executablePath") or "").strip()
            if not exe_raw:
                raise ApiError(409, "BLENDER_NOT_CONFIGURED", "Blender 可执行文件路径未配置")
            exe_path = Path(exe_raw).resolve()
            if not exe_path.is_file():
                raise ApiError(409, "BLENDER_NOT_CONFIGURED", f"未找到 Blender 可执行文件：{exe_path}")

            template_entry = resolve_template_entry(settings)
            if not template_entry.is_file():
                raise ApiError(409, "BLENDER_NOT_CONFIGURED", f"未找到 Blender 模板入口脚本：{template_entry}")

            max_dur = float(settings.get("maxDurationSeconds") or 15)
            max_fps = int(settings.get("maxFps") or 30)
            spec = validate_previs_spec(
                ctx.inputs.get("spec"),
                max_duration_seconds=max_dur,
                max_fps=max_fps,
            )

            canonical_spec = json.dumps(spec, ensure_ascii=False, sort_keys=True)
            raw_slot = str(ctx.inputs.get("slot") or "").strip()
            if raw_slot:
                slot = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_slot)[:48] or "previs"
            else:
                slot = sha256(canonical_spec.encode("utf-8")).hexdigest()[:16]

            run_dir = (self._artifacts_root / str(ctx.run_id)).resolve()
            slot_dir = run_dir / "blender" / slot
            slot_dir.mkdir(parents=True, exist_ok=True)
            media_dir = run_dir / "outputs" / "media"
            media_dir.mkdir(parents=True, exist_ok=True)

            spec_file = slot_dir / "spec.json"
            spec_file.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

            timeout_seconds = float(
                ctx.config.get("timeoutSeconds")
                if ctx.config.get("timeoutSeconds") is not None
                else (settings.get("timeoutSeconds") or 90)
            )
            timeout_seconds = max(10.0, min(timeout_seconds, 180.0))

            assets_dir_raw = str(settings.get("assetsDir") or "").strip()

            with tempfile.TemporaryDirectory(prefix="blender-previs-", dir=str(slot_dir)) as scratch_str:
                scratch = Path(scratch_str)
                argv: list[str] = [
                    str(exe_path),
                    "--background",
                    "--factory-startup",
                    "--python-exit-code",
                    "1",
                    "--python",
                    str(template_entry),
                    "--",
                    "--spec",
                    str(spec_file),
                    "--out-dir",
                    str(scratch),
                ]
                if assets_dir_raw:
                    argv.extend(["--assets-dir", str(Path(assets_dir_raw).resolve())])

                try:
                    returncode, _stdout, stderr = await run_process(
                        argv,
                        cwd=template_entry.parent,
                        timeout_seconds=timeout_seconds,
                        cancel_event=ctx.cancel_event,
                    )
                except ApiError as err:
                    if err.code == "RUN_CANCELLED":
                        return _failure("RUN_CANCELLED", "Blender 预演渲染任务已取消")
                    if err.code == "VIDEO_POSTPROC_PROCESS_TIMEOUT":
                        return _failure("BLENDER_RENDER_TIMEOUT", "Blender 预演渲染执行超时")
                    return _failure(str(err.code), _safe_message(err.message))

                if returncode != 0:
                    detail = _safe_message(stderr.decode("utf-8", "replace").strip())
                    return _failure(
                        "BLENDER_PROCESS_FAILED",
                        f"Blender 渲染失败（exit {returncode}）{f'：{detail}' if detail else ''}",
                    )

                mp4_src = scratch / "previs.mp4"
                if not mp4_src.is_file():
                    raise ApiError(502, "BLENDER_PROCESS_FAILED", "Blender 未在预期路径生成 previs.mp4")
                if not _is_valid_mp4(mp4_src.read_bytes()):
                    raise ApiError(502, "BLENDER_PROCESS_FAILED", "Blender 输出不是有效的 MP4 视频")

                video_filename = f"previs_{slot}.mp4"
                video_final = media_dir / video_filename
                shutil.copy2(mp4_src, video_final)

                keyframe_filenames: list[str] = []
                kf_dir = scratch / "keyframes"
                if kf_dir.is_dir():
                    for kf_src in sorted(kf_dir.glob("*.png")):
                        if _is_valid_png(kf_src.read_bytes()):
                            kf_name = f"previs_{slot}_{kf_src.name}"
                            shutil.copy2(kf_src, media_dir / kf_name)
                            keyframe_filenames.append(kf_name)

                contact_sheet_filenames: list[str] = []
                gen_cs = ctx.config.get("generateContactSheet", True)
                if gen_cs:
                    cs_name = f"previs_{slot}_contact_sheet.png"
                    cs_final = media_dir / cs_name
                    ok = await self._generate_contact_sheet(
                        mp4_path=video_final,
                        out_png=cs_final,
                        duration_sec=float(spec["durationSec"]),
                        cancel_event=ctx.cancel_event,
                    )
                    if ok:
                        contact_sheet_filenames.append(cs_name)

                meta_src = scratch / "meta.json"
                meta: dict[str, Any] = {}
                if meta_src.is_file():
                    try:
                        meta = json.loads(meta_src.read_text(encoding="utf-8"))
                    except json.JSONDecodeError:
                        meta = {}
                    shutil.copy2(meta_src, slot_dir / "meta.json")

            reference_mapping = str(meta.get("referenceMapping") or "")
            outputs: dict[str, Any] = {
                "video": media_collection("video", [video_filename], ctx.run_id),
                "contactSheet": media_collection("image", contact_sheet_filenames, ctx.run_id),
                "keyframes": media_collection("image", keyframe_filenames, ctx.run_id),
                "referenceMapping": reference_mapping,
                "meta": meta,
            }
            return ProviderOutcome(status="completed", outputs=outputs)
        except ApiError as err:
            return _failure(str(err.code), _safe_message(err.message))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _failure("BLENDER_PROCESS_FAILED", _safe_message(err))
