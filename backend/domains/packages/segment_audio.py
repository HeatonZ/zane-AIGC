"""Host-owned complete dialogue tracks; tickets and receipts are never client attestations."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
import json
import math
import re
from pathlib import Path
import shutil
from typing import Any
from uuid import uuid4

from backend.core.errors import ApiError
from backend.engine.providers.video_postproc import run_process
from backend.engine.tela_foundation import read_tela_artifact_meta

_MIN_SEGMENT_DURATION_SEC = 1.0
_MIN_CLIP_DURATION_TOLERANCE_SEC = 0.05


@asynccontextmanager
async def execution_cancel(execution):
    event = asyncio.Event()
    async def watch():
        while True:
            if execution.is_cancel_requested and execution.is_cancel_requested():
                event.set()
                return
            await asyncio.sleep(0.05)
    if execution.is_cancel_requested and execution.is_cancel_requested():
        raise ApiError(409, "RUN_CANCELLED", "本次音轨处理已取消")
    task = asyncio.create_task(watch())
    try:
        yield event
        if event.is_set() or (execution.is_cancel_requested and execution.is_cancel_requested()):
            raise ApiError(409, "RUN_CANCELLED", "本次音轨处理已取消")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _process(args, work, cancel):
    code, _stdout, stderr = await run_process(args, cwd=work, timeout_seconds=1200, cancel_event=cancel)
    if code:
        raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"音轨处理失败：{stderr.decode('utf-8', 'replace')[-300:]}")
    if cancel.is_set():
        raise ApiError(409, "RUN_CANCELLED", "本次音轨处理已取消")


async def _probe(host, path, cancel):
    code, stdout, _stderr = await run_process([await host._ffprobe_path(), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        cwd=path.parent, timeout_seconds=30, cancel_event=cancel)
    try:
        info = json.loads(stdout) if code == 0 else {}
        streams = info.get("streams", [])
        video = next((s for s in streams if s.get("codec_type") == "video"), None)
        duration = float((video or {}).get("duration") or info.get("format", {}).get("duration") or 0)
    except (ValueError, TypeError):
        raise ApiError(502, "MEDIA_PROBE_FAILED", "无法确认媒体实际时长") from None
    if not math.isfinite(duration) or duration <= 0:
        raise ApiError(502, "MEDIA_PROBE_FAILED", "无法确认媒体实际时长")
    return duration, sum(s.get("codec_type") == "audio" for s in streams), video


_SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9]+(?:\.[0-9]+)?)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9]+(?:\.[0-9]+)?)")
_MEAN_VOL_RE = re.compile(r"mean_volume:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*dB")
_MAX_VOL_RE = re.compile(r"max_volume:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*dB")
_SUB_PUNCT_RE = re.compile(r"[\s，。！？；：、“”‘’\"'（）()—…·.,!?;:\[\]【】]")


async def detect_speech_end(
    ffmpeg: str,
    path: Path,
    duration: float,
    cancel: asyncio.Event | None = None,
    *,
    noise_db: float = -38.0,
    min_silence_sec: float = 0.12,
) -> float:
    """Detect the end of active speech before trailing silence using FFmpeg silencedetect."""
    safe_dur = float(duration or 0.0)
    if not math.isfinite(safe_dur) or safe_dur <= 0:
        return 0.0
    event = cancel if cancel is not None else asyncio.Event()
    try:
        code, _stdout, stderr = await run_process(
            [
                ffmpeg, "-nostdin", "-hide_banner", "-i", str(path),
                "-af", f"silencedetect=noise={noise_db:.1f}dB:d={min_silence_sec:.2f}",
                "-f", "null", "-",
            ],
            cwd=path.parent,
            timeout_seconds=30,
            cancel_event=event,
        )
        if code != 0:
            return round(safe_dur, 3)
        text = stderr.decode("utf-8", "replace")
        starts = [float(m.group(1)) for m in _SILENCE_START_RE.finditer(text)]
        ends = [float(m.group(1)) for m in _SILENCE_END_RE.finditer(text)]
        if not starts:
            return round(safe_dur, 3)
        last_start = starts[-1]
        last_end = ends[-1] if len(ends) >= len(starts) else None
        if (last_end is None or last_end >= safe_dur - 0.08) and 0.05 < last_start < safe_dur:
            return round(last_start, 3)
    except Exception:
        return round(safe_dur, 3)
    return round(safe_dur, 3)


async def detect_speech_intervals(
    ffmpeg: str,
    path: Path,
    duration: float,
    cancel: asyncio.Event | None = None,
    *,
    trim_start: float | None = None,
    trim_end: float | None = None,
    noise_db: float = -28.0,
    min_silence_sec: float = 0.30,
    min_island_sec: float = 0.18,
    highpass_hz: int = 220,
    lowpass_hz: int = 3400,
) -> list[tuple[float, float]]:
    """Detect vocal-band non-silent intervals relative to the trimmed clip start."""
    raw_dur = float(duration or 0.0)
    if not math.isfinite(raw_dur) or raw_dur <= 0:
        return []
    t_start = max(0.0, float(trim_start)) if trim_start is not None else 0.0
    t_end = min(raw_dur, float(trim_end)) if trim_end is not None else raw_dur
    safe_dur = t_end - t_start
    if not math.isfinite(safe_dur) or safe_dur <= 0:
        return []
    event = cancel if cancel is not None else asyncio.Event()
    af_parts: list[str] = []
    if t_start > 0.0 or (trim_end is not None and t_end < raw_dur - 1e-3):
        af_parts.append(f"atrim=start={t_start:.3f}:end={t_end:.3f},asetpts=PTS-STARTPTS")
    af_parts.extend([
        f"highpass=f={int(highpass_hz)}",
        f"lowpass=f={int(lowpass_hz)}",
        f"silencedetect=noise={noise_db:.1f}dB:d={min_silence_sec:.2f}",
    ])
    try:
        code, _stdout, stderr = await run_process(
            [ffmpeg, "-nostdin", "-hide_banner", "-i", str(path), "-af", ",".join(af_parts), "-f", "null", "-"],
            cwd=path.parent,
            timeout_seconds=30,
            cancel_event=event,
        )
        if code != 0:
            return []
        text = stderr.decode("utf-8", "replace")
        starts = [float(m.group(1)) for m in _SILENCE_START_RE.finditer(text)]
        ends = [float(m.group(1)) for m in _SILENCE_END_RE.finditer(text)]
        if not starts:
            return [(0.0, round(safe_dur, 3))] if safe_dur >= min_island_sec else []
        intervals: list[tuple[float, float]] = []
        pos = 0.0
        for s_idx, s_start in enumerate(starts):
            s_end = ends[s_idx] if s_idx < len(ends) else safe_dur
            s_start = max(0.0, min(safe_dur, s_start))
            s_end = max(s_start, min(safe_dur, s_end))
            if s_start - pos >= min_island_sec:
                intervals.append((round(pos, 3), round(s_start, 3)))
            pos = max(pos, s_end)
        if safe_dur - pos >= min_island_sec:
            intervals.append((round(pos, 3), round(safe_dur, 3)))
        return intervals
    except Exception:
        return []


async def detect_clip_volume(
    ffmpeg: str,
    path: Path,
    cancel: asyncio.Event | None = None,
) -> dict[str, float] | None:
    """Measure clip mean_volume and max_volume (dBFS) via FFmpeg volumedetect."""
    event = cancel if cancel is not None else asyncio.Event()
    try:
        code, _stdout, stderr = await run_process(
            [ffmpeg, "-nostdin", "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
            cwd=path.parent,
            timeout_seconds=30,
            cancel_event=event,
        )
        if code != 0:
            return None
        text = stderr.decode("utf-8", "replace")
        mean_m = _MEAN_VOL_RE.search(text)
        max_m = _MAX_VOL_RE.search(text)
        if not mean_m or not max_m:
            return None
        mean_db = float(mean_m.group(1))
        max_db = float(max_m.group(1))
        if not (math.isfinite(mean_db) and math.isfinite(max_db)):
            return None
        return {"mean_db": mean_db, "max_db": max_db}
    except Exception:
        return None


_SUB_LATIN_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?")
_SUB_HAN_RE = re.compile(r"[一-鿿]")


def _subtitle_char_weight(item: dict[str, Any]) -> int:
    """Subtitle duration weight: Han counts per character (legacy), Latin per word (base + length)."""
    raw = str(item.get("text") or "")
    han_count = len(_SUB_HAN_RE.findall(raw))
    latin_words = _SUB_LATIN_WORD_RE.findall(raw)
    if not latin_words:
        # Pure CJK / non-Latin keeps legacy punctuation-stripped character count.
        text = _SUB_PUNCT_RE.sub("", raw)
        return max(1, len(text))
    word_units = sum(4.0 + 0.6 * len(w) for w in latin_words)
    total = han_count + word_units
    return max(1, int(round(total)))


def _partition_islands_for_items(
    islands: list[tuple[float, float]],
    weights: list[int],
    *,
    trim_edge_foley: bool = False,
) -> list[tuple[float, float]]:
    """Partition ordered acoustic islands across contiguous subtitle items proportionally by weight."""
    n = len(weights)
    if n <= 0:
        return []
    work_islands = list(islands)
    if trim_edge_foley:
        while (
            len(work_islands) > n
            and (work_islands[0][1] - work_islands[0][0]) < 0.35
            and (work_islands[1][0] - work_islands[0][1]) >= 0.50
        ):
            work_islands.pop(0)
    m = len(work_islands)
    if m == 0:
        return []
    if n == 1:
        end_idx = m
        if trim_edge_foley:
            min_keep = max(0.75, 0.13 * weights[-1])
            while (
                end_idx > 1
                and (work_islands[end_idx - 1][0] - work_islands[end_idx - 2][1]) >= 0.90
                and sum(b - a for a, b in work_islands[:end_idx - 1]) >= min_keep
            ):
                end_idx -= 1
        return [(work_islands[0][0], work_islands[end_idx - 1][1])]
    total_w = float(sum(weights) or n)
    if m < n:
        env_start = work_islands[0][0]
        env_end = work_islands[-1][1]
        env_dur = max(0.2 * n, env_end - env_start)
        cursor = env_start
        out: list[tuple[float, float]] = []
        for idx, w in enumerate(weights):
            seg_dur = env_dur * (float(w) / total_w)
            st = cursor
            en = env_end if idx == n - 1 else min(env_end, cursor + seg_dur)
            out.append((st, max(st + 0.1, en)))
            cursor = en
        return out
    durs = [max(0.05, b - a) for a, b in work_islands]
    prefix_dur = [0.0]
    for d in durs:
        prefix_dur.append(prefix_dur[-1] + d)
    total_dur = prefix_dur[-1]
    targets = [total_dur * (float(w) / total_w) for w in weights]
    inf = float("inf")
    dp = [[inf] * (m + 1) for _ in range(n + 1)]
    back = [[0] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = 0.0
    for i in range(1, n + 1):
        tgt = targets[i - 1]
        for j in range(i, m - (n - i) + 1):
            for k in range(i - 1, j):
                group_dur = prefix_dur[j] - prefix_dur[k]
                cost = dp[i - 1][k] + (group_dur - tgt) ** 2
                if cost < dp[i][j]:
                    dp[i][j] = cost
                    back[i][j] = k
    bounds: list[tuple[int, int]] = []
    j = m
    for i in range(n, 0, -1):
        k = back[i][j]
        bounds.append((k, j))
        j = k
    bounds.reverse()
    if trim_edge_foley and bounds:
        last_k, last_j = bounds[-1]
        min_keep = max(0.75, 0.13 * weights[-1])
        while (
            (last_j - last_k) > 1
            and (work_islands[last_j - 1][0] - work_islands[last_j - 2][1]) >= 0.90
            and sum(b - a for a, b in work_islands[last_k:last_j - 1]) >= min_keep
        ):
            last_j -= 1
        bounds[-1] = (last_k, last_j)
    return [(work_islands[k][0], work_islands[j - 1][1]) for k, j in bounds]


def align_subtitle_slots(
    clip_start: float,
    clip_end: float,
    items: list[dict[str, Any]],
    speech_islands: list[tuple[float, float]] | None = None,
    *,
    lead_in_sec: float = 0.0,
) -> list[tuple[float, float]]:
    """Align subtitle cue spans to acoustic vocal-band islands and optional beat hint windows.

    Case 1: When items carry beat-window hints (`hintStartSec` / `hintEndSec`, relative to trimmed
    clip start), snap each hint group to overlapping speech islands (ignoring isolated <0.30s Foley
    clicks when real speech exists) so silent trailing/leading shots never keep lingering captions.
    Case 2: Without hints, partition detected acoustic islands across items by character weight.
    Case 3: Fallback to even split when no usable acoustic islands are available.
    """
    n = len(items)
    if n == 0:
        return []
    c_start = float(clip_start)
    c_end = max(c_start + 0.15, float(clip_end))
    clip_dur = c_end - c_start
    eff_lead = max(0.0, min(1.5, float(lead_in_sec or 0.0)))
    eff_start = min(c_end - 0.1, c_start + eff_lead) if eff_lead > 0 else c_start
    eff_offset = max(0.0, eff_start - c_start)
    usable_end = max(eff_start + 0.1, c_end - 0.05)

    clean_islands: list[tuple[float, float]] = []
    for raw_a, raw_b in (speech_islands or []):
        a = max(eff_offset, min(clip_dur, float(raw_a)))
        b = max(eff_offset, min(clip_dur, float(raw_b)))
        if b - a >= 0.12:
            clean_islands.append((a, b))
    clean_islands.sort()

    def _even_split() -> list[tuple[float, float]]:
        if n == 1:
            return [(round(eff_start, 3), round(usable_end, 3))]
        span = max(0.2, c_end - eff_start)
        slot = span / n
        return [
            (round(eff_start + idx * slot, 3), round(max(eff_start + idx * slot + 0.1, eff_start + (idx + 1) * slot - 0.05), 3))
            for idx in range(n)
        ]

    has_any_hint = any(
        isinstance(it.get("hintStartSec"), (int, float)) and isinstance(it.get("hintEndSec"), (int, float))
        and math.isfinite(float(it["hintStartSec"])) and math.isfinite(float(it["hintEndSec"]))
        and float(it["hintEndSec"]) > float(it["hintStartSec"]) + 0.05
        for it in items
    )
    weights = [_subtitle_char_weight(it) for it in items]

    raw_slots: list[tuple[float, float]]
    if has_any_hint:
        raw_slots = [(eff_start, usable_end)] * n
        i = 0
        while i < n:
            it = items[i]
            hs = it.get("hintStartSec")
            he = it.get("hintEndSec")
            valid_hint = (
                isinstance(hs, (int, float)) and isinstance(he, (int, float))
                and math.isfinite(float(hs)) and math.isfinite(float(he))
                and float(he) > float(hs) + 0.05
            )
            if not valid_hint:
                slot = (c_end - eff_start) / n
                raw_slots[i] = (eff_start + i * slot, max(eff_start + i * slot + 0.1, eff_start + (i + 1) * slot - 0.05))
                i += 1
                continue
            h0 = max(eff_offset, min(clip_dur, float(hs)))
            h1 = max(h0 + 0.1, min(clip_dur, float(he)))
            j = i + 1
            while j < n:
                nxt = items[j]
                if (
                    isinstance(nxt.get("hintStartSec"), (int, float))
                    and isinstance(nxt.get("hintEndSec"), (int, float))
                    and abs(float(nxt["hintStartSec"]) - float(hs)) <= 0.05
                    and abs(float(nxt["hintEndSec"]) - float(he)) <= 0.05
                ):
                    j += 1
                else:
                    break
            matched: list[tuple[float, float]] = []
            for a, b in clean_islands:
                overlap = min(b, h1) - max(a, h0)
                if overlap >= 0.08:
                    matched.append((max(a, h0), min(b, h1)))
            non_click = [(a, b) for a, b in matched if (b - a) >= 0.30]
            if non_click:
                matched = non_click
            if matched:
                rel_slots = _partition_islands_for_items(matched, weights[i:j])
                for offset, (ra, rb) in enumerate(rel_slots):
                    raw_slots[i + offset] = (c_start + ra, c_start + rb)
            else:
                group_w = weights[i:j]
                total_gw = float(sum(group_w) or (j - i))
                cur = c_start + h0
                win_dur = max(0.1 * (j - i), h1 - h0)
                for offset, gw in enumerate(group_w):
                    seg_dur = win_dur * (float(gw) / total_gw)
                    en = (c_start + h1) if offset == (j - i - 1) else cur + seg_dur - 0.02
                    raw_slots[i + offset] = (cur, max(cur + 0.1, en))
                    cur += seg_dur
            i = j
    elif clean_islands:
        rel_slots = _partition_islands_for_items(clean_islands, weights, trim_edge_foley=True)
        raw_slots = [(c_start + ra, c_start + rb) for ra, rb in rel_slots]
    else:
        raw_slots = _even_split()

    hard_end = max(eff_start + 0.1, c_end - 0.03)
    out: list[list[float]] = []
    for idx, (st, en) in enumerate(raw_slots):
        s = max(eff_start, min(hard_end - 0.1, float(st)))
        e = max(s + 0.1, min(hard_end, float(en)))
        if idx > 0 and s < out[idx - 1][1] + 0.02:
            mid = (out[idx - 1][1] + s) * 0.5
            if mid - out[idx - 1][0] >= 0.12 and e - mid >= 0.12:
                out[idx - 1][1] = round(mid - 0.01, 3)
                s = round(mid + 0.01, 3)
            else:
                s = min(hard_end - 0.1, out[idx - 1][1] + 0.02)
                e = max(s + 0.1, min(hard_end, e))
        out.append([round(s, 3), round(max(s + 0.1, e), 3)])
    return [(pair[0], pair[1]) for pair in out]


async def audio_source_info(host, source, path, execution, *, purpose):
    claim = source.get("source") if isinstance(source, dict) else None
    match = re.fullmatch(r"/api/(?:v1/(?:self/)?|workflows/)runs/([^/]+)/media/([^/?#]+)", source) if isinstance(source, str) else None
    receipt = {}
    if match:
        run = await host._source_run(match[1], execution)
        original = host._archive_file(source, run.runId, "audio")
        try:
            receipt = json.loads(original.with_suffix(original.suffix + ".audio-source.json").read_text(encoding="utf-8")) if original else {}
        except (OSError, ValueError):
            receipt = {}
        providers = {s.get("capabilityId") for s in (run.workflow or {}).get("steps", [])}
        if purpose == "bgm" and "core.tela" in providers:
            raise ApiError(400, "BGM_NATIVE_AUDIO_FORBIDDEN", "BGM不能来自H3原生音轨")
    digest = sha256(path.read_bytes()).hexdigest()
    if receipt.get("provider") == "core.music" and receipt.get("sha256") == digest and receipt.get("model"):
        return {"source": "audio.cpp", "provider": "core.music", "model": receipt["model"], "sha256": digest,
            "runId": receipt.get("runId"), "stepId": receipt.get("stepId")}
    if claim == "audio.cpp":
        raise ApiError(400, "AUDIO_SOURCE_UNVERIFIED", "client source=audio.cpp不是后端来源认证")
    if purpose == "bgm" and receipt.get("provider"):
        raise ApiError(400, "AUDIO_SOURCE_UNVERIFIED", "自动BGM只能来自core.music/audio.cpp")
    known_user = isinstance(source, dict) and isinstance(source.get("assetId"), str)
    known_user = known_user or (isinstance(source, str) and re.match(r"/api/v1/(?:self/)?assets/", source) is not None)
    return {"source": "user_supplied" if known_user else "unknown", "sha256": digest}


def check_execution_cancel(execution, cancel: asyncio.Event) -> None:
    requested = getattr(execution, "is_cancel_requested", None)
    if cancel.is_set() or (requested and requested()):
        cancel.set()
        raise ApiError(409, "RUN_CANCELLED", "本次音轨处理已取消")


class _AttemptUploads:
    """Only host-created uploads in this attempt can be rolled back; no shared mutable state."""
    def __init__(self, host, execution, cancel, token: str | None = None):
        self.host, self.execution, self.cancel = host, execution, cancel
        self.token = token or uuid4().hex
        self.uploads: list[dict[str, Any]] = []
        self.ticket: str | None = None

    def _record(self, saved, digest):
        self.uploads.append({"ref": saved.reference, "sha256": digest, "attempt": self.token})
        return saved

    async def upload_asset(self, **kwargs):
        check_execution_cancel(self.execution, self.cancel)
        kwargs["package_attempt"] = {"packageRunId": self.execution.package_run_id, "token": self.token}
        digest = sha256(kwargs["raw_bytes"]).hexdigest()
        # A cancelled await must still learn whether the DB accepted the new asset.
        # Shield this one upload, then roll it back; never cancel another attempt.
        pending = asyncio.create_task(self.host._assets.upload_asset(**kwargs))
        try:
            saved = await asyncio.shield(pending)
        except asyncio.CancelledError:
            self._record(await pending, digest)
            raise
        self._record(saved, digest)
        check_execution_cancel(self.execution, self.cancel)
        return saved

    async def upload_path(self, path, name, kind):
        saved = await self.upload_asset(raw_bytes=path.read_bytes(), raw_filename_header=path.name, asset_id=None,
            name=name, kind=kind, project=self.execution.package_id, owner_user_id=self.execution.owner_user_id,
            expected_revision=None, enforce_quota=False)
        return saved.reference

    async def rollback(self):
        failures = []
        for item in reversed(self.uploads):
            try:
                await self.host._assets.discard_package_upload(item["ref"]["assetId"],
                    package_run_id=self.execution.package_run_id, owner_user_id=self.execution.owner_user_id,
                    project=self.execution.package_id, expected_sha256=item["sha256"], attempt=item["attempt"])
            except Exception as error:
                failures.append(error)
        if failures:
            raise ApiError(500, "PACKAGE_AUDIO_CLEANUP_FAILED", "本次上传回收失败，票据保留供核查") from failures[0]
        if self.ticket:
            for suffix in (".json", ".wav"):
                self.host._export_path(self.execution.package_run_id, f"audio-{self.ticket}{suffix}").unlink(missing_ok=True)


def audio_ticket_path(host, package_run_id: str, ticket: str) -> Path:
    if not isinstance(ticket, str) or not re.fullmatch(r"[0-9a-f]{32}", ticket):
        raise ApiError(400, "INVALID_EXPORT_PLAN", "本段音轨票据无效")
    return host._export_path(package_run_id, f"audio-{ticket}.json")


def read_audio_ticket(host, execution, ticket: str) -> dict[str, Any]:
    path = audio_ticket_path(host, execution.package_run_id, ticket)
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ApiError(404, "OBJECT_NOT_FOUND", "本段音轨票据不存在") from None
    if receipt.get("packageRunId") != execution.package_run_id or receipt.get("ownerUserId") != execution.owner_user_id:
        raise ApiError(404, "OBJECT_NOT_FOUND", "本段音轨票据不存在")
    return receipt


async def verify_mixed_clip(host, execution, ticket: Any, path: Path, audio_count: int) -> dict[str, Any]:
    if not isinstance(ticket, dict):
        raise ApiError(400, "AUDIO_TICKET_MISSING", "mixed 段需要后端票据")
    package_run_id, token = ticket.get("packageRunId"), ticket.get("ticket")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ApiError(400, "AUDIO_TICKET_MISSING", "mixed 段票据无效")
    parent = await host._packages.get_package_run(package_run_id)
    if parent is None or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id:
        raise ApiError(404, "OBJECT_NOT_FOUND", "mixed 段来源运行不存在")
    try:
        receipt = json.loads(host._export_path(package_run_id, f"audio-{token}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ApiError(404, "OBJECT_NOT_FOUND", "mixed 段票据不存在") from None
    if (receipt.get("packageRunId") != package_run_id or receipt.get("ownerUserId") != execution.owner_user_id
            or receipt.get("dialogueFingerprint") != ticket.get("dialogueFingerprint")
            or receipt.get("mixedSha256") != sha256(path.read_bytes()).hexdigest()):
        raise ApiError(400, "AUDIO_SOURCE_UNVERIFIED", "mixed 段指纹或字节不匹配后端回执")
    if receipt.get("rawAudioStreamCount") != 0 or receipt.get("mixedAudioStreamCount") != audio_count:
        raise ApiError(400, "AUDIO_SOURCE_UNVERIFIED", "mixed 段音轨数不匹配后端回执")
    return receipt


async def export_segment_audio(host, plan: dict[str, Any], execution) -> dict[str, Any]:
    parent = await host._packages.get_package_run(execution.package_run_id)
    if parent is None or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id:
        raise ApiError(404, "OBJECT_NOT_FOUND", "本段场景包运行不存在")
    if plan.get("phase") in ("mix", "cleanup"):
        ticket = plan.get("ticket")
        audio_ticket_path(host, execution.package_run_id, ticket)
        lock = host._audio_ticket_locks.setdefault((execution.package_run_id, ticket), asyncio.Lock())
        async with lock:
            return await _execute_audio_export(host, plan, execution)
    return await _execute_audio_export(host, plan, execution)


async def _execute_audio_export(host, plan, execution):
    if plan.get("phase") == "cleanup":
        # Cleanup is allowed after cancellation, but only for an uncommitted owner-scoped ticket.
        return await _cleanup(host, plan, execution)
    async with execution_cancel(execution) as cancel:
        work = host._export_path(execution.package_run_id, f".segment-{uuid4().hex}")
        work.mkdir(parents=True, exist_ok=False)
        attempt = _AttemptUploads(host, execution, cancel)
        try:
            if plan.get("phase") == "probe":
                return await _probe_tracks(host, plan, execution, work, cancel)
            if plan.get("phase") == "prepare":
                return await _prepare(host, plan, execution, work, cancel, attempt)
            if plan.get("phase") == "mix":
                receipt = read_audio_ticket(host, execution, plan.get("ticket"))
                if receipt.get("mixedSha256") or receipt.get("mixedRef"):
                    raise ApiError(409, "AUDIO_TICKET_COMMITTED", "该音轨票据已完成混音，禁止重复混音")
                attempt.ticket = receipt["ticket"]
                attempt.uploads.extend(receipt.get("attemptUploads") or [])
                return await _mix(host, plan, execution, work, cancel, attempt)
            raise ApiError(400, "INVALID_EXPORT_PLAN", "segment-audio phase 仅支持 prepare/mix/cleanup/probe")
        except BaseException:
            await attempt.rollback()
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)


async def _prepare_sfx(host, plan, execution, work, cancel, target):
    tracks = plan.get("sfxTracks", [])
    if not isinstance(tracks, list) or len(tracks) > 100:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "用户 SFX 需要数组，最多100条")
    if plan.get("generateSfx") is True or any(isinstance(t, dict) and
            (t.get("generate") is True or (not t.get("audio") and (t.get("prompt") or t.get("text")))) for t in tracks):
        raise ApiError(400, "AUTO_SFX_UNSUPPORTED", "没有独立SFX provider，仅支持用户提供音效")
    sources, paths = [], []
    for idx, item in enumerate(tracks):
        if not isinstance(item, dict) or not item.get("audio"):
            raise ApiError(400, "INVALID_EXPORT_PLAN", "每条用户 SFX 需要明确音频素材")
        if item.get("source") == "audio.cpp":
            raise ApiError(400, "AUDIO_SOURCE_UNVERIFIED", "client source=audio.cpp不是后端来源认证")
        start, volume = item.get("startSec", 0), item.get("volume", .85)
        if (type(start) not in (int, float) or not math.isfinite(start) or not 0 <= start < target
                or type(volume) not in (int, float) or not math.isfinite(volume) or not 0 <= volume <= 2):
            raise ApiError(400, "INVALID_EXPORT_PLAN", "用户 SFX 起点/音量无效")
        path = await host._materialize_story_media(item["audio"], "audio", execution, work, f"sfx-{idx}")
        duration, count, _ = await _probe(host, path, cancel)
        if count != 1 or start + duration > target + 1 / 48000:
            raise ApiError(400, "SFX_AUDIO_TOO_LONG", "完整用户 SFX 必须位于本段真实时间轴内，禁止截断")
        source = await audio_source_info(host, item["audio"], path, execution, purpose="sfx")
        sources.append({**source, "audio": item["audio"], "startSec": start, "volume": volume, "durationSec": duration})
        paths.append(path)
    return sources, paths


async def _verify_dialogue_tracks(
    host, tracks: list[Any], execution, work: Path, cancel: asyncio.Event
) -> tuple[list[Path], list[dict[str, Any]]]:
    paths, sources = [], []
    for idx, item in enumerate(tracks):
        if not isinstance(item, dict) or not isinstance(item.get("line"), str) or not item["line"].strip():
            raise ApiError(400, "INVALID_EXPORT_PLAN", "对白音轨缺少完整台词")
        source = item.get("audio")
        # Only backend-archived audio.cpp output, never owner asset with a source= claim.
        content, suffix = await host._export_source(source, "audio", execution)
        run = await host._source_run(item.get("runId"), execution)
        original = host._archive_file(source, run.runId, "audio")
        receipt_path = original.with_suffix(original.suffix + ".audio-source.json") if original else None
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path else {}
        except (OSError, ValueError):
            receipt = {}
        digest = sha256(content).hexdigest()
        if (receipt.get("provider") != "core.audiocpp_tts" or receipt.get("runId") != run.runId
                or receipt.get("sha256") != digest or not receipt.get("model")
                or receipt.get("textSha256") != sha256(item["line"].encode("utf-8")).hexdigest()):
            raise ApiError(400, "AUDIO_SOURCE_UNVERIFIED", "对白必须有后端 audio.cpp 真实来源与文本回执")
        path = work / f"voice-{idx}{suffix}"
        path.write_bytes(content)
        duration, count, _ = await _probe(host, path, cancel)
        if count != 1:
            raise ApiError(400, "AUDIO_SOURCE_UNVERIFIED", "对白必须有一条完整音轨")
        paths.append(path)
        sources.append({
            **receipt,
            "durationSec": duration,
            "speaker": str(item.get("speaker") or ""),
            "line": item["line"],
            "audio": source,
            "runId": run.runId,
            "sha256": digest,
            "model": receipt["model"],
            "lineFingerprint": sha256(json.dumps([item.get("speaker", ""), item["line"]], ensure_ascii=False).encode()).hexdigest(),
        })
    return paths, sources


async def _probe_tracks(host, plan, execution, work, cancel) -> dict[str, Any]:
    tracks = plan.get("tracks")
    if not isinstance(tracks, list) or not 1 <= len(tracks) <= 100:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "待测时长音轨需要非空数组，最多100条")
    gap = plan.get("trackGapSec", 0)
    if type(gap) not in (int, float) or not math.isfinite(gap) or not 0 <= gap <= 2:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "trackGapSec 必须为 0–2 秒")
    _paths, sources = await _verify_dialogue_tracks(host, tracks, execution, work, cancel)
    ffmpeg = await host._ffmpeg_path()
    for path, source in zip(_paths, sources, strict=True):
        source["speechEndSec"] = await detect_speech_end(ffmpeg, path, float(source["durationSec"]), cancel)
    total = sum(s["durationSec"] for s in sources) + gap * max(0, len(sources) - 1)
    prev_total = sum(s["durationSec"] for s in sources[:-1]) + gap * max(0, len(sources) - 1)
    total_speech_end = min(total, prev_total + float(sources[-1]["speechEndSec"])) if sources else 0.0
    return {
        "tracks": sources,
        "totalDurationSec": round(total, 6),
        "totalSpeechEndSec": round(total_speech_end, 6),
        "trackGapSec": gap,
        "count": len(sources),
    }


async def _prepare(host, plan, execution, work, cancel, attempt):
    target = plan.get("targetDurationSec")
    if type(target) not in (int, float) or not math.isfinite(target) or not _MIN_SEGMENT_DURATION_SEC <= target <= 120:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "音轨目标需要真实帧格预期时长 1–120s")
    policy = plan.get("longAudioPolicy", "reject")
    if policy not in ("reject", "atempo"):
        raise ApiError(400, "INVALID_EXPORT_PLAN", "长对白只支持 reject 或显式 atempo")
    tracks = plan.get("tracks")
    if not isinstance(tracks, list) or len(tracks) > 100:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "完整台词音轨需要数组，最多100条")
    gap = plan.get("trackGapSec", 0)
    lead_in = plan.get("leadInSec", 0)
    gain_db = plan.get("trackGainDb", 0)
    if type(gap) not in (int, float) or not math.isfinite(gap) or not 0 <= gap <= 2:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "trackGapSec 必须为 0–2 秒")
    if type(lead_in) not in (int, float) or not math.isfinite(lead_in) or not 0 <= lead_in <= 1.5:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "leadInSec 必须为 0–1.5 秒")
    if type(gain_db) not in (int, float) or not math.isfinite(gain_db) or not -24 <= gain_db <= 6:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "trackGainDb 必须为 -24–6 dB")
    sfx_sources, sfx_paths = await _prepare_sfx(host, plan, execution, work, cancel, target)
    paths, sources = await _verify_dialogue_tracks(host, tracks, execution, work, cancel)
    raw_before = sum(s["durationSec"] for s in sources) + gap * max(0, len(sources) - 1)
    if paths and float(lead_in) > 0:
        if raw_before + float(lead_in) > target and raw_before <= target and policy != "atempo":
            effective_lead_in = max(0.0, round(target - raw_before - 0.02, 3))
        else:
            effective_lead_in = float(lead_in)
    else:
        effective_lead_in = 0.0
    before = effective_lead_in + raw_before
    if before > target and policy != "atempo":
        raise ApiError(400, "DIALOGUE_AUDIO_TOO_LONG", f"完整对白 {before:.6f}s 超过帧格片长 {target:.6f}s，H3 尚未调用")
    factor = before / (target - 0.05) if before > target else 1.0
    if factor > 8:
        raise ApiError(400, "DIALOGUE_AUDIO_TOO_LONG", "显式 atempo 也不能超过8倍")
    ffmpeg = await host._ffmpeg_path()
    complete = work / "dialogue.wav"
    if paths:
        args = [ffmpeg, "-nostdin", "-v", "error", "-y"]
        for path in paths:
            args += ["-i", str(path)]
        gain = 10 ** (gain_db / 20)
        filters = []
        starts = []
        cursor = effective_lead_in
        for idx, source in enumerate(sources):
            delay_ms = max(0, int(round(cursor * 1000)))
            starts.append(delay_ms / 1000)
            filters.append(f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"volume={gain:.6f},adelay={delay_ms}|{delay_ms},asetpts=PTS-STARTPTS[a{idx}]")
            cursor += float(source["durationSec"]) + gap
        filters.append("".join(f"[a{i}]" for i in range(len(paths)))
            + f"amix=inputs={len(paths)}:duration=longest:dropout_transition=0:normalize=0[full]")
        tempos, left = [], factor
        while left > 2:
            tempos.append("atempo=2")
            left /= 2
        if factor != 1:
            tempos.append(f"atempo={left:.12f}")
        filters.append("[full]" + ",".join([*tempos, "anull"]) + "[out]")
        await _process([*args, "-filter_complex", ";".join(filters), "-map", "[out]", "-c:a", "pcm_s16le", str(complete)], work, cancel)
        after, _, _ = await _probe(host, complete, cancel)
        if after > target:
            raise ApiError(400, "DIALOGUE_AUDIO_TOO_LONG", "atempo 后完整对白仍越界，禁止截断")
        speech_end = await detect_speech_end(ffmpeg, complete, after, cancel)
        for idx, source in enumerate(sources):
            source["startSec"] = starts[idx]
    else:
        after = 0.0
        speech_end = 0.0
    prepared_duration, sfx_graph = after, "none"
    if sfx_sources:
        inputs, mix_labels, filters = [], [], []
        if paths:
            dialogue_only = work / "dialogue-only.wav"
            complete.replace(dialogue_only)
            inputs.append(dialogue_only)
            filters.append("[0:a]anull[dlg]")
            mix_labels.append("[dlg]")
        offset = len(inputs)
        for idx, source in enumerate(sfx_sources):
            inputs.append(sfx_paths[idx])
            delay_ms = int(round(float(source["startSec"]) * 1000))
            filters.append(f"[{offset + idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"volume={float(source['volume']):.6f},adelay={delay_ms}|{delay_ms},asetpts=PTS-STARTPTS[s{idx}]")
            mix_labels.append(f"[s{idx}]")
        filters.append("".join(mix_labels) + f"amix=inputs={len(mix_labels)}:duration=longest:dropout_transition=0:normalize=0[out]")
        sfx_graph = ";".join(filters)
        args = [ffmpeg, "-nostdin", "-v", "error", "-y"]
        for path in inputs:
            args += ["-i", str(path)]
        await _process([*args, "-filter_complex", sfx_graph, "-map", "[out]", "-c:a", "pcm_s16le", str(complete)], work, cancel)
        prepared_duration, _, _ = await _probe(host, complete, cancel)
        if prepared_duration > target + 1 / 48000:
            raise ApiError(400, "SFX_AUDIO_TOO_LONG", "完整用户 SFX 超出本段时间轴，禁止截断")
    fingerprint = sha256(json.dumps([s["lineFingerprint"] for s in sources], ensure_ascii=False).encode()).hexdigest() if sources else None
    ticket = uuid4().hex
    attempt.ticket = ticket
    stored_wav = host._export_path(execution.package_run_id, f"audio-{ticket}.wav")
    receipt = {"packageRunId": execution.package_run_id, "ownerUserId": execution.owner_user_id, "ticket": ticket,
        "sources": sources, "sfxSources": sfx_sources, "beforeDurationSec": before, "afterDurationSec": after,
        "speechEndSec": speech_end, "atempoFactor": factor,
        "preparedAudioDurationSec": prepared_duration, "sfxMixFilter": sfx_graph,
        "targetDurationSec": target, "dialogueFingerprint": fingerprint, "sampleRate": 48000, "channels": 2,
        "gainDb": gain_db, "trackGapSec": gap, "leadInSec": round(effective_lead_in, 6), "resample": "aresample=48000",
        "pad": f"apad=whole_dur={target:.9f}",
        "limiter": "alimiter=limit=0.794:attack=1:release=50:level=false:latency=true"}
    ref = None
    forced_ref = None
    stored_receipt = host._export_path(execution.package_run_id, f"audio-{ticket}.json")
    if paths or sfx_sources:
        complete.replace(stored_wav)
        receipt["sha256"] = sha256(stored_wav.read_bytes()).hexdigest()
        ref = await attempt.upload_path(stored_wav, "完整段对白", "audio")
        receipt["trackRef"] = ref
        drive_wav = work / "forced-drive.wav"
        await _process(
            [
                ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(stored_wav),
                "-af", f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad=whole_dur={target:.9f}",
                "-t", f"{target:.9f}", "-c:a", "pcm_s16le", str(drive_wav),
            ],
            work, cancel,
        )
        forced_ref = await attempt.upload_path(drive_wav, "声驱对白轨", "audio")
        receipt["forcedAudioRef"] = forced_ref
        receipt["forcedAudioSha256"] = sha256(drive_wav.read_bytes()).hexdigest()
    check_execution_cancel(execution, cancel)
    receipt["attemptUploads"] = list(attempt.uploads)
    stored_receipt.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
    return {"ticket": ticket, "ref": ref, "forcedAudioRef": forced_ref, "audioReceipt": receipt}


async def _cleanup(host, plan, execution):
    ticket = plan.get("ticket")
    receipt = read_audio_ticket(host, execution, ticket)
    if receipt.get("mixedSha256") or receipt.get("mixedRef"):
        raise ApiError(409, "AUDIO_TICKET_COMMITTED", "已完成混音的历史票据不得回收")
    attempt = _AttemptUploads(host, execution, asyncio.Event())
    attempt.ticket = ticket
    attempt.uploads.extend(receipt.get("attemptUploads") or [])
    await attempt.rollback()
    return {"cleaned": True, "ticket": ticket}


def _recorded_step(run, step_id: Any, capability: str) -> bool:
    if not isinstance(step_id, str):
        return False
    for step in (run.workflow or {}).get("steps", []):
        sid = str(step.get("id") or "")
        if sid and ((step_id == sid and step.get("capabilityId") == capability)
                    or (step.get("capabilityId") == "core.scene" and step_id.startswith(sid + "__"))):
            return True
    return False


def _h3_raw_source(host, run, delivered: Path | None):
    """Follow only this run's host-written byte links, not current publications or client metadata."""
    original, meta, post_steps = delivered, None, []
    visited = set()
    for _ in range(9):
        if original is None or original in visited:
            break
        visited.add(original)
        meta = read_tela_artifact_meta(original)
        if meta is not None:
            break
        try:
            link = json.loads(original.with_suffix(original.suffix + ".postproc-source.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            break
        if (link.get("operation") != "video_postprocess" or link.get("runId") != run.runId
                or link.get("sha256") != sha256(original.read_bytes()).hexdigest()
                or not (
                    _recorded_step(run, link.get("stepId"), "core.code")
                    or _recorded_step(run, link.get("stepId"), "core.video_interpolate")
                )):
            raise ApiError(400, "H3_RAW_SOURCE_UNVERIFIED", "后处理回链不匹配本次后端记录")
        source = host._archive_file(f"/api/v1/self/runs/{run.runId}/media/{link.get('sourceFilename', '')}", run.runId, "video")
        if source is None or link.get("sourceSha256") != sha256(source.read_bytes()).hexdigest():
            raise ApiError(400, "H3_RAW_SOURCE_UNVERIFIED", "后处理源视频字节不匹配后端记录")
        post_steps.append(link["stepId"])
        original = source
    direct_steps = {s.get("id") for s in (run.workflow or {}).get("steps", []) if s.get("capabilityId") == "core.tela"}
    if meta is None and not post_steps:
        # Old direct scene outputs can carry the raw sidecar filename in the
        # provider's server-stored output; never accept arbitrary client source.
        for output in run.outputs:
            candidate = output.get("value", {}).get("meta") if isinstance(output.get("value"), dict) else None
            if output.get("key") not in direct_steps or not isinstance(candidate, dict):
                continue
            raw = host._archive_file(f"/api/v1/self/runs/{run.runId}/media/{candidate.get('filename', '')}", run.runId, "video")
            raw_meta = read_tela_artifact_meta(raw) if raw else None
            if raw_meta:
                original, meta = raw, raw_meta
                break
    if not isinstance(meta, dict) or meta.get("provider") != "core.tela" or meta.get("audio") not in ("none", "forced"):
        raise ApiError(400, "H3_RAW_SOURCE_UNVERIFIED", "H3 raw 缺少后端 provider/none|forced 回执")
    if meta.get("stepId") is not None:
        if meta.get("runId") != run.runId or not _recorded_step(run, meta.get("stepId"), "core.tela"):
            raise ApiError(400, "H3_RAW_SOURCE_UNVERIFIED", "H3 raw 不属于本次执行步骤")
        tela_steps = [meta["stepId"]]
    else:
        tela_steps = sorted(direct_steps)
        if not tela_steps:
            raise ApiError(400, "H3_RAW_SOURCE_UNVERIFIED", "嵌套 H3 缺少后端 scoped step 回执")
    if not original or meta.get("sha256") != sha256(original.read_bytes()).hexdigest() or not meta.get("checkpoint"):
        raise ApiError(400, "H3_RAW_SOURCE_UNVERIFIED", "H3 raw 字节或模型不匹配后端回执")
    return original, meta, tela_steps, list(reversed(post_steps))


async def _mix(host, plan, execution, work, cancel, attempt):
    upload = attempt.upload_path
    ticket = plan.get("ticket")
    if not isinstance(ticket, str) or len(ticket) != 32 or any(c not in "0123456789abcdef" for c in ticket):
        raise ApiError(400, "INVALID_EXPORT_PLAN", "缺少本段音轨票据")
    stored = host._export_path(execution.package_run_id, f"audio-{ticket}.json")
    try:
        receipt = json.loads(stored.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ApiError(404, "OBJECT_NOT_FOUND", "本段音轨票据不存在") from None
    if receipt.get("packageRunId") != execution.package_run_id or receipt.get("ownerUserId") != execution.owner_user_id:
        raise ApiError(404, "OBJECT_NOT_FOUND", "本段音轨票据不存在")
    if receipt.get("mixedSha256") or receipt.get("mixedRef"):
        raise ApiError(409, "AUDIO_TICKET_COMMITTED", "该音轨票据已完成混音，禁止重复混音")
    clips = plan.get("clips")
    if not isinstance(clips, list) or not 1 <= len(clips) <= 12:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "需要1–12条无声H3子镜头")
    paths, children, duration = [], [], 0.0
    for idx, clip in enumerate(clips):
        run = await host._source_run(clip.get("runId"), execution)
        files = clip.get("files")
        if not isinstance(files, list) or len(files) != 1:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "每个H3子镜头需要一个主视频")
        content, suffix = await host._export_source(files[0], "video", execution)
        original, meta, tela_steps, post_steps = _h3_raw_source(host, run, host._archive_file(files[0], run.runId, "video"))
        clip_audio_mode = meta.get("audio")
        _, original_count, _ = await _probe(host, original, cancel)
        if clip_audio_mode == "forced":
            expected_forced_sha = receipt.get("forcedAudioSha256")
            if not expected_forced_sha or meta.get("forcedAudioInputSha256") != expected_forced_sha:
                raise ApiError(400, "H3_RAW_SOURCE_UNVERIFIED", "H3 forced 驱动音轨与本段 audio.cpp 票据不匹配")
            if not original_count:
                raise ApiError(502, "H3_FORCED_AUDIO_MISSING", "H3 forced raw 缺少实测驱动音轨")
        elif original_count:
            raise ApiError(502, "H3_RAW_AUDIO_PRESENT", "H3 raw 含音轨，禁止后处理绕过")
        path = work / f"raw-{idx}{suffix}"
        path.write_bytes(content)
        seconds, count, video = await _probe(host, path, cancel)
        if clip_audio_mode != "forced" and count:
            raise ApiError(502, "H3_RAW_AUDIO_PRESENT", "H3 raw 含音轨，禁止混音/交付")
        if not video or seconds < (_MIN_SEGMENT_DURATION_SEC - _MIN_CLIP_DURATION_TOLERANCE_SEC):
            raise ApiError(400, "INVALID_EXPORT_SOURCE", "H3每镜必须至少1s")
        paths.append((path, count))
        duration += seconds
        children.append({"runId": run.runId, "stepIds": tela_steps, "provider": meta["provider"],
            "postprocessStepIds": post_steps, "rawSha256": meta["sha256"],
            "model": meta["checkpoint"], "sha256": sha256(content).hexdigest(), "durationSec": seconds,
            "audioMode": clip_audio_mode,
            **({"forcedAudioInputSha256": meta["forcedAudioInputSha256"], "rawAudioStreamCount": original_count} if clip_audio_mode == "forced" else {})})
    if receipt.get("preparedAudioDurationSec", receipt["afterDurationSec"]) > duration:
        raise ApiError(400, "DIALOGUE_AUDIO_TOO_LONG", "完整对白/用户SFX超过实测H3片长，禁止截断")
    ffmpeg = await host._ffmpeg_path()
    raw = work / "segment-raw.mp4"
    if len(paths) == 1:
        single_path, single_audio_count = paths[0]
        if single_audio_count > 0:
            await _process([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(single_path), "-an", "-c:v", "copy", str(raw)], work, cancel)
        else:
            shutil.copyfile(single_path, raw)
    else:
        listing = work / "concat.txt"
        listing.write_text("".join(f"file '{p.as_posix()}'\n" for p, _ in paths), encoding="utf-8")
        await _process([ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-an", "-c:v", "copy", str(raw)], work, cancel)
    mixed = work / "segment-mixed.mp4"
    track = host._export_path(execution.package_run_id, f"audio-{ticket}.wav")
    has_audio = bool(receipt["sources"] or receipt.get("sfxSources"))
    if has_audio:
        if not track.is_file() or sha256(track.read_bytes()).hexdigest() != receipt.get("sha256"):
            raise ApiError(409, "AUDIO_SOURCE_UNVERIFIED", "完整段轨不匹配后端票据")
        graph = f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad=whole_dur={duration:.9f},alimiter=limit=0.794:attack=1:release=50:level=false:latency=true"
        lossless = work / "segment-mix.wav"
        await _process([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(track), "-af", graph,
            "-c:a", "pcm_s16le", str(lossless)], work, cancel)
        await _process([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(raw), "-i", str(lossless), "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(mixed)], work, cancel)
        receipt["losslessMixRef"] = await upload(lossless, "完整无损混音轨", "audio")
        receipt["losslessMixSha256"] = sha256(lossless.read_bytes()).hexdigest()
    else:
        shutil.copyfile(raw, mixed)
        graph = "none"
    _, final_count, _ = await _probe(host, mixed, cancel)
    if final_count != has_audio:
        raise ApiError(502, "AUDIO_MIX_INVALID", "最终音轨数量不匹配完整对白")
    raw_ref = await upload(raw, "H3无声raw", "video")
    ref = await upload(mixed, "audio.cpp外轨成片", "video")
    check_execution_cancel(execution, cancel)
    kf = await host._extract_keyframes_from_path(mixed, title=str(plan.get("title") or "segment"), execution=execution,
        cancel_event=cancel, upload_asset=attempt.upload_asset)
    check_execution_cancel(execution, cancel)
    h3_audio_mode = "forced" if any(c.get("audioMode") == "forced" for c in children) else "none"
    receipt.update(durationSec=duration, rawAudioStreamCount=0, mixedAudioStreamCount=final_count,
        h3AudioMode=h3_audio_mode,
        h3Children=children, rawRef=raw_ref, mixedRef=ref, mixedSha256=sha256(mixed.read_bytes()).hexdigest(),
        mixFilter=graph, attemptUploads=list(attempt.uploads))
    # Commit only after derived work and cancellation checks; failed attempts are rollbackable.
    stored.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
    primary_file = ref.get("previewUrl") if isinstance(ref, dict) else None
    derived = {key: kf[key] for key in ("frames", "lastFrame", "contactSheet", "openingSheet", "qc") if key in kf}
    return {**derived, "file": primary_file, "ref": ref, "audioReceipt": receipt}
