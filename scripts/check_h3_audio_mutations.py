"""Targeted business mutations with byte-exact restore. Run in this worktree only."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / ".superpowers" / "sdd" / "2026-12-27-h3-external-audiocpp"
CASES = [
    ("provider-gate", "backend/engine/providers/tela.py", "            if h3_video:\n                requested_audio = active_inputs.get(\"audio\")", "            if False and h3_video:\n                requested_audio = active_inputs.get(\"audio\")",
     [sys.executable, "-m", "unittest", "tests.test_h3_external_audio.H3NoneTests.test_h3_native_and_legacy_generate_serialize_as_generate_and_record_native", "-q"]),
    ("dub-transmission", "backend/domains/packages/episode_video_export.py", "            dub_tracks=dub_specs,\n", "",
     [sys.executable, "-m", "unittest", "tests.test_segment_external_mix.ExternalMixTests.test_real_dub_tracks_non_silent_onset_and_tail", "-q"]),
    ("restore-timbre-reference", "scene-packages/drama_studio/lib/actions/produce.mjs",
     '  sceneInputs.audio = segmentAudioMode === "native" ? "native" : "none";\n',
     '  sceneInputs.audio = segmentAudioMode === "native" ? "native" : "none";\n  sceneInputs.audio_references = voiceRefEntries.map(e => e.ref);\n',
     ["bun", "test", "scene-packages/drama_studio/test/external-audio.test.mjs", "--test-name-pattern", "default external"]),
    ("allow-long-track", "backend/domains/packages/segment_audio.py", '    if before > target and policy != "atempo":', '    if False and before > target and policy != "atempo":',
     [sys.executable, "-m", "unittest", "tests.test_segment_external_mix.ExternalMixTests.test_long_before_h3_rejected_and_atempo_explicit", "-q"]),
    ("skip-source", "backend/domains/packages/segment_audio.py", '        if (receipt.get("provider") != "core.audiocpp_tts"', '        if False and (receipt.get("provider") != "core.audiocpp_tts"',
     [sys.executable, "-m", "unittest", "tests.test_segment_external_mix.ExternalMixTests.test_client_source_is_not_authentication", "-q"]),
    ("skip-cancel-transmission", "backend/domains/packages/episode_video_export.py", '            cmd, cwd=work_dir, timeout_seconds=_COMPOSE_TIMEOUT_SECONDS, cancel_event=cancel,', '            cmd, cwd=work_dir, timeout_seconds=_COMPOSE_TIMEOUT_SECONDS,',
     [sys.executable, "-m", "unittest", "tests.test_segment_external_mix.ExternalMixTests.test_episode_ffmpeg_receives_this_execution_cancel_signal", "-q"]),
]


def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    reports = []
    for name, relative, old, new, command in CASES:
        path = ROOT / relative
        backup = path.read_bytes()
        digest = sha256(backup).hexdigest()
        # Convert only match tokens, never normalize or rewrite saved original bytes.
        line_end = "\r\n" if b"\r\n" in backup else "\n"
        old_bytes = old.replace("\n", line_end).encode()
        new_bytes = new.replace("\n", line_end).encode()
        if backup.count(old_bytes) != 1:
            raise RuntimeError(f"mutation anchor must be unique: {name}")
        try:
            path.write_bytes(backup.replace(old_bytes, new_bytes, 1))
            result = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=120)
            output = result.stdout + result.stderr
            (EVIDENCE / f"mutation-{name}.log").write_bytes(output)
            text = output.decode("utf-8", "replace")
            caught = result.returncode != 0 and ("AssertionError" in text or "expect(received)" in text)
            caught = caught and not any(e in text for e in ("SyntaxError", "ImportError", "ModuleNotFoundError"))
        finally:
            path.write_bytes(backup)
            restored = sha256(path.read_bytes()).hexdigest()
            if restored != digest:
                raise RuntimeError(f"byte-exact restore failed: {name}")
        report = {"mutation": name, "file": relative, "command": command, "exit": result.returncode,
            "businessAssertionCaught": caught, "beforeSha256": digest, "afterSha256": restored}
        reports.append(report)
        print(json.dumps(report, ensure_ascii=False))
    (EVIDENCE / "mutations.json").write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    if not all(r["businessAssertionCaught"] for r in reports):
        raise SystemExit("one or more mutations survived or failed for non-business reasons")


if __name__ == "__main__":
    main()
