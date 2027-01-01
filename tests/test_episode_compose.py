"""Unit tests for NLE episode composition (trimming, overlays, multi-track audio, anti-clipping limiter)."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from backend.domains.packages.episode_compose import (
    EpisodeClipSpec,
    EpisodeDubSpec,
    EpisodeFxSpec,
    EpisodeOverlaySpec,
    EpisodeSfxSpec,
    build_drawtext_filter,
    build_episode_ffmpeg_args,
    needs_nle_pipeline,
)
from backend.domains.packages.runtime import parse_video_qc_output


class EpisodeComposeTest(unittest.TestCase):
    def test_effective_audio_cuts_match_renderer_timeline_source_and_final_duration_bounds(self) -> None:
        from backend.domains.packages import episode_compose
        report = getattr(episode_compose, "effective_episode_audio_cuts", None)
        self.assertTrue(callable(report), "effective episode audio cuts are not reported")
        clips = [
            EpisodeClipSpec(Path("first.mp4"), 4, True, 0, 2, 0.2, 0.3),
            EpisodeClipSpec(Path("middle.mp4"), 4, True, 0, 2, 9, 0.4),
            EpisodeClipSpec(Path("last.mp4"), 4, True, 1, 3, 0.25, 9),
        ]
        result = report(clips, keep_original_audio=True, original_volume=1)
        self.assertEqual(result, {"effectiveJCutSec": [0, 2, 0.25], "effectiveLCutSec": [0.3, 0, 0]})
        command, _duration = build_episode_ffmpeg_args(
            ffmpeg="ffmpeg", clips=clips, output_path=Path("out.mp4"), width=320, height=180, audio_limiter=False,
        )
        graph = command[command.index("-filter_complex") + 1]
        self.assertIn("atrim=start=0.000:end=2.300", graph)
        self.assertIn("atrim=start=0.000:end=2.400", graph)
        self.assertIn("adelay=3750|3750", graph)

    def test_effective_audio_cuts_are_zero_for_absent_muted_audio_and_bound_l_cut_by_source_tail(self) -> None:
        from backend.domains.packages import episode_compose
        report = getattr(episode_compose, "effective_episode_audio_cuts", None)
        self.assertTrue(callable(report), "effective episode audio cuts are not reported")
        clips = [
            EpisodeClipSpec(Path("first.mp4"), 4, True, 0.5, 3.9, 0.2, 0.3),
            EpisodeClipSpec(Path("last.mp4"), 4, False, 0, 1, 0.2, 0.3),
        ]
        self.assertEqual(report(clips, keep_original_audio=True, original_volume=1), {
            "effectiveJCutSec": [0, 0], "effectiveLCutSec": [0.1, 0],
        })
        for keep, volume in ((False, 1), (True, 0)):
            with self.subTest(keep=keep, volume=volume):
                self.assertEqual(report(clips, keep_original_audio=keep, original_volume=volume), {
                    "effectiveJCutSec": [0, 0], "effectiveLCutSec": [0, 0],
                })

    def test_effective_audio_cuts_follow_per_clip_keep_audio_when_global_keep_is_false(self) -> None:
        from backend.domains.packages import episode_compose
        clips = [
            EpisodeClipSpec(Path("first.mp4"), 4, True, 0, 4, keep_audio=False),
            EpisodeClipSpec(Path("mixed.mp4"), 4, True, 0, 2, 0.2, 0.3, keep_audio=True),
            EpisodeClipSpec(Path("last.mp4"), 2, False, 0, 2, keep_audio=False),
        ]
        result = episode_compose.effective_episode_audio_cuts(
            clips, keep_original_audio=False, original_volume=1,
        )
        self.assertEqual(result, {"effectiveJCutSec": [0, 0.2, 0], "effectiveLCutSec": [0, 0.1, 0]})
        command, _duration = build_episode_ffmpeg_args(
            ffmpeg="ffmpeg", clips=clips, output_path=Path("out.mp4"), width=320, height=180,
            keep_original_audio=False, audio_limiter=False,
        )
        graph = command[command.index("-filter_complex") + 1]
        self.assertIn("atrim=start=0.000:end=2.300", graph)
        self.assertIn("adelay=3800|3800", graph)

    def test_plain_concat_does_not_trigger_nle_pipeline(self) -> None:
        self.assertFalse(needs_nle_pipeline({
            "kind": "episode-video",
            "segments": [{"runId": "r1", "files": ["/a.mp4"]}],
        }))

    def test_trim_overlay_bgm_sfx_or_limiter_triggers_nle_pipeline(self) -> None:
        self.assertTrue(needs_nle_pipeline({"segments": [{"runId": "r1", "trimStart": 0.5}]}))
        self.assertTrue(needs_nle_pipeline({"segments": [{"runId": "r1"}], "overlays": [{"text": "¥3亿"}]}))
        self.assertTrue(needs_nle_pipeline({"segments": [{"runId": "r1"}], "bgmAudio": {"assetId": "b1", "assetVersion": 1}}))
        self.assertTrue(needs_nle_pipeline({"segments": [{"runId": "r1"}], "keepOriginalAudio": False}))
        self.assertTrue(needs_nle_pipeline({"segments": [{"runId": "r1"}], "audioLimiter": True}))

    def test_drawtext_filter_escapes_and_styles_number_and_stamp(self) -> None:
        num_f = build_drawtext_filter(
            EpisodeOverlaySpec(kind="number", text="金额: ¥300,000,000", start_sec=1.0, end_sec=3.5, position="top_right"),
            font_path="C:/Windows/Fonts/msyh.ttc",
            video_height=1280,
        )
        self.assertIn("fontfile='C\\:/Windows/Fonts/msyh.ttc'", num_f)
        self.assertIn("金额\\: ¥300\\,000\\,000", num_f)
        self.assertIn("fontcolor=#FFD54F", num_f)
        self.assertIn("enable='between(t,1.000,3.500)'", num_f)

        stamp_f = build_drawtext_filter(
            EpisodeOverlaySpec(kind="stamp", text="已批准", start_sec=2.0, end_sec=4.0, position="center"),
            font_path=None,
            video_height=1280,
        )
        self.assertIn("fontcolor=#D91E18", stamp_f)
        self.assertIn("bordercolor=#D91E18", stamp_f)

    def test_build_episode_ffmpeg_args_full_nle_graph(self) -> None:
        cmd, total_dur = build_episode_ffmpeg_args(
            ffmpeg="ffmpeg",
            clips=[
                EpisodeClipSpec(path=Path("s01.mp4"), duration_sec=6.0, has_audio=True, trim_start=0.5, trim_end=4.5),
                EpisodeClipSpec(path=Path("s02.mp4"), duration_sec=5.0, has_audio=False, trim_start=0.0, trim_end=3.0),
            ],
            output_path=Path("out.mp4"),
            width=720,
            height=1280,
            fps=24.0,
            overlays=[EpisodeOverlaySpec(kind="stamp", text="绝密", start_sec=1.0, end_sec=3.0, position="center")],
            keep_original_audio=True,
            original_volume=0.85,
            bgm_path=Path("bgm.mp3"),
            bgm_volume=0.2,
            sfx_tracks=[EpisodeSfxSpec(path=Path("whoosh.wav"), start_sec=2.5, volume=0.9)],
            audio_limiter=True,
            font_path=None,
        )
        self.assertEqual(total_dur, 7.0)
        fc = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("trim=start=0.500:end=4.500", fc)
        self.assertIn("anullsrc=r=48000:cl=stereo", fc)
        self.assertIn("concat=n=2:v=1:a=1[vcat][acat]", fc)
        self.assertIn("drawtext=", fc)
        self.assertIn("[abgm]", fc)
        self.assertIn("adelay=2500|2500[asfx0]", fc)
        self.assertIn("alimiter=limit=0.794:attack=1:release=50:level=false", fc)
        self.assertIn("[vout]", cmd)
        self.assertIn("[aout]", cmd)

    def test_drawtext_auto_wraps_long_subtitle_and_styles_inner_monologue(self) -> None:
        long_text = "她把戒指放回桌面，像退回一件不合身的旧衣服。"
        wrapped_f = build_drawtext_filter(
            EpisodeOverlaySpec(kind="text", text=long_text, start_sec=1.0, end_sec=4.0, font_size=46),
            font_path=None,
            video_height=768,
            video_width=1344,
        )
        # Keep normal/long short-drama subtitles on one single line with auto-fit font size
        text_part_w = wrapped_f.split("text='", 1)[1].split("':fontsize=", 1)[0]
        self.assertNotIn("\n", text_part_w)
        self.assertIn("line_spacing=8", wrapped_f)

        portrait_f = build_drawtext_filter(
            EpisodeOverlaySpec(kind="inner_monologue", text=long_text, start_sec=2.0, end_sec=5.0, font_size=46),
            font_path=None,
            video_height=1280,
            video_width=720,
        )
        text_part_p = portrait_f.split("text='", 1)[1].split("':fontsize=", 1)[0]
        self.assertNotIn("\n", text_part_p)
        self.assertIn("fontcolor=#D8ECFF", portrait_f)
        fs_p = int(portrait_f.split("fontsize=", 1)[1].split(":", 1)[0])
        self.assertLessEqual(fs_p, 37)
        self.assertGreaterEqual(fs_p, 16)

    def test_video_qc_detects_long_silence_gaps(self) -> None:
        stderr = (
            "[Parsed_volumedetect_0] mean_volume: -17.3 dB\n"
            "[Parsed_volumedetect_0] max_volume: -1.8 dB\n"
            "[silencedetect @ 0x1] silence_start: 33.72\n"
            "[silencedetect @ 0x1] silence_end: 36.34 | silence_duration: 2.62\n"
        )
        qc = parse_video_qc_output(stderr, None)
        self.assertFalse(qc["passed"])
        self.assertFalse(qc["audio"]["clippingRisk"])
        self.assertEqual(len(qc["silenceGaps"]), 1)
        self.assertAlmostEqual(qc["silenceGaps"][0]["durationSec"], 2.62, places=2)
        self.assertTrue(any("长静音断层" in w for w in qc["warnings"]))

    def test_jl_cut_fx_and_dub_track_replacement_filtergraph_and_real_ffmpeg(self) -> None:
        self.assertTrue(needs_nle_pipeline({"segments": [{"runId": "r1", "jCutSec": 0.3}]}))
        self.assertTrue(needs_nle_pipeline({"segments": [{"runId": "r1"}], "fxEvents": [{"type": "shake", "startSec": 1.0}]}))
        self.assertTrue(needs_nle_pipeline({"segments": [{"runId": "r1"}], "dubTracks": [{"audio": {"assetId": "d1"}, "startSec": 1.0}]}))

        cmd, total_dur = build_episode_ffmpeg_args(
            ffmpeg="ffmpeg",
            clips=[
                EpisodeClipSpec(path=Path("s01.mp4"), duration_sec=3.0, has_audio=True, trim_start=0.0, trim_end=2.0, l_cut_sec=0.3),
                EpisodeClipSpec(path=Path("s02.mp4"), duration_sec=3.0, has_audio=True, trim_start=0.5, trim_end=2.5, j_cut_sec=0.25),
            ],
            output_path=Path("out.mp4"),
            width=360,
            height=640,
            fps=24.0,
            fx_events=[
                EpisodeFxSpec(kind="shake", start_sec=1.8, duration_sec=0.25, intensity=1.2),
                EpisodeFxSpec(kind="flash_white", start_sec=2.0, duration_sec=0.12, intensity=1.0),
                EpisodeFxSpec(kind="punch_zoom", start_sec=2.5, duration_sec=0.3, intensity=1.0),
            ],
            dub_tracks=[
                EpisodeDubSpec(path=Path("dub1.wav"), start_sec=2.1, duration_sec=1.2, volume=1.0, replace_mode="mute_original"),
            ],
            sfx_tracks=[EpisodeSfxSpec(path=Path("slap.wav"), start_sec=1.8, volume=0.9)],
            audio_limiter=True,
        )
        self.assertEqual(total_dur, 4.0)
        fc = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("concat=n=2:v=1:a=0[vcat]", fc)
        self.assertIn("[ajl0]", fc)
        self.assertIn("[ajl1]", fc)
        self.assertIn("[vfx]", fc)
        self.assertIn("drawbox=x=0:y=0:w=iw:h=ih:color=white@", fc)
        self.assertIn("volume=0.000:enable='between(t,2.100,3.300)'", fc)
        self.assertIn("[adub0]", fc)
        self.assertIn("[asfx0]", fc)

        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            return
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            c1 = tmp_dir / "c1.mp4"
            c2 = tmp_dir / "c2.mp4"
            dub = tmp_dir / "dub.wav"
            sfx = tmp_dir / "sfx.wav"
            out = tmp_dir / "master.mp4"
            for clip_p, freq in ((c1, 440), (c2, 660)):
                subprocess.run(
                    [
                        ffmpeg_bin, "-nostdin", "-v", "error", "-y",
                        "-f", "lavfi", "-i", "color=c=blue:s=360x640:d=2.5:r=24",
                        "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=2.5",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(clip_p),
                    ],
                    check=True,
                )
            subprocess.run(
                [ffmpeg_bin, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=880:duration=1.0", str(dub)],
                check=True,
            )
            subprocess.run(
                [ffmpeg_bin, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=0.3", str(sfx)],
                check=True,
            )
            real_cmd, _ = build_episode_ffmpeg_args(
                ffmpeg=ffmpeg_bin,
                clips=[
                    EpisodeClipSpec(path=c1, duration_sec=2.5, has_audio=True, trim_start=0.0, trim_end=1.8, l_cut_sec=0.25),
                    EpisodeClipSpec(path=c2, duration_sec=2.5, has_audio=True, trim_start=0.4, trim_end=2.2, j_cut_sec=0.25),
                ],
                output_path=out,
                width=360,
                height=640,
                fps=24.0,
                fx_events=[
                    EpisodeFxSpec(kind="shake", start_sec=1.6, duration_sec=0.25, intensity=1.0),
                    EpisodeFxSpec(kind="flash_white", start_sec=1.8, duration_sec=0.12, intensity=0.9),
                    EpisodeFxSpec(kind="punch_zoom", start_sec=2.2, duration_sec=0.3, intensity=1.0),
                ],
                dub_tracks=[
                    EpisodeDubSpec(path=dub, start_sec=1.9, duration_sec=1.0, volume=1.0, replace_mode="mute_original"),
                ],
                sfx_tracks=[EpisodeSfxSpec(path=sfx, start_sec=1.6, volume=0.9)],
                audio_limiter=True,
            )
            res = subprocess.run(real_cmd, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertTrue(out.is_file() and out.stat().st_size > 1000)
            self.assertIn(b"ftyp", out.read_bytes()[:16])

    def test_drawtext_balanced_wrap_avoids_leading_punctuation_and_uses_outline_shadow(self) -> None:
        line = "从你把杯子转了半圈开始，我就换掉了桌上的U盘。"
        filt = build_drawtext_filter(
            EpisodeOverlaySpec(kind="text", text=line, start_sec=0.0, end_sec=3.8, position="bottom", font_size=40),
            font_path=None,
            video_height=1344,
            video_width=768,
        )
        self.assertNotIn("box=1", filt)
        self.assertIn("borderw=3", filt)
        self.assertIn("shadowcolor=", filt)
        self.assertIn("line_spacing=8", filt)
        text_part = filt.split("text='", 1)[1].split("':fontsize=", 1)[0]
        self.assertNotIn("\n", text_part)
        fs = int(filt.split("fontsize=", 1)[1].split(":", 1)[0])
        self.assertLessEqual(fs, 40)
        self.assertGreaterEqual(fs, 16)

        inner_f = build_drawtext_filter(
            EpisodeOverlaySpec(kind="inner_monologue", text=line, start_sec=0.0, end_sec=3.0, font_size=40),
            font_path=None,
            video_height=1344,
            video_width=768,
        )
        self.assertNotIn("box=1", inner_f)
        self.assertIn("fontcolor=#D8ECFF", inner_f)
        self.assertIn("borderw=3", inner_f)
        self.assertNotIn("\n", inner_f.split("text='", 1)[1].split("':fontsize=", 1)[0])

        # Extreme overflow (>42 CJK chars on 720px) still wraps safely without leading punctuation
        huge = "从你把杯子转了半圈开始，我就已经换掉了桌上那枚U盘，" * 3
        huge_f = build_drawtext_filter(
            EpisodeOverlaySpec(kind="text", text=huge, start_sec=0.0, end_sec=5.0, position="bottom", font_size=40),
            font_path=None,
            video_height=1280,
            video_width=720,
        )
        huge_text = huge_f.split("text='", 1)[1].split("':fontsize=", 1)[0]
        huge_lines = huge_text.split("\n")
        self.assertGreaterEqual(len(huge_lines), 2)
        for seg_line in huge_lines[1:]:
            self.assertNotIn(seg_line[0], "。，、！？；：”’》）】,.!?;:)]}")

    def test_build_story_ass_keeps_dialogue_single_line_with_autofit(self) -> None:
        from backend.domains.packages.story_video_compose import SubtitleCue, build_story_ass

        line = "从你把杯子转了半圈开始，我就换掉了桌上的U盘。"
        ass = build_story_ass(
            [SubtitleCue(start=0.0, end=3.8, text=line)],
            width=768,
            height=1344,
            subtitle_cfg={"position": "bottom", "size": "medium"},
        )
        dlg = [ln for ln in ass.splitlines() if ln.startswith("Dialogue:")][0]
        self.assertNotIn(r"\N", dlg)
        self.assertIn(r"{\fs", dlg)

    def test_hard_cut_audio_gets_micro_fades_and_auto_trim_triggers_nle(self) -> None:
        self.assertTrue(needs_nle_pipeline({
            "segments": [{"runId": "r1", "autoTrimSpeechTail": True}],
        }))
        cmd, _dur = build_episode_ffmpeg_args(
            ffmpeg="ffmpeg",
            clips=[
                EpisodeClipSpec(path=Path("s01.mp4"), duration_sec=3.04, has_audio=True, trim_start=0.0, trim_end=2.0),
                EpisodeClipSpec(path=Path("s02.mp4"), duration_sec=3.04, has_audio=True, trim_start=0.0, trim_end=1.6),
            ],
            output_path=Path("out.mp4"),
            width=768,
            height=1344,
            fps=24.0,
            keep_original_audio=True,
            audio_limiter=False,
        )
        fc = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("afade=t=in:st=0:d=0.015", fc)
        self.assertIn("afade=t=out:st=1.985:d=0.015", fc)
        self.assertIn("afade=t=out:st=1.585:d=0.015", fc)

        polished_cmd, _dur2 = build_episode_ffmpeg_args(
            ffmpeg="ffmpeg",
            clips=[EpisodeClipSpec(path=Path("s01.mp4"), duration_sec=3.04, has_audio=True)],
            output_path=Path("out.mp4"),
            width=768,
            height=1344,
            fps=24.0,
            keep_original_audio=True,
            audio_limiter=True,
        )
        pfc = polished_cmd[polished_cmd.index("-filter_complex") + 1]
        self.assertIn("highpass=f=75", pfc)
        self.assertIn("acompressor=", pfc)
        self.assertIn("alimiter=limit=0.794:attack=1:release=50:level=false", pfc)

    def test_room_tone_and_bgm_sidechain_ducking(self) -> None:
        self.assertTrue(needs_nle_pipeline({
            "segments": [{"runId": "r1"}],
            "roomTone": "tension_drone",
        }))
        cmd, _dur = build_episode_ffmpeg_args(
            ffmpeg="ffmpeg",
            clips=[EpisodeClipSpec(path=Path("s01.mp4"), duration_sec=3.04, has_audio=True)],
            output_path=Path("out.mp4"),
            width=768,
            height=1344,
            fps=24.0,
            keep_original_audio=True,
            bgm_path=Path("bgm.wav"),
            bgm_volume=0.25,
            room_tone="tension_drone",
            audio_limiter=True,
        )
        fc = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("anoisesrc=", fc)
        self.assertIn("[aroom]", fc)
        self.assertIn("asplit=2[adlg_main][adlg_sc]", fc)
        self.assertIn("sidechaincompress=", fc)
        self.assertIn("[abgm_duck]", fc)

    def test_align_subtitle_slots_all_three_cases(self) -> None:
        from backend.domains.packages.segment_audio import align_subtitle_slots

        # Case 1: beat-hint windows exclude trailing silent push-seal Foley island (6.94, 7.84)
        s01_islands = [(1.16, 2.17), (2.89, 3.49), (4.2, 5.73), (6.94, 7.84)]
        s01_items = [
            {"text": "这印章的裂纹不对。", "hintStartSec": 0.0, "hintEndSec": 3.8},
            {"text": "这是昨晚失窃的母印。", "hintStartSec": 3.8, "hintEndSec": 6.5},
        ]
        s01_slots = align_subtitle_slots(0.0, 9.42, s01_items, s01_islands)
        self.assertEqual(s01_slots, [(1.16, 3.49), (4.2, 5.73)])

        # Case 2: acoustic islands without hints partition monotonically by character weight
        s04_islands = [(0.71, 2.23), (2.55, 2.88), (5.23, 6.01)]
        s04_items = [{"text": "你早就知道母印失窃了？"}, {"text": "对。"}]
        s04_slots = align_subtitle_slots(10.0, 16.58, s04_items, s04_islands)
        self.assertEqual(s04_slots, [(10.71, 12.88), (15.23, 16.01)])

        # Case 3: fallback to even split when no usable acoustic islands exist
        even_slots = align_subtitle_slots(0.0, 4.0, [{"text": "一"}, {"text": "二"}], [])
        self.assertEqual(even_slots, [(0.0, 1.95), (2.0, 3.95)])

        # Case 2 without beat hints: trailing Foley after >=0.90s gap is trimmed (s01)
        s01_no_hint = align_subtitle_slots(
            0.0,
            9.42,
            [{"text": "大半夜叫我，就看石头？"}, {"text": "这是昨晚失窃的母印。"}],
            s01_islands,
        )
        self.assertEqual(s01_no_hint, [(1.16, 3.49), (4.2, 5.73)])

        # Case 2 without beat hints: isolated leading transient click is dropped (s02)
        s02_islands = [
            (0.0, 0.26), (0.85, 1.65), (2.04, 2.90), (3.50, 4.13),
            (4.67, 5.61), (6.39, 7.72), (10.13, 10.65), (11.31, 12.25),
        ]
        s02_items = [
            {"text": "母印早封了，少拿假的唬我。"},
            {"text": "裂纹里，卡着你的指纹。"},
            {"text": "她连内芯裂纹都知道……"},
            {"text": "没证据，这话会害死你。"},
        ]
        s02_no_hint = align_subtitle_slots(0.0, 12.25, s02_items, s02_islands)
        # hard_end clamps the final cue 30ms before clip_end (12.25 - 0.03 = 12.22)
        self.assertEqual(s02_no_hint, [(0.85, 2.9), (3.5, 5.61), (6.39, 7.72), (10.13, 12.22)])

    def test_clip_gain_db_and_equal_power_audio_crossfade(self) -> None:
        cmd, total_dur = build_episode_ffmpeg_args(
            ffmpeg="ffmpeg",
            clips=[
                EpisodeClipSpec(path=Path("s01.mp4"), duration_sec=4.0, has_audio=True, trim_start=0.0, trim_end=3.0, gain_db=2.0),
                EpisodeClipSpec(path=Path("s02.mp4"), duration_sec=4.0, has_audio=True, trim_start=0.5, trim_end=3.5, gain_db=-1.5),
            ],
            output_path=Path("out.mp4"),
            width=768,
            height=1344,
            fps=24.0,
            keep_original_audio=True,
            audio_crossfade_sec=0.04,
            audio_limiter=False,
        )
        self.assertEqual(total_dur, 6.0)
        fc = cmd[cmd.index("-filter_complex") + 1]
        # Zero-drift video concat + adelay/amix audio overlap
        self.assertIn("concat=n=2:v=1:a=0[vcat]", fc)
        self.assertIn("amix=inputs=3:duration=first:dropout_transition=0:normalize=0[acat]", fc)
        self.assertIn("curve=qsin", fc)
        self.assertIn("atrim=start=0.000:end=3.020", fc)
        self.assertIn("atrim=start=0.480:end=3.500", fc)
        self.assertIn("adelay=2980|2980", fc)
        # Per-clip bounded linear gain: +2.0 dB ~= 1.259, -1.5 dB ~= 0.841
        self.assertIn("volume=1.259", fc)
        self.assertIn("volume=0.841", fc)


    def test_target_resolution_triggers_nle_and_cover_lanczos_scale(self) -> None:
        from backend.domains.packages import concat_backend

        plan = {
            "segments": [{"runId": "r1"}],
            "targetWidth": 1080,
            "targetHeight": 1920,
            "scaleMode": "cover",
            "audioLimiter": False,
        }
        self.assertTrue(needs_nle_pipeline(plan))
        self.assertEqual(concat_backend.unsupported_feature(plan), "targetResolution")

        cmd, _dur = build_episode_ffmpeg_args(
            ffmpeg="ffmpeg",
            clips=[EpisodeClipSpec(path=Path("s01.mp4"), duration_sec=3.0, has_audio=True)],
            output_path=Path("out.mp4"),
            width=1440,
            height=2560,
            fps=24.0,
            scale_mode="cover",
            audio_limiter=False,
        )
        fc = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("scale=1440:2560:force_original_aspect_ratio=increase:flags=lanczos,crop=1440:2560", fc)


if __name__ == "__main__":
    unittest.main()
