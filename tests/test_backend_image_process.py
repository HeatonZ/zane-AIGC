"""Tests for the host-side imageProcess branch of core.code.

Everything here runs in-process with Pillow and temporary run archives: no model,
no subprocess, no GPU, no production media and no network access.
"""
from __future__ import annotations

import asyncio
from hashlib import sha256
import math
from pathlib import Path
import tempfile
import unittest
from typing import Any
from uuid import uuid4

from PIL import Image, ImageDraw

import sys
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core.errors import ApiError
from backend.engine.archived_media import media_collection
from backend.engine.contracts import ProviderContext, resolve_gpu_mode
from backend.engine.providers.core import CodeWorkerProvider
from backend.engine.providers.image_process import (
    ImageProcessHost,
    parse_image_crop_plan,
)


DECLARATION = {"type": "image_process", "version": 1}
VIDEO_DECLARATION = {"type": "video_postprocess", "version": 2}
PLAN = {"operation": "image_crop", "targetWidth": 941, "targetHeight": 1672}
OUTPUT_PORTS = (
    {"key": "plan", "type": "json"},
    {"key": "images", "type": "image_list"},
)


def _plan(**overrides: Any) -> dict[str, Any]:
    return {**PLAN, **overrides}


class _FakeJsWorker:
    def __init__(self, outputs: dict[str, Any]) -> None:
        self.outputs = outputs
        self.calls: list[dict[str, Any]] = []

    async def invoke(self, method: str, payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        self.calls.append({"method": method, "payload": payload})
        return {"outputs": dict(self.outputs)}


class _FakeImageHost:
    def __init__(self) -> None:
        self.calls: list[tuple[dict[str, Any], Any]] = []

    async def execute(self, ctx: ProviderContext, declaration: dict[str, Any], plan: Any) -> dict[str, Any]:
        self.calls.append((declaration, plan))
        return media_collection("image", ["cropped.png"], ctx.run_id)


class PlanValidationTests(unittest.TestCase):
    def test_defaults_are_closed_and_centered(self) -> None:
        parsed = parse_image_crop_plan(PLAN)
        self.assertEqual(parsed["anchor"], {"x": 0.5, "y": 0.5})
        self.assertEqual(parsed["ratioTolerance"], 0.005)
        self.assertTrue(parsed["skipIfAspectMatches"])
        self.assertEqual(parsed["strategy"], "strict")

    def test_subject_first_strategy_is_explicit_and_unknown_values_fail(self) -> None:
        parsed = parse_image_crop_plan({**PLAN, "strategy": "subject_first"})
        self.assertEqual(parsed["strategy"], "subject_first")
        for invalid in ("best_effort", "", None, True):
            with self.subTest(strategy=invalid), self.assertRaises(ApiError) as raised:
                parse_image_crop_plan({**PLAN, "strategy": invalid})
            self.assertEqual(raised.exception.code, "INVALID_CODE_OUTPUT")

    def test_plan_field_whitelist_rejects_path_and_url_fields(self) -> None:
        for extra in ("sourcePath", "path", "url", "sourceUrl", "file"):
            with self.subTest(extra=extra), self.assertRaises(ApiError) as raised:
                parse_image_crop_plan({**PLAN, extra: "C:/secret/or/https://example.test/x.png"})
            self.assertEqual(raised.exception.code, "INVALID_CODE_OUTPUT")

    def test_invalid_protect_box_is_rejected(self) -> None:
        with self.assertRaises(ApiError) as raised:
            parse_image_crop_plan({**PLAN, "protectBox": {"x": 0.8, "y": 0, "width": 0.3, "height": 0.2}})
        self.assertEqual(raised.exception.code, "INVALID_CODE_OUTPUT")


class ImageProcessHostTests(unittest.TestCase):
    def _fixture(
        self,
        size: tuple[int, int],
        *,
        color: tuple[int, int, int] = (200, 120, 80),
        plan: dict[str, Any] | None = None,
        image_factory: Any | None = None,
    ) -> tuple[asyncio.Event, ProviderContext, ImageProcessHost, Path, Path]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        runs = root / "runs"
        run_id = uuid4()
        media_dir = runs / str(run_id) / "outputs" / "media"
        source = media_dir / "source.png"
        source.parent.mkdir(parents=True, exist_ok=True)
        if image_factory is None:
            image = Image.new("RGB", size, color)
        else:
            image = image_factory(size)
        image.save(source)
        ctx = ProviderContext(
            run_id=run_id,
            step_id="crop916",
            item_key="single",
            inputs={"images": media_collection("image", [source.name], run_id)},
            config={"code": "return {plan:{}}", "imageProcess": {"type": "image_process", "version": 1}},
            cancel_event=asyncio.Event(),
            output_ports=({"key": "plan", "type": "json"}, {"key": "images", "type": "image_list"}),
        )
        return ctx, ImageProcessHost(artifacts_root=runs), source, Path(tmp.name)

    def _published(self, ctx: ProviderContext, runs_root: Path, value: dict[str, Any]) -> Path:
        filename = value["items"][0]["filename"]
        return runs_root / str(ctx.run_id) / "outputs" / "media" / filename

    def _run(self, ctx: ProviderContext, host: ImageProcessHost, plan: dict[str, Any]) -> dict[str, Any]:
        return asyncio.run(host.execute(ctx, {"type": "image_process", "version": 1}, plan))

    def test_crops_and_scales_to_941x1672(self) -> None:
        ctx, host, _source, _root = self._fixture((1211, 1299))
        plan = {"operation": "image_crop", "targetWidth": 941, "targetHeight": 1672}
        result = self._run(ctx, host, plan)
        with Image.open(self._published(ctx, Path(host._artifacts_root), result)) as output:
            self.assertEqual(output.size, (941, 1672))

    def test_idempotent_ratio_keeps_original_bytes(self) -> None:
        ctx, host, source, _root = self._fixture((941, 1672))
        plan = {"operation": "image_crop", "targetWidth": 941, "targetHeight": 1672}
        result = self._run(ctx, host, plan)
        output = self._published(ctx, Path(host._artifacts_root), result)
        self.assertEqual(sha256(output.read_bytes()).digest(), sha256(source.read_bytes()).digest())

    def test_default_crop_moves_minimally_to_include_feasible_protect_box(self) -> None:
        def framed(size: tuple[int, int]) -> Image.Image:
            width, height = size
            image = Image.new("RGB", size, (255, 255, 255))
            ImageDraw.Draw(image).rectangle(
                (round(0.78 * width), round(0.1 * height), round(0.96 * width), round(0.3 * height)),
                fill=(0, 0, 0),
            )
            return image

        ctx, host, _source, _root = self._fixture((1211, 1299), image_factory=framed)
        plan = _plan(
            protectBox={"x": 0.78, "y": 0.1, "width": 0.18, "height": 0.2}
        )
        result = self._run(ctx, host, plan)
        with Image.open(self._published(ctx, Path(host._artifacts_root), result)) as output:
            self.assertEqual(output.size, (941, 1672))
            self.assertEqual(output.getpixel((850, 300)), (0, 0, 0))
            self.assertEqual(output.getpixel((100, 300)), (255, 255, 255))

    def test_default_crop_box_contains_protect_box_without_unnecessary_shift(self) -> None:
        parsed = parse_image_crop_plan(
            _plan(protectBox={"x": 0.78, "y": 0.1, "width": 0.18, "height": 0.2})
        )
        self.assertEqual(ImageProcessHost._crop_box(1211, 1299, parsed), (432, 0, 1163, 1299))

        centered = parse_image_crop_plan(
            {
                "operation": "image_crop",
                "targetWidth": 1000,
                "targetHeight": 1000,
                "protectBox": {"x": 0.4, "y": 0.4, "width": 0.2, "height": 0.2},
            }
        )
        self.assertEqual(ImageProcessHost._crop_box(2000, 1000, centered), (500, 0, 1500, 1000))

    def test_default_crop_stays_inside_source_at_both_edges(self) -> None:
        for protect_box, expected in (
            ({"x": 0.02, "y": 0.4, "width": 0.1, "height": 0.2}, (40, 0, 1040, 1000)),
            ({"x": 0.9, "y": 0.4, "width": 0.05, "height": 0.2}, (900, 0, 1900, 1000)),
        ):
            with self.subTest(protect_box=protect_box):
                parsed = parse_image_crop_plan(
                    {
                        "operation": "image_crop",
                        "targetWidth": 1000,
                        "targetHeight": 1000,
                        "protectBox": protect_box,
                    }
                )
                self.assertEqual(ImageProcessHost._crop_box(2000, 1000, parsed), expected)

    def test_explicit_anchor_remains_strict_when_protect_box_is_clipped(self) -> None:
        ctx, host, _source, _root = self._fixture((1211, 1299))
        plan = _plan(
            anchor={"x": 0.0, "y": 0.0},
            protectBox={"x": 0.78, "y": 0.1, "width": 0.18, "height": 0.2},
        )
        with self.assertRaises(ApiError) as raised:
            self._run(ctx, host, plan)
        self.assertEqual(raised.exception.code, "IMAGE_CROP_SUBJECT_CLIPPED")

    def test_protect_box_wider_than_target_crop_window_fails(self) -> None:
        ctx, host, _source, _root = self._fixture((1672, 941))
        plan = _plan(
            targetWidth=941,
            targetHeight=1672,
            protectBox={"x": 0.275, "y": 0.16, "width": 0.415, "height": 0.45},
        )
        with self.assertRaises(ApiError) as raised:
            self._run(ctx, host, plan)
        self.assertEqual(raised.exception.code, "IMAGE_CROP_SUBJECT_CLIPPED")
        run_dir = Path(host._artifacts_root) / str(ctx.run_id)
        self.assertEqual([item.name for item in (run_dir / "outputs" / "media").iterdir()], ["source.png"])
        self.assertEqual(list((run_dir / "image-process").iterdir()), [])

    def test_protect_box_too_tall_for_target_crop_window_fails(self) -> None:
        parsed = parse_image_crop_plan(
            {
                "operation": "image_crop",
                "targetWidth": 1000,
                "targetHeight": 1000,
                "protectBox": {"x": 0.2, "y": 0.2, "width": 0.2, "height": 0.6},
            }
        )
        with self.assertRaises(ApiError) as raised:
            ImageProcessHost._crop_box(800, 1600, parsed)
        self.assertEqual(raised.exception.code, "IMAGE_CROP_SUBJECT_CLIPPED")

    def test_subject_first_crops_infeasible_ratio_without_clipping_sample(self) -> None:
        def subject(size: tuple[int, int]) -> Image.Image:
            width, height = size
            image = Image.new("RGB", size, (255, 255, 255))
            left = math.ceil(0.275 * width)
            top = math.ceil(0.16 * height)
            right = math.ceil((0.275 + 0.415) * width) - 1
            bottom = math.ceil((0.16 + 0.45) * height) - 1
            ImageDraw.Draw(image).rectangle((left, top, right, bottom), fill=(210, 30, 40))
            return image

        ctx, host, _source, _root = self._fixture((1672, 941), image_factory=subject)
        plan = _plan(
            strategy="subject_first",
            anchor={"x": 0.5, "y": 0.5},
            protectBox={"x": 0.275, "y": 0.16, "width": 0.415, "height": 0.45},
        )
        result = self._run(ctx, host, plan)
        item = result["items"][0]
        self.assertEqual((item["width"], item["height"]), (695, 941))
        published = self._published(ctx, Path(host._artifacts_root), result)
        with Image.open(published) as output:
            self.assertEqual(output.size, (695, 941))
            self.assertEqual(output.getpixel((0, 200)), (255, 255, 255))
            self.assertEqual(output.getpixel((1, 200)), (210, 30, 40))
            self.assertEqual(output.getpixel((694, 200)), (210, 30, 40))
            self.assertEqual(output.getpixel((300, 151)), (210, 30, 40))

    def test_subject_first_resize_to_target_unifies_exact_ratio_without_stretching(self) -> None:
        ctx, host, _source, _root = self._fixture((1024, 1043))
        plan = _plan(
            strategy="subject_first",
            targetWidth=941,
            targetHeight=1672,
            resizeToTarget=True,
            protectBox={"x": 0.275, "y": 0.16, "width": 0.415, "height": 0.45},
        )
        result = self._run(ctx, host, plan)
        with Image.open(self._published(ctx, Path(host._artifacts_root), result)) as output:
            self.assertEqual(output.size, (941, 1672))
        self.assertEqual((result["items"][0]["width"], result["items"][0]["height"]), (941, 1672))

    def test_subject_first_crops_largest_exact_target_ratio_without_resize(self) -> None:
        ctx, host, _source, _root = self._fixture((1000, 1000))
        plan = _plan(strategy="subject_first", targetWidth=300, targetHeight=200)
        result = self._run(ctx, host, plan)
        with Image.open(self._published(ctx, Path(host._artifacts_root), result)) as output:
            self.assertEqual(output.size, (999, 666))
        self.assertEqual((result["items"][0]["width"], result["items"][0]["height"]), (999, 666))

    def test_subject_first_clamps_explicit_anchor_to_feasible_target_crop(self) -> None:
        ctx, host, _source, _root = self._fixture((2000, 1000))
        plan = _plan(
            strategy="subject_first",
            targetWidth=1000,
            targetHeight=1000,
            anchor={"x": 0.5, "y": 0.5},
            protectBox={"x": 0.78, "y": 0.1, "width": 0.18, "height": 0.2},
        )
        parsed = parse_image_crop_plan(plan)
        self.assertEqual(ImageProcessHost._crop_box(2000, 1000, parsed), (920, 0, 1920, 1000))
        result = self._run(ctx, host, plan)
        with Image.open(self._published(ctx, Path(host._artifacts_root), result)) as output:
            self.assertEqual(output.size, (1000, 1000))

    def test_subject_first_handles_exact_integer_subject_edges(self) -> None:
        parsed = parse_image_crop_plan(
            {
                "operation": "image_crop",
                "strategy": "subject_first",
                "targetWidth": 1,
                "targetHeight": 5,
                "anchor": {"x": 0.5, "y": 0.5},
                "protectBox": {"x": 0.1, "y": 0.5, "width": 0.2, "height": 0.01},
            }
        )
        self.assertEqual(ImageProcessHost._crop_box(1000, 1000, parsed), (100, 0, 300, 1000))

    def test_solid_source_has_no_black_border_or_overlay(self) -> None:
        ctx, host, _source, _root = self._fixture((1211, 1299), color=(200, 120, 80))
        result = self._run(ctx, host, PLAN)
        with Image.open(self._published(ctx, Path(host._artifacts_root), result)) as output:
            colors = output.convert("RGB").getcolors(maxcolors=2)
        self.assertIsNotNone(colors)
        assert colors is not None
        self.assertEqual(len(colors), 1)
        self.assertEqual(colors[0][1], (200, 120, 80))

    def test_transparent_source_is_composited_on_white(self) -> None:
        def transparent(size: tuple[int, int]) -> Image.Image:
            image = Image.new("RGBA", size, (0, 0, 0, 0))
            image.paste((220, 30, 40, 255), (size[0] // 4, size[1] // 3, size[0] * 3 // 4, size[1] * 2 // 3))
            return image

        ctx, host, _source, _root = self._fixture((400, 800), image_factory=transparent)
        result = self._run(ctx, host, PLAN)
        with Image.open(self._published(ctx, Path(host._artifacts_root), result)) as output:
            corners = [
                output.getpixel((0, 0)),
                output.getpixel((output.width - 1, 0)),
                output.getpixel((0, output.height - 1)),
                output.getpixel((output.width - 1, output.height - 1)),
            ]
        self.assertTrue(all(pixel == (255, 255, 255) for pixel in corners), corners)

    def test_external_url_locator_is_rejected(self) -> None:
        ctx, host, _source, _root = self._fixture((1211, 1299))
        ctx.inputs["images"]["items"][0]["locator"] = {
            "type": "url",
            "value": "https://example.test/source.png",
        }
        with self.assertRaises(ApiError) as raised:
            self._run(ctx, host, PLAN)
        self.assertEqual(raised.exception.code, "IMAGE_CROP_INPUT_INVALID")

    def test_icc_profile_is_preserved(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        runs = Path(tmp.name) / "runs"
        run_id = uuid4()
        media_dir = runs / str(run_id) / "outputs" / "media"
        media_dir.mkdir(parents=True)
        source = media_dir / "source.png"
        Image.new("RGB", (1211, 1299), (30, 60, 90)).save(source, icc_profile=b"fake-icc-profile")
        ctx = ProviderContext(
            run_id=run_id,
            step_id="crop916",
            item_key="single",
            inputs={"images": media_collection("image", [source.name], run_id)},
            config={"code": "return {plan:{}}", "imageProcess": DECLARATION},
            cancel_event=asyncio.Event(),
            output_ports=({"key": "images", "type": "image_list"},),
        )
        result = self._run(ctx, ImageProcessHost(artifacts_root=runs), PLAN)
        output = self._published(ctx, runs, result)
        with Image.open(output) as image:
            self.assertEqual(image.info.get("icc_profile"), b"fake-icc-profile")


class ProviderBranchTests(unittest.TestCase):
    def _ctx(self, config: dict[str, Any], ports: tuple[dict[str, Any], ...]) -> ProviderContext:
        return ProviderContext(
            run_id=uuid4(),
            step_id="crop916",
            item_key="single",
            inputs={},
            config={"code": "return {plan: {}}", **config},
            cancel_event=asyncio.Event(),
            output_ports=ports,
        )

    def test_image_process_stays_on_the_none_gpu_pool(self) -> None:
        provider = CodeWorkerProvider()
        self.assertEqual(resolve_gpu_mode(provider, {"imageProcess": DECLARATION}), "none")
        self.assertEqual(provider.gpu_mode_for({"imageProcess": DECLARATION}), "none")

    def test_dual_declarations_are_rejected(self) -> None:
        provider = CodeWorkerProvider(js_worker=_FakeJsWorker({"plan": PLAN}), image_process=_FakeImageHost())
        config = {"videoPostprocess": VIDEO_DECLARATION, "imageProcess": DECLARATION}
        with self.assertRaises(ApiError) as raised:
            asyncio.run(provider.validate_config({"code": "return {}", **config}))
        self.assertEqual(raised.exception.code, "INVALID_CODE_CONFIG")
        outcome = asyncio.run(provider.execute(self._ctx(config, ({"key": "images", "type": "image_list"},))))
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "INVALID_CODE_CONFIG")

    def test_host_fills_images_port_without_sandbox_media_output(self) -> None:
        plan = dict(PLAN)
        worker = _FakeJsWorker({"plan": plan})
        host = _FakeImageHost()
        provider = CodeWorkerProvider(js_worker=worker, image_process=host)
        ctx = self._ctx(
            {"imageProcess": DECLARATION},
            ({"key": "plan", "type": "json"}, {"key": "images", "type": "image_list"}),
        )
        outcome = asyncio.run(provider.execute(ctx))
        self.assertEqual(outcome.status, "completed")
        self.assertEqual(outcome.outputs["plan"], plan)
        self.assertEqual(outcome.outputs["images"]["items"][0]["filename"], "cropped.png")
        self.assertEqual(host.calls, [(DECLARATION, plan)])

    def test_missing_images_port_is_rejected(self) -> None:
        provider = CodeWorkerProvider(js_worker=_FakeJsWorker({"plan": PLAN}), image_process=_FakeImageHost())
        outcome = asyncio.run(provider.execute(self._ctx({"imageProcess": DECLARATION}, ({"key": "plan", "type": "json"},))))
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "INVALID_CODE_CONFIG")


if __name__ == "__main__":
    unittest.main()
