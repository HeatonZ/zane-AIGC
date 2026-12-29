from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from backend.domains.packages.editing_plan import (
    canonical_json_bytes,
    editing_plan_sha256,
    validate_editing_plan,
    write_editing_plan_atomic,
)


def sample_plan() -> dict:
    return {
        "schema": "zane.editing_plan/v1",
        "planId": "ep012-s01-plan01",
        "origin": {
            "package": "drama_studio",
            "packageVersion": "3.8.2",
            "runId": "weijia-dub-s02-20261227-01",
        },
        "project": {
            "name": "ep012-s01",
            "dir": "E:/Data/hermes/business/aigc/jobs/ep012-s01/concat",
            "canvas": {
                "width": 1080, "height": 1920,
                "rateNum": 30, "rateDen": 1, "colorSpace": "sdr",
            },
        },
        "media": [
            {
                "id": "shot-01", "kind": "video", "path": "E:/media/shot-01.mp4",
                "sha256": "a" * 64, "duration": 3.0,
                "hasAudio": True, "audioStream": 1,
            },
            {
                "id": "tts-01", "kind": "audio", "path": "E:/media/tts-01.wav",
                "sha256": "b" * 64, "duration": 3.2,
            },
            {
                "id": "bed", "kind": "audio", "path": "E:/media/bed.wav",
                "sha256": "c" * 64, "duration": 42.0,
            },
        ],
        "clips": [{
            "media": "shot-01", "start": 0.0, "sourceIn": 0.0, "sourceOut": 3.0,
            "speed": 1.0, "audio": "detach", "volume": 1.0,
            "allowSpeedWithAudio": False,
        }],
        "audio": [
            {"id": "nar-01", "media": "tts-01", "start": 0.0, "volume": 1.0, "role": "narration"},
            {"id": "bed", "media": "bed", "start": 0.0, "volume": 0.398, "role": "bgm"},
        ],
        "captions": {
            "burn": True,
            "style": {
                "fontFamily": "Microsoft YaHei", "fontPath": "C:/Windows/Fonts/msyh.ttc",
                "fontSize": 0.032, "maxWidth": 0.9, "color": "#ffffff",
                "background": "#000000aa", "offsetY": 0.34,
            },
            "cues": [{"start": 0.2, "end": 1.2, "text": "第一句台词，\n第二行。"}],
        },
        "title": {
            "text": "标题甲\n副题", "start": 0.2, "end": 2.0,
            "style": {
                "fontFamily": "Microsoft YaHei", "fontPath": "C:/Windows/Fonts/msyh.ttc",
                "fontSize": 0.055, "maxWidth": 0.9,
            },
        },
        "export": {"output": "final.mp4", "codec": "h264", "crf": 20, "preset": "medium"},
    }


class EditingPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = sample_plan()
        self.environment = patch.dict(os.environ, {"CONCAT_MCP_ROOTS": ""})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def assert_rejected(self, plan: dict, field: str) -> None:
        for operation in (validate_editing_plan, canonical_json_bytes, editing_plan_sha256):
            with self.subTest(operation=operation.__name__):
                with self.assertRaisesRegex(ValueError, re.escape(field)):
                    operation(plan)
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            root = Path(directory)
            destination = root / "not-created" / "editing_plan.json"
            writing_plan = deepcopy(plan)
            project = writing_plan.get("project")
            if isinstance(project, dict) and project.get("dir") == sample_plan()["project"]["dir"]:
                project["dir"] = str(destination.parent)
            with self.assertRaisesRegex(ValueError, re.escape(field)):
                write_editing_plan_atomic(writing_plan, destination)
            self.assertEqual(list(root.iterdir()), [])

    def test_accepts_contract_sample_without_mutating_it(self) -> None:
        original = deepcopy(self.plan)
        self.assertIsNone(validate_editing_plan(self.plan))
        self.assertEqual(self.plan, original)
        self.assertEqual(set(self.plan), {
            "schema", "planId", "origin", "project", "media", "clips",
            "audio", "captions", "title", "export",
        })

    def test_accepts_only_contract_defaults_and_optional_omissions(self) -> None:
        del self.plan["origin"]["packageVersion"]
        del self.plan["project"]["canvas"]["colorSpace"]
        for field in ("sourceIn", "speed", "volume", "allowSpeedWithAudio"):
            del self.plan["clips"][0][field]
        for media in self.plan["media"]:
            del media["duration"]
        for audio in self.plan["audio"]:
            del audio["volume"]
        for field in ("fontSize", "maxWidth", "color", "background", "offsetY"):
            del self.plan["captions"]["style"][field]
        for field in ("fontSize", "maxWidth"):
            del self.plan["title"]["style"][field]
        self.plan["export"] = {}
        original = deepcopy(self.plan)
        self.assertIsNone(validate_editing_plan(self.plan))
        self.assertEqual(json.loads(canonical_json_bytes(self.plan)), original)
        del self.plan["captions"]
        del self.plan["title"]
        self.plan["audio"] = []
        self.plan["clips"][0]["audio"] = "mute"
        self.assertIsNone(validate_editing_plan(self.plan))

    def test_canonical_json_is_sorted_compact_utf8_and_hashes_those_bytes(self) -> None:
        expected = json.dumps(self.plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        actual = canonical_json_bytes(self.plan)
        self.assertEqual(actual, expected)
        self.assertTrue(actual.startswith(b'{"audio":'))
        self.assertIn("第一句台词，\\n第二行。".encode("utf-8"), actual)
        self.assertNotIn(b"\\u7b2c", actual)
        reordered = {key: self.plan[key] for key in reversed(self.plan)}
        self.assertEqual(canonical_json_bytes(reordered), expected)
        self.assertEqual(editing_plan_sha256(self.plan), hashlib.sha256(expected).hexdigest())
        reordered["planId"] = "another-plan"
        self.assertNotEqual(editing_plan_sha256(reordered), editing_plan_sha256(self.plan))

    def test_rejects_unknown_keys_at_every_object_level(self) -> None:
        paths = [
            (), ("origin",), ("project",), ("project", "canvas"),
            ("media", 0), ("clips", 0), ("audio", 0), ("captions",),
            ("captions", "style"), ("captions", "cues", 0),
            ("title",), ("title", "style"), ("export",),
        ]
        for path in paths:
            with self.subTest(path=path):
                plan = deepcopy(self.plan)
                target = plan
                for part in path:
                    target = target[part]
                target["unknown"] = True
                self.assert_rejected(plan, "unknown")

    def test_rejects_invented_clip_media_and_duration_fields(self) -> None:
        cases = [
            ((), "canvas"), ((), "duration"), (("project", "canvas"), "duration"),
            (("clips", 0), "clipId"), (("clips", 0), "mediaId"),
            (("clips", 0), "in"), (("clips", 0), "out"), (("clips", 0), "duration"),
            (("media", 0), "mediaId"), (("audio", 0), "duration"),
            (("title", "style"), "color"),
        ]
        for path, field in cases:
            with self.subTest(path=path, field=field):
                plan = deepcopy(self.plan)
                target = plan
                for part in path:
                    target = target[part]
                target[field] = 1
                self.assert_rejected(plan, field)

    def test_rejects_unknown_enums(self) -> None:
        cases = [
            (("schema",), "zane.editing_plan/v2"),
            (("project", "canvas", "colorSpace"), "hdr"),
            (("media", 0, "kind"), "image"), (("clips", 0, "audio"), "copy"),
            (("audio", 0, "role"), "voice"), (("export", "codec"), "h265"),
            (("export", "preset"), "turbo"),
        ]
        for path, value in cases:
            with self.subTest(path=path):
                plan = deepcopy(self.plan)
                target = plan
                for part in path[:-1]:
                    target = target[part]
                target[path[-1]] = value
                self.assert_rejected(plan, str(path[-1]))

    def test_accepts_constrained_origin_package_ids(self) -> None:
        for package in (
            "drama_studio", "story_video", "third_party_editor",
            "third.party-editor_1", "a", "A" + "0" * 127,
        ):
            with self.subTest(package=package):
                plan = deepcopy(self.plan)
                plan["origin"]["package"] = package
                self.assertIsNone(validate_editing_plan(plan))

    def test_accepts_third_party_origin_package_round_trip(self) -> None:
        self.plan["origin"]["package"] = "third_party_editor"
        original = deepcopy(self.plan)
        encoded = canonical_json_bytes(self.plan)
        decoded = json.loads(encoded.decode("utf-8"))
        self.assertEqual(decoded, original)
        self.assertIsNone(validate_editing_plan(decoded))
        self.assertEqual(canonical_json_bytes(decoded), encoded)
        self.assertEqual(editing_plan_sha256(decoded), hashlib.sha256(encoded).hexdigest())
        self.assertEqual(decoded["origin"]["package"], "third_party_editor")
        self.assertEqual(decoded["project"]["dir"], original["project"]["dir"])
        self.assertEqual(
            [(media["path"], media["sha256"]) for media in decoded["media"]],
            [(media["path"], media["sha256"]) for media in original["media"]],
        )

    def test_accepts_drama_episode_origin_package(self) -> None:
        self.plan["origin"]["package"] = "drama_episode"
        original = deepcopy(self.plan)
        self.assertIsNone(validate_editing_plan(self.plan))
        self.assertEqual(self.plan, original)
        self.assertEqual(json.loads(canonical_json_bytes(self.plan)), original)

    def test_rejects_invalid_origin_package_shapes(self) -> None:
        for value in (
            None, True, 1, ["drama_studio"], {"id": "drama_studio"},
            "", " ", "\t\n", " drama_studio", "drama_studio ", "drama studio",
            "a" * 129, "../drama_studio", "folders/drama_studio",
            "folders\\drama_studio", "/drama_studio", "C:\\drama_studio",
            ".hidden", "-leading", "_leading", "drama\n_studio",
            "drama\x00_studio", "drama\t_studio", "短剧包",
        ):
            with self.subTest(value=value):
                plan = deepcopy(self.plan)
                plan["origin"]["package"] = value
                self.assert_rejected(plan, "origin.package")

    def test_rejects_missing_required_keys(self) -> None:
        paths = [
            (field,) for field in ("schema", "planId", "origin", "project", "media", "clips", "audio", "export")
        ] + [
            ("origin", "package"), ("origin", "runId"), ("project", "name"),
            ("project", "dir"), ("project", "canvas"), ("project", "canvas", "rateDen"),
            ("media", 0, "id"), ("media", 0, "kind"), ("media", 0, "path"),
            ("media", 0, "sha256"), ("clips", 0, "media"), ("clips", 0, "start"),
            ("clips", 0, "sourceOut"), ("clips", 0, "audio"), ("audio", 0, "id"),
            ("audio", 0, "media"), ("audio", 0, "start"), ("audio", 0, "role"),
            ("captions", "burn"), ("captions", "style"), ("captions", "cues"),
            ("captions", "cues", 0, "text"), ("title", "text"), ("title", "style"),
        ]
        for path in paths:
            with self.subTest(path=path):
                plan = deepcopy(self.plan)
                target = plan
                for part in path[:-1]:
                    target = target[part]
                del target[path[-1]]
                self.assert_rejected(plan, str(path[-1]))

    def test_rejects_invalid_sha256(self) -> None:
        for value in (None, "", " ", "a" * 63, "a" * 65, "g" * 64, 123):
            with self.subTest(value=value):
                plan = deepcopy(self.plan)
                plan["media"][0]["sha256"] = value
                self.assert_rejected(plan, "sha256")
        self.plan["media"][0]["sha256"] = "A" * 64
        self.assertIsNone(validate_editing_plan(self.plan))

    def test_rejects_invalid_plan_ids_and_explicit_blank_optional_version(self) -> None:
        for value in (None, "", " ", "ep.01", "../ep01", "集01", 1):
            with self.subTest(value=value):
                plan = deepcopy(self.plan)
                plan["planId"] = value
                self.assert_rejected(plan, "planId")
        for value in (None, "", " ", 1):
            with self.subTest(version=value):
                plan = deepcopy(self.plan)
                plan["origin"]["packageVersion"] = value
                self.assert_rejected(plan, "packageVersion")

    def test_rejects_wrong_types_nonfinite_numbers_and_invalid_numeric_bounds(self) -> None:
        cases = [
            (("project", "canvas", "width"), True), (("project", "canvas", "height"), 0),
            (("project", "canvas", "rateNum"), 30.5), (("project", "canvas", "rateDen"), 0),
            (("media", 0, "duration"), float("inf")), (("media", 0, "hasAudio"), 1),
            (("media", 0, "audioStream"), -1), (("media", 0, "audioStream"), True),
            (("clips", 0, "start"), -0.1), (("clips", 0, "sourceIn"), -1),
            (("clips", 0, "sourceOut"), 0), (("clips", 0, "speed"), 0),
            (("clips", 0, "volume"), -1), (("clips", 0, "volume"), "1"),
            (("clips", 0, "allowSpeedWithAudio"), 1), (("audio", 0, "start"), -1),
            (("audio", 0, "volume"), float("nan")), (("captions", "burn"), 1),
            (("captions", "style", "fontSize"), 0), (("captions", "style", "maxWidth"), 1.1),
            (("captions", "style", "offsetY"), float("inf")),
            (("captions", "style", "color"), "not-a-color"),
            (("export", "crf"), True), (("export", "crf"), -1), (("export", "crf"), 52),
        ]
        for path, value in cases:
            with self.subTest(path=path, value=value):
                plan = deepcopy(self.plan)
                target = plan
                for part in path[:-1]:
                    target = target[part]
                target[path[-1]] = value
                self.assert_rejected(plan, str(path[-1]))
        for field in ("media", "clips", "audio"):
            plan = deepcopy(self.plan)
            plan[field] = {}
            self.assert_rejected(plan, field)

    def test_rejects_duplicate_ids_and_wrong_or_missing_media_references(self) -> None:
        self.plan["media"][1]["id"] = "shot-01"
        self.assert_rejected(self.plan, "media")
        plan = sample_plan()
        plan["audio"][1]["id"] = "nar-01"
        self.assert_rejected(plan, "audio")
        for field, reference in (("clips", "tts-01"), ("clips", "missing"), ("audio", "shot-01"), ("audio", "missing")):
            with self.subTest(field=field, reference=reference):
                plan = sample_plan()
                plan[field][0]["media"] = reference
                self.assert_rejected(plan, f"{field}[0].media")

    def test_keep_and_detach_require_audio_and_speed_requires_explicit_opt_in(self) -> None:
        for mode in ("keep", "detach"):
            for has_audio in (False, None):
                with self.subTest(mode=mode, has_audio=has_audio):
                    plan = sample_plan()
                    plan["clips"][0]["audio"] = mode
                    if has_audio is None:
                        del plan["media"][0]["hasAudio"]
                    else:
                        plan["media"][0]["hasAudio"] = has_audio
                    self.assert_rejected(plan, "audio")
            plan = sample_plan()
            plan["clips"][0].update(audio=mode, speed=1.12)
            self.assert_rejected(plan, "allowSpeedWithAudio")
            plan["clips"][0]["allowSpeedWithAudio"] = True
            self.assertIsNone(validate_editing_plan(plan))
        plan = sample_plan()
        plan["clips"][0].update(audio="mute", speed=1.12, volume=1.4142)
        del plan["media"][0]["hasAudio"]
        plan["media"][0]["audioStream"] = 0
        self.assertIsNone(validate_editing_plan(plan))

    def test_cues_must_be_nonempty_valid_and_inside_video_timeline(self) -> None:
        self.plan["captions"]["cues"] = []
        self.assert_rejected(self.plan, "cues")
        for cue in (
            {"start": -0.1, "end": 1.2, "text": "text"},
            {"start": 1.2, "end": 1.2, "text": "text"},
            {"start": 1.2, "end": 1.1, "text": "text"},
            {"start": 0, "end": 3.000001, "text": "text"},
            {"start": 0, "end": 1, "text": ""},
            {"start": 0, "end": 1, "text": "line\r\nline"},
        ):
            with self.subTest(cue=cue):
                plan = sample_plan()
                plan["captions"]["cues"] = [cue]
                self.assert_rejected(plan, "cues")
        self.plan = sample_plan()
        self.plan["captions"]["cues"][0]["end"] = 3.0
        self.assertIsNone(validate_editing_plan(self.plan))

    def test_cue_limit_is_inclusive_at_150(self) -> None:
        cue = {"start": 0, "end": 1, "text": "字幕"}
        self.plan["captions"]["cues"] = [deepcopy(cue) for _ in range(150)]
        self.assertIsNone(validate_editing_plan(self.plan))
        self.plan["captions"]["cues"].append(deepcopy(cue))
        self.assert_rejected(self.plan, "cues")

    def test_clip_limit_is_inclusive_at_60(self) -> None:
        clip = self.plan["clips"][0]
        self.plan["clips"] = [dict(clip, start=index * 0.5, sourceOut=0.5) for index in range(60)]
        self.assertIsNone(validate_editing_plan(self.plan))
        self.plan["clips"].append(dict(clip, start=30.0, sourceOut=0.5))
        self.assert_rejected(self.plan, "clips")
        self.plan["clips"] = []
        self.assert_rejected(self.plan, "clips")

    def test_duration_limit_and_cue_bounds_use_source_range_start_and_speed(self) -> None:
        self.plan["clips"][0].update(start=5, sourceIn=1, sourceOut=3, speed=2, audio="mute")
        self.plan["captions"]["cues"] = [{"start": 5, "end": 6, "text": "字幕"}]
        self.plan["title"].update(start=5, end=6)
        self.plan["audio"][0]["start"] = 5
        self.assertIsNone(validate_editing_plan(self.plan))
        self.plan["captions"]["cues"][0]["end"] = 6.000001
        self.assert_rejected(self.plan, "cues")
        plan = sample_plan()
        plan["clips"][0]["sourceOut"] = 60
        self.assertIsNone(validate_editing_plan(plan))
        plan["clips"][0]["sourceOut"] = 60.000001
        self.assert_rejected(plan, "clips")

    def test_audio_and_title_cannot_extend_past_video_timeline(self) -> None:
        self.plan["audio"][0]["start"] = 3.000001
        self.assert_rejected(self.plan, "audio[0].start")
        plan = sample_plan()
        plan["title"]["end"] = 3.000001
        self.assert_rejected(plan, "title.end")
        plan["title"] = [sample_plan()["title"], sample_plan()["title"]]
        self.assert_rejected(plan, "title")

    def test_non_ascii_text_requires_explicit_absolute_fonts(self) -> None:
        for field in ("captions", "title"):
            for font in ("fontFamily", "fontPath"):
                with self.subTest(field=field, font=font):
                    plan = sample_plan()
                    del plan[field]["style"][font]
                    self.assert_rejected(plan, font)
            plan = sample_plan()
            plan[field]["style"]["fontPath"] = "fonts/msyh.ttc"
            self.assert_rejected(plan, "fontPath")
        self.plan["captions"]["cues"][0]["text"] = "ASCII\ncaption"
        self.plan["captions"]["style"] = {}
        self.plan["title"]["text"] = "ASCII title"
        self.plan["title"]["style"] = {}
        self.assertIsNone(validate_editing_plan(self.plan))

    def test_rejects_relative_input_paths_and_escaping_export_output(self) -> None:
        self.plan["project"]["dir"] = "relative/concat"
        self.assert_rejected(self.plan, "project.dir")
        plan = sample_plan()
        plan["media"][0]["path"] = "relative/video.mp4"
        self.assert_rejected(plan, "path")
        for output in ("../final.mp4", "..\\final.mp4", "E:/final.mp4", "/final.mp4", "E:final.mp4"):
            with self.subTest(output=output):
                plan = sample_plan()
                plan["export"]["output"] = output
                self.assert_rejected(plan, "export.output")
        plan["export"]["output"] = "exports/final.mp4"
        self.assertIsNone(validate_editing_plan(plan))

    def test_atomic_write_returns_path_and_replaces_with_canonical_bytes(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            destination = Path(directory) / "job" / "editing_plan.json"
            self.plan["project"]["dir"] = str(destination.parent)
            result = write_editing_plan_atomic(self.plan, destination)
            self.assertEqual(result, str(destination.resolve()))
            expected = json.dumps(self.plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            self.assertEqual(destination.read_bytes(), expected)
            self.plan["planId"] = "replacement"
            write_editing_plan_atomic(self.plan, destination)
            self.assertEqual(json.loads(destination.read_bytes())["planId"], "replacement")
            self.assertEqual(list(destination.parent.iterdir()), [destination])

    def test_invalid_write_preserves_existing_file_and_leaves_no_temporary_file(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            destination = Path(directory) / "editing_plan.json"
            destination.write_bytes(b"original")
            self.plan["project"]["dir"] = directory
            del self.plan["media"][0]["sha256"]
            with self.assertRaisesRegex(ValueError, "sha256"):
                write_editing_plan_atomic(self.plan, destination)
            self.assertEqual(destination.read_bytes(), b"original")
            self.assertEqual(list(Path(directory).iterdir()), [destination])

    def test_failed_replace_preserves_existing_file_and_cleans_temporary_file(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            destination = Path(directory) / "editing_plan.json"
            destination.write_bytes(b"original")
            self.plan["project"]["dir"] = directory
            with patch("backend.domains.packages.editing_plan.os.replace", side_effect=OSError("replace failed")):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    write_editing_plan_atomic(self.plan, destination)
            self.assertEqual(destination.read_bytes(), b"original")
            self.assertEqual(list(Path(directory).iterdir()), [destination])

    def test_write_rejects_destination_outside_project_without_creating_directories(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            root = Path(directory)
            self.plan["project"]["dir"] = str(root / "job")
            with self.assertRaisesRegex(ValueError, "path"):
                write_editing_plan_atomic(self.plan, root / "other" / "editing_plan.json")
            self.assertEqual(list(root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
