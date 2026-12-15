"""Isolated Python runtime contract checks for the single-call video prompt rewrite.

Uses the real WorkflowExecutor with the real restricted Bun code worker; only the
network LLM and media providers are fixtures. No real model, GPU, database or
production API is accessed. These are transport-boundary fixtures, not evidence
of model quality.

New contract: one direct LLM call returns the complete H3 prompt and every
generation branch consumes that text verbatim. Because the script validator is
gone, any non-empty model text — including refusal text or JSON-looking text —
reaches the generation provider unchanged and is no longer blocked by a script.
The real empty-text boundary stays covered by the DirectLlmProvider tests.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import unittest
from uuid import uuid4

from backend.engine.archived_media import media_collection
from backend.engine.contracts import ExternalReceiptState, ProviderContext, ProviderOutcome, ProviderRegistry
from backend.engine.executor import WorkflowExecutor
from backend.engine.providers.core import CodeWorkerProvider, DirectLlmProvider
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.js_worker.client import BunJsWorkerClient

H3_PROMPT = (
    "subject_definitions:\n<Picture 1> is the supplied scene reference.\n"
    "<Video 1> is the supplied camera reference.\n<Audio 1> is the supplied voice reference.\n\n"
    "summary:\nA bird lands, then flies away.\n\n"
    "retention_analysis:\n<Picture 1> keeps the scene layout.\n"
    "<Video 1> keeps the camera motion.\n<Audio 1> conditions the voice only.\n\n"
    "detailed_description:\n[Shot 1] A bird lands on the branch.\n"
    "[Shot 2] At 00:03.000, the bird flies away.\n\n"
    "overall_soundscape:\nWing beats and leaves.\n\n"
    "non_diegetic_music:\nNone"
)


class _FixtureLlm:
    capability_id = "core.llm"
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.rendered: list[str] = []
        self.configs: list[dict] = []

    async def validate_config(self, config):
        assert config["outputMode"] == "text"
        assert config["retries"] == 0
        assert isinstance(config["systemPrompt"], str) and config["systemPrompt"].strip()
        self.configs.append(config)

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        rendered = DirectLlmProvider._render_template(ctx.config["promptTemplate"], ctx.inputs)
        assert "{{" not in rendered and "legacy" not in rendered
        self.rendered.append(rendered)
        # core.llm text mode: the raw text is assigned to the only text port.
        ports = [port for port in ctx.output_ports if isinstance(port, dict) and port.get("type") in {"text", "string"}]
        assert len(ports) == 1, "text mode needs exactly one text output port"
        return ProviderOutcome(
            status="completed",
            outputs={str(ports[0]["key"]): self.reply},
            receipt_state=ExternalReceiptState.COMPLETED,
        )


class _FixtureMedia:
    external_receipt_required = False
    gpu_mode = "none"

    def __init__(self, capability_id: str, name: str) -> None:
        self.capability_id = capability_id
        self.name = name
        self.calls: list[ProviderContext] = []

    async def validate_config(self, config):
        pass

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        self.calls.append(ctx)
        return ProviderOutcome(
            status="completed",
            outputs={"result": media_collection("video", [f"{self.name}.mp4"], ctx.run_id)},
            receipt_state=ExternalReceiptState.COMPLETED,
        )


class VideoPromptTextRuntimeTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parent.parent / "examples/scenes/video-prompt-text.json"
        cls.snapshot = json.loads(path.read_text(encoding="utf8"))
        cls.workflow = cls.snapshot["workflow"]
        cls.steps = cls.workflow["steps"]
        cls.params = cls.steps[0]
        cls.rewrite = cls.steps[1]
        cls.ids = [step["id"] for step in cls.steps]

    def test_chain_has_no_normalized_prompt_and_no_for_each(self):
        self.assertEqual(
            self.ids,
            [
                "tela_video_parameters",
                "h3_rewrite",
                "tela_storyboard_video",
                "tela_first_last_video",
                "tela_reference_video",
                "step_mul09e0j_3",
                "select_video_output",
            ],
        )
        self.assertNotIn("execution", self.rewrite)
        self.assertEqual(
            [port["key"] for port in self.rewrite["outputs"]],
            ["prompt"],
        )
        self.assertEqual(self.rewrite["outputs"][0]["type"], "text")
        self.assertEqual(self.rewrite["capabilityConfig"]["outputMode"], "text")
        for step in self.steps[2:6]:
            self.assertNotIn("shots", [port["key"] for port in step.get("inputs", [])], step["id"])
            self.assertIn("prompt", [port["key"] for port in step.get("inputs", [])], step["id"])

    async def _run(self, source_inputs: dict, reply: str = H3_PROMPT):
        llm = _FixtureLlm(reply)
        tela = _FixtureMedia("core.tela", "tela")
        comfy = _FixtureMedia("core.comfyui", "comfyui")
        registry = ProviderRegistry()
        registry.register(CodeWorkerProvider(js_worker=BunJsWorkerClient()))
        registry.register(llm)
        registry.register(tela)
        registry.register(comfy)
        store = MemoryRunStore()
        executor = WorkflowExecutor(store, registry, ResourceScheduler())
        workflow = {"steps": self.steps}
        await store.submit_run(
            run_id=uuid4(), project_key="local-video-text", scene_id="local",
            scene_version=None, owner_user_id=None, package_run_id=None,
            resumed_from_run_id=None, rerun_from_run_id=None, step_count=len(self.steps),
            max_reserved_credits=0, submission={"inputValues": source_inputs},
            snapshot={"workflow": workflow, "stepStates": {}},
        )
        claimed = await store.claim_next("local-video-text", uuid4(), 30)
        assert claimed is not None
        final = await asyncio.wait_for(executor.execute_claimed(claimed), 20)
        return final, llm, tela, comfy

    def _statuses(self, final) -> dict[str, str]:
        return {step_id: state["status"] for step_id, state in final.snapshot["stepStates"].items()}

    async def _assert_single_call(self, final, llm, tela, comfy, *, branch: str):
        self.assertEqual(final.status, "completed", getattr(final, "error_message", None))
        self.assertEqual(len(llm.rendered), 1)
        self.assertEqual(final.snapshot["stepStates"]["h3_rewrite"]["outputs"]["prompt"], llm.reply)
        statuses = self._statuses(final)
        for step_id in ("tela_storyboard_video", "tela_first_last_video", "tela_reference_video", "step_mul09e0j_3"):
            self.assertEqual(statuses[step_id], "completed" if step_id == branch else "skipped", step_id)
        self.assertEqual(statuses["select_video_output"], "completed")
        return tela, comfy

    async def test_storyboard_items_share_one_llm_call_and_one_global_timeline(self):
        final, llm, tela, comfy = await self._run(
            {
                "prompt": "",
                "shots": [{"prompt": "A bird lands.", "seconds": 3}, {"prompt": "It flies away.", "seconds": 4}],
                "mp": 1, "ratio": "16:9",
            },
        )
        await self._assert_single_call(final, llm, tela, comfy, branch="tela_storyboard_video")
        self.assertEqual(len(tela.calls), 1)
        self.assertEqual(len(comfy.calls), 0)
        request = json.loads(final.snapshot["stepStates"]["tela_video_parameters"]["outputs"]["request"])
        self.assertEqual(request["mode"], "storyboard")
        self.assertEqual(request["total_seconds"], 7)
        self.assertEqual([item["start_seconds"] for item in request["items"]], [0, 3])
        self.assertEqual([item["end_seconds"] for item in request["items"]], [3, 7])
        rendered = llm.rendered[0]
        self.assertIn("A bird lands.", rendered)
        self.assertIn("It flies away.", rendered)
        self.assertIn('"start_seconds":3', rendered.replace(" ", ""))
        inputs = tela.calls[0].inputs
        self.assertEqual(inputs["prompt"], H3_PROMPT)
        self.assertNotIn("shots", inputs)
        self.assertEqual(inputs["frames"], 175)
        self.assertEqual(inputs["size"], "1376x768")
        self.assertEqual(inputs["audio"], "generate")
        self.assertEqual(inputs["seed"], -1)

    async def test_single_prompt_without_media_takes_the_first_last_branch(self):
        final, llm, tela, comfy = await self._run(
            {"prompt": "A bird lands.", "time": 5, "mp": 1, "ratio": "16:9"},
        )
        await self._assert_single_call(final, llm, tela, comfy, branch="tela_first_last_video")
        self.assertEqual(len(tela.calls), 1)
        inputs = tela.calls[0].inputs
        self.assertEqual(inputs["prompt"], H3_PROMPT)
        self.assertNotIn("shots", inputs)
        self.assertEqual(inputs["frames"], 124)
        request = json.loads(final.snapshot["stepStates"]["tela_video_parameters"]["outputs"]["request"])
        self.assertEqual(request["mode"], "T2VA")
        self.assertEqual(request["total_seconds"], 5)
        self.assertEqual(request["items"][0]["end_seconds"], 5)

    async def test_reference_media_takes_the_tela_reference_branch(self):
        final, llm, tela, comfy = await self._run(
            {
                "prompt": "Use <Picture 1> and <Video 1>.", "time": 5, "mp": 1, "ratio": "16:9",
                "references": [{"kind": "image", "locator": {"type": "path", "value": "a.png"}}],
                "video_references": [{"kind": "video", "locator": {"type": "path", "value": "a.mp4"}}],
            },
        )
        await self._assert_single_call(final, llm, tela, comfy, branch="tela_reference_video")
        self.assertEqual(len(tela.calls), 1)
        inputs = tela.calls[0].inputs
        self.assertEqual(inputs["prompt"], H3_PROMPT)
        self.assertNotIn("shots", inputs)
        request = json.loads(final.snapshot["stepStates"]["tela_video_parameters"]["outputs"]["request"])
        self.assertEqual(request["mode"], "Ref2VA")
        self.assertEqual(request["refs"], ["<Picture 1>", "<Video 1>"])

    async def test_two_audio_references_take_the_comfyui_branch(self):
        final, llm, tela, comfy = await self._run(
            {
                "prompt": "Use <Audio 1> and <Audio 2>.", "time": 5, "mp": 1, "ratio": "16:9",
                "audio_references": [
                    {"kind": "audio", "locator": {"type": "path", "value": "a.wav"}},
                    {"kind": "audio", "locator": {"type": "path", "value": "b.wav"}},
                ],
            },
        )
        await self._assert_single_call(final, llm, tela, comfy, branch="step_mul09e0j_3")
        self.assertEqual(len(comfy.calls), 1)
        self.assertEqual(len(tela.calls), 0)
        inputs = comfy.calls[0].inputs
        self.assertEqual(inputs["prompt"], H3_PROMPT)
        bindings = {
            binding["key"]: binding["sourceRef"]
            for binding in self.steps[self.ids.index("step_mul09e0j_3")]["comfyui"]["bindings"]
            if binding.get("direction") == "input"
        }
        self.assertEqual(bindings["prompt"], "step.h3_rewrite.outputs.prompt")
        request = json.loads(final.snapshot["stepStates"]["tela_video_parameters"]["outputs"]["request"])
        self.assertEqual(request["refs"], ["<Audio 1>", "<Audio 2>"])

    async def test_model_text_is_no_longer_blocked_by_a_script_validator(self):
        # New contract: the script does not judge model output. Refusals and
        # JSON-looking text pass through verbatim; only the provider decides.
        for reply in ("I cannot help with that.", '{"items":[]}', "```json\n{}\n```"):
            final, llm, tela, comfy = await self._run(
                {"prompt": "A bird lands.", "time": 5, "mp": 1, "ratio": "16:9"},
                reply=reply,
            )
            self.assertEqual(final.status, "completed", getattr(final, "error_message", None))
            self.assertEqual(len(llm.rendered), 1)
            self.assertEqual(final.snapshot["stepStates"]["h3_rewrite"]["outputs"]["prompt"], reply)
            self.assertEqual(tela.calls[0].inputs["prompt"], reply)


if __name__ == "__main__":
    unittest.main()
