"""Reproducible CPU waveform receipts for PR357. No model/GPU calls or live data."""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
import math
from pathlib import Path
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import scripts.test_segment_external_mix as fixtures


def pcm(ffmpeg, path):
    return subprocess.check_output([ffmpeg, "-v", "error", "-i", str(path), "-f", "s16le", "-ar", "48000", "-ac", "2", "-"])


def probe(ffprobe, path):
    return json.loads(subprocess.check_output([ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]))


def rms(samples, start, end):
    values = samples[int(start * 48000):int(end * 48000)]
    return math.sqrt(sum(v * v for v in values) / max(1, len(values)))


async def measure(output):
    case = fixtures.ExternalMixTests()
    case.setUp()
    try:
        first, path_a = case.source("speaker-a", "audio", 1)
        second, path_b = case.source("speaker-b", "audio", 1)
        target = 73 / 24
        prepared = await case.runtime.write_export({"kind": "segment-audio", "phase": "prepare", "targetDurationSec": target,
            "trackGapSec": .25, "trackGainDb": -6, "tracks": [
                {"audio": first, "runId": "speaker-a", "speaker": "A", "line": "完整台词"},
                {"audio": second, "runId": "speaker-b", "speaker": "B", "line": "完整台词"},
            ]}, case.execution)
        video, raw = case.source("h3", "video", target)
        mixed = await case.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "h3", "files": [video]}]}, case.execution)
        receipt = mixed["audioReceipt"]
        output.mkdir(parents=True, exist_ok=False)
        files = {"speaker-a.wav": path_a.read_bytes(), "speaker-b.wav": path_b.read_bytes(), "h3-raw.mp4": raw.read_bytes(),
            "prepared.wav": case.assets[receipt["trackRef"]["assetId"]]["raw_bytes"],
            "lossless-mix.wav": case.assets[receipt["losslessMixRef"]["assetId"]]["raw_bytes"],
            "mixed.mp4": case.assets[mixed["ref"]["assetId"]]["raw_bytes"]}
        for name, content in files.items():
            (output / name).write_bytes(content)
        # Independently reconstruct specified parameters from the original two inputs.
        reference_stage = output / "reference-prepared.wav"
        graph = "[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,volume=0.501187,adelay=0|0,asetpts=PTS-STARTPTS[a0];[1:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,volume=0.501187,adelay=1250|1250,asetpts=PTS-STARTPTS[a1];[a0][a1]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0[full]"
        command_prepare = [case.ffmpeg, "-v", "error", "-y", "-i", str(output / "speaker-a.wav"), "-i", str(output / "speaker-b.wav"),
            "-filter_complex", graph, "-map", "[full]", "-c:a", "pcm_s16le", str(reference_stage)]
        subprocess.run(command_prepare, check=True)
        reference = output / "reference-mix.wav"
        duration = float(probe(case.ffmpeg.replace("ffmpeg.EXE", "ffprobe.EXE"), output / "h3-raw.mp4")["streams"][0]["duration"])
        command_mix = [case.ffmpeg, "-v", "error", "-y", "-i", str(reference_stage), "-af",
            f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad=whole_dur={duration:.9f},alimiter=limit=0.794:attack=1:release=50:level=false:latency=true",
            "-c:a", "pcm_s16le", str(reference)]
        subprocess.run(command_mix, check=True)
        import shutil
        ffprobe = shutil.which("ffprobe")
        raw_probe, mixed_probe = probe(ffprobe, output / "h3-raw.mp4"), probe(ffprobe, output / "mixed.mp4")
        expected, actual, lossy = pcm(case.ffmpeg, reference), pcm(case.ffmpeg, output / "lossless-mix.wav"), pcm(case.ffmpeg, output / "mixed.mp4")
        ref_samples = struct.unpack("<" + "h" * (len(expected) // 2), expected)[::2]
        out_samples = struct.unpack("<" + "h" * (len(lossy) // 2), lossy)[::2]
        best = None
        # Thresholds are fixed before measurement and include resampling and codec delay.
        for delay in range(-64, 65):
            start, stop = max(0, -delay), min(len(ref_samples), len(out_samples) - delay)
            x, y = ref_samples[start:stop], out_samples[start + delay:stop + delay]
            error = sum((a - b) ** 2 for a, b in zip(x, y)) / len(x)
            if best is None or error < best[0]:
                best = error, x, y, delay
        error, x, y, delay = best
        correlation = sum(a * b for a, b in zip(x, y)) / math.sqrt(sum(a * a for a in x) * sum(b * b for b in y))
        residual = error / (sum(a * a for a in x) / len(x))
        result = {"fixture": "CPU tones as acoustic dialogue proxies; not GPU/model/ASR evidence",
            "testedSha": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
            "workingTreeDiffSha256": sha256(subprocess.check_output(["git", "diff"], cwd=ROOT)).hexdigest(),
            "sampleRate": 48000, "channels": 2, "gainDb": -6, "speakerStartsSec": [0, 1.25],
            "frames": 73, "rawAudioStreams": sum(s["codec_type"] == "audio" for s in raw_probe["streams"]),
            "mixedAudioStreams": sum(s["codec_type"] == "audio" for s in mixed_probe["streams"]),
            "rawVideoDurationSec": duration, "mixedFormatDurationSec": float(mixed_probe["format"]["duration"]),
            "pcmEqual": expected == actual, "pcmSamples": len(expected) // 2, "pcmSha256": sha256(actual).hexdigest(),
            "aacDelaySamples": delay, "aacCorrelation": correlation, "aacNormalizedResidual": residual,
            "fixedThresholds": {"maxDelaySamples": 64, "minCorrelation": .995, "maxNormalizedResidual": .01},
            "tailVoiceWindowSec": [1.8, 2.2], "tailVoiceRms": rms(out_samples, 1.8, 2.2),
            "tailPadWindowSec": [2.6, 3], "tailPadRms": rms(out_samples, 2.6, 3),
            "files": {p.name: {"bytes": p.stat().st_size, "sha256": sha256(p.read_bytes()).hexdigest()}
                for p in sorted(output.iterdir()) if p.is_file()},
            "referenceCommands": [command_prepare, command_mix]}
        (output / "measurement.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not (result["rawAudioStreams"] == 0 and result["mixedAudioStreams"] == 1 and result["pcmEqual"]
                and correlation > .995 and residual < .01 and result["tailVoiceRms"] > 100 and result["tailPadRms"] < 5):
            raise SystemExit("measurement failed fixed acceptance thresholds")
    finally:
        case.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, help="new empty output directory inside this worktree")
    args = parser.parse_args()
    output = Path(args.output).resolve()
    if not output.is_relative_to(ROOT):
        raise SystemExit("output must stay inside this worktree")
    asyncio.run(measure(output))
