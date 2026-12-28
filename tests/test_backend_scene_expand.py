"""Unit and integration tests for compile-time nested scene expansion (`kind: "scene"`)."""
from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
import unittest
from uuid import uuid4

from backend.core.errors import ApiError
from backend.engine.contracts import ProviderContext, ProviderOutcome, ProviderRegistry
from backend.engine.executor import WorkflowExecutor
from backend.engine.scene_expand import expand_workflow_scenes
from backend.engine.scheduler import ResourceScheduler


@dataclass
class _FakeSceneDetail:
    sceneId: str
    name: str
    publishedVersion: int | None


@dataclass
class _FakeVersionDetail:
    sceneId: str
    version: int
    snapshot: dict[str, Any]


class _FakeSceneService:
    def __init__(self, scenes: dict[str, tuple[int | None, dict[int, dict[str, Any]]]]) -> None:
        self._scenes = scenes

    async def get_scene(self, scene_id: str) -> _FakeSceneDetail:
        if scene_id not in self._scenes:
            raise ApiError(404, "SCENE_NOT_FOUND", f"not found: {scene_id}")
        pub, _ = self._scenes[scene_id]
        return _FakeSceneDetail(sceneId=scene_id, name=scene_id, publishedVersion=pub)

    async def get_version(self, scene_id: str, version: int) -> _FakeVersionDetail:
        if scene_id not in self._scenes or version not in self._scenes[scene_id][1]:
            raise ApiError(404, "VERSION_NOT_FOUND", f"not found: {scene_id} v{version}")
        return _FakeVersionDetail(sceneId=scene_id, version=version, snapshot={"workflow": self._scenes[scene_id][1][version]})


class _MockProvider:
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self, cap_id: str, fn) -> None:
        self.capability_id = cap_id
        self._fn = fn

    async def validate_config(self, config: dict[str, Any]) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        return await self._fn(ctx)


class _InMemoryRunStore:
    def __init__(self) -> None:
        self.final_status: str | None = None
        self.final_snapshot: dict[str, Any] = {}
        self.final_error: dict[str, Any] | None = None

    async def get_run(self, run_id):
        return None

    async def is_cancelled(self, run_id) -> bool:
        return False

    async def renew_lease(self, *args, **kwargs):
        return True

    async def begin_external_submit(self, run_id, step_id, item_key, *, provider, payload):
        return True, None

    async def complete_external_submit(self, *args, **kwargs):
        return None

    async def fail_external_submit(self, *args, **kwargs):
        return None

    async def update_external_receipt(self, *args, **kwargs):
        return None

    async def save_progress(self, *args, **kwargs):
        if "run_snapshot" in kwargs:
            self.final_snapshot = kwargs["run_snapshot"]
        return None

    async def finalize_run(self, run_id, claim_token, *, status, actual_charged_credits, output_count, run_snapshot, error_payload=None):
        self.final_status = status
        self.final_snapshot = run_snapshot
        self.final_error = error_payload
        return SimpleNamespace(status=status, snapshot=run_snapshot, error=error_payload, settled_credits=actual_charged_credits, output_count=output_count)


