"""Isolated Python runtime contract checks for the text-only video prompt rewrite.

Uses the real restricted Bun code worker and WorkflowExecutor for_each. Only the
network LLM provider is replaced; no real model, GPU, database or production API
is accessed. These are transport-boundary fixtures, not evidence of model quality.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import unittest
from uuid import uuid4

from backend.engine.contracts import ExternalReceiptState, ProviderContext, ProviderOutcome, ProviderRegistry
from backend.engine.executor import WorkflowExecutor
from backend.engine.providers.core import CodeWorkerProvider, DirectLlmProvider
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.js_worker.client import BunJsWorkerClient


class _FixtureLlm:
    capability_id = "core.llm"
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.prompts: list[str] = []

    async def validate_config(self, config):
        assert config["outputMode"] == "text"

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        request = str(ctx.inputs["item"]["request"])
        rendered = DirectLlmProvider._render_template(ctx.config["promptTemplate"], ctx.inputs)
        assert request in rendered and "{{" not in rendered and "legacy" not in rendered
        self.prompts.append(request)
        return ProviderOutcome(
            status="completed",
            outputs={"reply": self.replies[len(self.prompts) - 1]},
            receipt_state=ExternalReceiptState.COMPLETED,
        )


def _prose(description: str) -> str:
    return (
        "integrated_multimodal_description:\n[Shot 1] " + description
        + "\n\noverall_soundscape: None\n\nnon_diegetic_music: None"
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
        cls.normalized = cls.steps[2]

    async def _run(self, source_inputs: dict, replies: list[str]):
        llm = _FixtureLlm(replies)
        registry = ProviderRegistry()
        registry.register(CodeWorkerProvider(js_worker=BunJsWorkerClient()))
        registry.register(llm)
        store = MemoryRunStore()
        executor = WorkflowExecutor(store, registry, ResourceScheduler())
        workflow = {"steps": [self.params, self.rewrite, self.normalized]}
        await store.submit_run(
            run_id=uuid4(), project_key="local-video-text", scene_id="local",
            scene_version=None, owner_user_id=None, package_run_id=None,
            resumed_from_run_id=None, rerun_from_run_id=None, step_count=3,
            max_reserved_credits=0, submission={"inputValues": source_inputs},
            snapshot={"workflow": workflow, "stepStates": {}},
        )
        claimed = await store.claim_next("local-video-text", uuid4(), 30)
        assert claimed is not None
        final = await asyncio.wait_for(executor.execute_claimed(claimed), 20)
        return final, llm

    async def test_each_shot_is_one_llm_call_and_text_gets_original_durations(self):
        result, llm = await self._run(
            {"prompt": "", "shots": [{"prompt": "A bird lands.", "seconds": 3}, {"prompt": "It flies.", "seconds": 4}], "time": 5, "mp": 1, "ratio": "16:9"},
            [_prose("A bird lands."), _prose("It flies.")],
        )
        self.assertEqual(result.status, "completed", getattr(result, "error_message", None))
        self.assertEqual(len(llm.prompts), 2)
        self.assertEqual([json.loads(prompt)["items"][0]["seconds"] for prompt in llm.prompts], [3, 4])
        outputs = result.snapshot["stepStates"]["normalized_prompt"]["outputs"]
        self.assertEqual([shot["seconds"] for shot in outputs["shots"]], [3, 4])
        self.assertIn("It flies.", outputs["prompt"])
        rendered = DirectLlmProvider._render_template(self.rewrite["promptTemplate"], {"item": {"request": llm.prompts[0]}})
        self.assertIn("A bird lands.", rendered)
        self.assertNotIn("{{", rendered)

    async def test_first_last_alignment_and_no_extra_model_calls(self):
        result, llm = await self._run(
            {"prompt": "Bird lands.", "time": 5, "mp": 1, "ratio": "16:9", "first_frame": ["a"], "last_frame": ["b"]},
            [_prose("Bird lands.")],
        )
        self.assertEqual(result.status, "completed", getattr(result, "error_message", None))
        prompt = result.snapshot["stepStates"]["normalized_prompt"]["outputs"]["prompt"]
        self.assertIn("<Picture 1> is the first frame of [Shot 1] at 0.00 seconds.", prompt)
        self.assertIn("<Picture 2> is the final frame of [Shot 1] at 5.00 seconds.", prompt)
        self.assertEqual(len(llm.prompts), 1)

    async def test_refusal_reply_is_rejected_before_normalized_outputs(self):
        result, llm = await self._run(
            {"prompt": "", "shots": [{"prompt": "A bird lands.", "seconds": 3}, {"prompt": "It flies.", "seconds": 4}], "time": 5, "mp": 1, "ratio": "16:9"},
            ["I cannot help with that.", _prose("It flies.")],
        )
        self.assertEqual(result.status, "failed")
        self.assertEqual(len(llm.prompts), 2)  # no failure until the normative code validator runs
        state = result.snapshot["stepStates"]["normalized_prompt"]
        self.assertEqual(state["status"], "failed")
        self.assertNotIn("outputs", state)


if __name__ == "__main__":
    unittest.main()