class TestSceneExpand(unittest.IsolatedAsyncioTestCase):
    async def test_single_scene_expands_and_removes_wrapper(self) -> None:
        child_wf = {
            "sceneId": "child_gen",
            "inputs": [
                {"key": "prompt", "type": "text", "required": True},
                {"key": "ratio", "type": "select", "required": True, "defaultValue": "1:1"},
                {"key": "provider", "type": "select", "required": True, "defaultValue": "auto"},
            ],
            "steps": [
                {
                    "id": "primary",
                    "name": "主生成",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "inputs": [
                        {"key": "prompt", "sourceRef": "input.prompt"},
                        {"key": "ratio", "sourceRef": "input.ratio"},
                    ],
                    "outputs": [{"key": "img", "type": "text"}],
                    "startCondition": {
                        "match": "all",
                        "rules": [
                            {"id": "r1", "leftRef": "input.provider", "operator": "not_equals", "valueSource": "literal", "rightValue": "local"}
                        ],
                    },
                    "fallback": {"on": "definite_failure", "stepId": "backup", "errorCodes": ["FAIL"]},
                },
                {
                    "id": "backup",
                    "name": "备用生成",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "inputs": [{"key": "prompt", "sourceRef": "input.prompt"}],
                    "outputs": [{"key": "img", "type": "text"}],
                    "startCondition": {
                        "match": "all",
                        "rules": [
                            {"id": "r2", "leftRef": "input.provider", "operator": "equals", "valueSource": "literal", "rightValue": "local"}
                        ],
                    },
                },
                {
                    "id": "merge",
                    "name": "合并结果",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "inputs": [
                        {"key": "a", "sourceRef": "step.primary.outputs.img"},
                        {"key": "b", "sourceRef": "step.backup.outputs.img"},
                    ],
                    "outputs": [{"key": "out", "type": "text"}],
                },
            ],
            "outputs": [{"key": "result", "type": "text", "sourceRef": "step.merge.outputs.out"}],
        }
        parent_wf = {
            "sceneId": "parent_story",
            "inputs": [{"key": "ratio", "type": "select", "required": True}],
            "steps": [
                {
                    "id": "writer",
                    "name": "写提示词",
                    "kind": "capability",
                    "capabilityId": "core.llm",
                    "inputs": [],
                    "outputs": [{"key": "prompt", "type": "text"}],
                },
                {
                    "id": "call_child",
                    "name": "调用生图",
                    "kind": "scene",
                    "scene": {"sceneId": "child_gen"},
                    "inputs": [
                        {"key": "prompt", "sourceRef": "step.writer.outputs.prompt"},
                        {"key": "ratio", "sourceRef": "input.ratio"},
                        {"key": "provider", "valueSource": "literal", "literalValue": "auto"},
                    ],
                    "outputs": [{"key": "result", "type": "text"}],
                },
                {
                    "id": "post",
                    "name": "后处理",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "inputs": [{"key": "img", "sourceRef": "step.call_child.outputs.result"}],
                    "outputs": [{"key": "final", "type": "text"}],
                },
            ],
            "outputs": [{"key": "final_img", "type": "text", "sourceRef": "step.call_child.outputs.result"}],
        }
        svc = _FakeSceneService({"child_gen": (1, {1: child_wf})})
        expanded = await expand_workflow_scenes(parent_wf, scene_service=svc, parent_scene_id="parent_story")
        step_ids = [s["id"] for s in expanded["steps"]]
        # Wrapper step "call_child" must be completely gone!
        self.assertEqual(step_ids, ["writer", "call_child__primary", "call_child__backup", "call_child__merge", "post"])
        primary = expanded["steps"][1]
        self.assertEqual(primary["inputs"][0]["sourceRef"], "step.writer.outputs.prompt")
        self.assertEqual(primary["inputs"][1]["sourceRef"], "input.ratio")
        self.assertEqual(primary["startCondition"]["rules"][0]["leftValueSource"], "literal")
        self.assertEqual(primary["startCondition"]["rules"][0]["leftValue"], "auto")
        self.assertEqual(primary["fallback"]["stepId"], "call_child__backup")
        # Downstream step & workflow output rewritten directly to call_child__merge.outputs.out
        self.assertEqual(expanded["steps"][4]["inputs"][0]["sourceRef"], "step.call_child__merge.outputs.out")
        self.assertEqual(expanded["outputs"][0]["sourceRef"], "step.call_child__merge.outputs.out")

    async def test_for_each_scene_expands_and_executes_with_per_item_fallback(self) -> None:
        child_wf = {
            "sceneId": "img_gen",
            "inputs": [
                {"key": "prompt", "type": "text", "required": True},
                {"key": "ratio", "type": "select", "required": True},
                {"key": "provider", "type": "select", "required": True, "defaultValue": "auto"},
            ],
            "steps": [
                {
                    "id": "primary",
                    "name": "主生图",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "inputs": [{"key": "prompt", "sourceRef": "input.prompt"}],
                    "outputs": [{"key": "img", "type": "text"}],
                    "fallback": {"on": "definite_failure", "stepId": "local_fb", "errorCodes": ["PRIMARY_FAIL"]},
                },
                {
                    "id": "local_fb",
                    "name": "本地回退",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "inputs": [{"key": "prompt", "sourceRef": "input.prompt"}],
                    "outputs": [{"key": "img", "type": "text"}],
                    "startCondition": {
                        "match": "all",
                        "rules": [
                            {"id": "only_local", "leftRef": "input.provider", "operator": "equals", "valueSource": "literal", "rightValue": "local"}
                        ],
                    },
                },
                {
                    "id": "crop916",
                    "name": "裁 9:16",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "inputs": [{"key": "img", "sourceRef": "step.primary.outputs.img"}],
                    "outputs": [{"key": "img", "type": "text"}],
                    "startCondition": {
                        "match": "all",
                        "rules": [
                            {"id": "r916", "leftRef": "input.ratio", "operator": "contains", "valueSource": "literal", "rightValue": "9:16"}
                        ],
                    },
                },
                {
                    "id": "final",
                    "name": "汇总单张",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "inputs": [
                        {"key": "a", "sourceRef": "step.primary.outputs.img"},
                        {"key": "b", "sourceRef": "step.local_fb.outputs.img"},
                    ],
                    "outputs": [{"key": "images", "type": "text"}],
                },
            ],
            "outputs": [{"key": "result", "type": "text", "sourceRef": "step.final.outputs.images"}],
        }
        parent_wf = {
            "sceneId": "storyboard",
            "inputs": [{"key": "ratio", "type": "select", "required": True}],
            "steps": [
                {
                    "id": "prep",
                    "name": "准备提示词",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "inputs": [],
                    "outputs": [{"key": "prompts", "type": "json"}],
                },
                {
                    "id": "gen_boards",
                    "name": "生成分镜图",
                    "kind": "scene",
                    "scene": {"sceneId": "img_gen"},
                    "execution": {"mode": "for_each", "sourceRef": "step.prep.outputs.prompts", "maxConcurrency": 1},
                    "inputs": [
                        {"key": "prompt", "sourceRef": "item"},
                        {"key": "ratio", "sourceRef": "input.ratio"},
                        {"key": "provider", "valueSource": "literal", "literalValue": "auto"},
                    ],
                    "outputs": [{"key": "result", "type": "text"}],
                },
            ],
            "outputs": [{"key": "images", "type": "text", "sourceRef": "step.gen_boards.outputs.result"}],
        }
        svc = _FakeSceneService({"img_gen": (1, {1: child_wf})})
        expanded = await expand_workflow_scenes(parent_wf, scene_service=svc, parent_scene_id="storyboard")
        self.assertNotIn("gen_boards", [s["id"] for s in expanded["steps"]])

        async def mock_code(ctx: ProviderContext) -> ProviderOutcome:
            if ctx.step_id == "prep":
                return ProviderOutcome(status="completed", outputs={"prompts": ["p0_ok", "p1_fail"]})
            if ctx.step_id == "gen_boards__primary":
                if ctx.inputs.get("prompt") == "p1_fail":
                    return ProviderOutcome(status="failed", error_code="PRIMARY_FAIL", error_message="boom")
                return ProviderOutcome(status="completed", outputs={"img": f"primary:{ctx.inputs['prompt']}"})
            if ctx.step_id == "gen_boards__local_fb":
                return ProviderOutcome(status="completed", outputs={"img": f"local:{ctx.inputs['prompt']}"})
            if ctx.step_id == "gen_boards__final":
                chosen = ctx.inputs.get("a") or ctx.inputs.get("b")
                return ProviderOutcome(status="completed", outputs={"images": chosen})
            raise AssertionError(f"unexpected step {ctx.step_id}")

        reg = ProviderRegistry()
        reg.register(_MockProvider("core.code", mock_code))
        store = _InMemoryRunStore()
        executor = WorkflowExecutor(store, reg, ResourceScheduler())

        @dataclass
        class _Claimed:
            run_id: Any
            claim_token: str
            scene_id: str
            snapshot: dict[str, Any]
            submission: dict[str, Any]
            package_run_id: Any = None
            project_key: str = "default"
            owner_user_id: Any = None
            scene_version: Any = 1
            step_count: int = 5
            resumed_from_run_id: Any = None
            rerun_from_run_id: Any = None

        claimed = _Claimed(
            run_id=uuid4(),
            claim_token="tok",
            scene_id="storyboard",
            snapshot={"workflow": expanded, "stepStates": {}},
            submission={"inputValues": {"ratio": "16:9 (Widescreen)"}},
        )
        await executor.execute_claimed(claimed)
        self.assertEqual(store.final_status, "completed", str(store.final_error))
        states = store.final_snapshot["stepStates"]
        self.assertEqual(states["gen_boards__crop916"]["status"], "skipped")
        self.assertEqual(states["gen_boards__final"]["outputs"]["items"], [
            {"images": "primary:p0_ok"},
            {"images": "local:p1_fail"},
        ])

    async def test_for_each_nested_llm_prompt_template_preserves_declared_input(self) -> None:
        from backend.engine.providers.core import DirectLlmProvider

        child_wf = {
            "sceneId": "img_gen",
            "inputs": [{"key": "prompt", "type": "text", "required": True}],
            "steps": [
                {
                    "id": "local_prompt",
                    "name": "改写提示词",
                    "kind": "capability",
                    "capabilityId": "core.llm",
                    "inputs": [{"key": "prompt", "sourceRef": "input.prompt"}],
                    "promptTemplate": "用户原始需求：{{input.prompt}}",
                    "outputs": [{"key": "prompt", "type": "text"}],
                }
            ],
            "outputs": [{"key": "prompt", "type": "text", "sourceRef": "step.local_prompt.outputs.prompt"}],
        }
        parent_wf = {
            "sceneId": "assets",
            "inputs": [],
            "steps": [
                {
                    "id": "gen_assets",
                    "name": "批量生图",
                    "kind": "scene",
                    "scene": {"sceneId": "img_gen"},
                    "execution": {"mode": "for_each", "sourceRef": "input.items"},
                    "inputs": [{"key": "prompt", "sourceRef": "iteration.item.prompt"}],
                    "outputs": [{"key": "prompt", "type": "text"}],
                }
            ],
            "outputs": [],
        }
        svc = _FakeSceneService({"img_gen": (1, {1: child_wf})})
        expanded = await expand_workflow_scenes(parent_wf, scene_service=svc, parent_scene_id="assets")
        lp = expanded["steps"][0]
        self.assertEqual(lp["inputs"][0]["sourceRef"], "iteration.item.prompt")
        self.assertEqual(lp["promptTemplate"], "用户原始需求：{{input.prompt}}")
        self.assertEqual(
            DirectLlmProvider._render_template(lp["promptTemplate"], {"prompt": "宽刃长刀与断刃"}),
            "用户原始需求：宽刃长刀与断刃",
        )
        # Legacy already-expanded snapshot compatibility:
        self.assertEqual(
            DirectLlmProvider._render_template("用户原始需求：{{iteration.item.prompt}}", {"prompt": "宽刃长刀与断刃"}),
            "用户原始需求：宽刃长刀与断刃",
        )

    async def test_cycle_detection(self) -> None:
        wf_a = {
            "sceneId": "a",
            "inputs": [],
            "steps": [{"id": "s1", "name": "call b", "kind": "scene", "scene": {"sceneId": "b"}, "inputs": [], "outputs": []}],
            "outputs": [],
        }
        wf_b = {
            "sceneId": "b",
            "inputs": [],
            "steps": [{"id": "s2", "name": "call a", "kind": "scene", "scene": {"sceneId": "a"}, "inputs": [], "outputs": []}],
            "outputs": [],
        }
        svc = _FakeSceneService({"a": (1, {1: wf_a}), "b": (1, {1: wf_b})})
        with self.assertRaises(ApiError) as ctx:
            await expand_workflow_scenes(wf_a, scene_service=svc, parent_scene_id="a")
        self.assertEqual(ctx.exception.code, "NESTED_SCENE_CYCLE")


if __name__ == "__main__":
    unittest.main()


class IterationItemRefTests(unittest.TestCase):
    def test_resolve_ref_supports_iteration_item_and_nested_path(self) -> None:
        from backend.engine.executor import _resolve_ref

        self.assertEqual(_resolve_ref("iteration.item", {}, {}, None, "hello"), "hello")
        self.assertEqual(_resolve_ref("item", {}, {}, None, "hello"), "hello")
        self.assertEqual(
            _resolve_ref("iteration.item.prompt", {}, {}, None, {"prompt": "p1"}),
            "p1",
        )
        self.assertEqual(_resolve_ref("iteration.previous", {}, {}, "prev", None), "prev")
        self.assertTrue(_resolve_ref("iteration.hasPrevious", {}, {}, "prev", None))
        self.assertFalse(_resolve_ref("iteration.hasPrevious", {}, {}, None, None))
