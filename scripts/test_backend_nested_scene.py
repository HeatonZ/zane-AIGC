"""Unit tests for core.scene nested scene inline execution."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
import os
import shutil
import tempfile
from pathlib import Path
import unittest
from uuid import uuid4

from backend.core.errors import ApiError
from backend.domains.runs.models import SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.engine.contracts import (
    ExternalReceiptState,
    ProviderContext,
    ProviderOutcome,
    ProviderRegistry,
)
from backend.engine.executor import WorkflowExecutor
from backend.engine.providers.core import SceneProvider, TelaProvider
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.engine.tela_serve import TelaServeManager


class _FakeSceneService:
    """In-memory SceneService double implementing get_scene and get_version."""

    def __init__(self) -> None:
        self._scenes: dict[str, dict[str, Any]] = {}

    def register(self, scene_id: str, versions: dict[int, dict[str, Any]]) -> None:
        latest = max(versions) if versions else None
        self._scenes[scene_id] = {
            "publishedVersion": latest,
            "versions": dict(versions),
        }

    async def get_scene(self, scene_id: str) -> Any:
        entry = self._scenes.get(scene_id)
        if entry is None:
            raise ApiError(404, "SCENE_NOT_FOUND", f"场景 {scene_id} 不存在")
        return SimpleNamespace(sceneId=scene_id, name=scene_id, publishedVersion=entry["publishedVersion"])
    async def get_version(self, scene_id: str, version: int) -> Any:
        entry = self._scenes.get(scene_id)
        if entry is None or version not in entry["versions"]:
            raise ApiError(404, "SCENE_VERSION_NOT_FOUND", f"场景 {scene_id} 版本 {version} 不存在")
        return SimpleNamespace(sceneId=scene_id, version=version, snapshot=entry["versions"][version])


class _EchoProvider:
    capability_id = "core.code"
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def validate_config(self, config: dict[str, Any]) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        self.calls.append({"step_id": ctx.step_id, "inputs": dict(ctx.inputs), "config": dict(ctx.config)})
        tag = ctx.config.get("tag", "v")
        prompt = ctx.inputs.get("prompt", "")
        provider = ctx.inputs.get("provider", "")
        return ProviderOutcome(
            status="completed",
            outputs={
                "text": f"{tag}:{provider}:{prompt}",
                "images": [{"filename": f"{tag}_{prompt}.png", "type": "output"}],
            },
            receipt_state=ExternalReceiptState.COMPLETED,
        )


class _FailOnceHttpProvider:
    capability_id = "core.http_request"
    gpu_mode = "none"
    external_receipt_required = False

    async def validate_config(self, config: dict[str, Any]) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        return ProviderOutcome(
            status="failed",
            error_code="THIRD_PARTY_HTTP_ERROR",
            error_message="upstream error",
        )


def _child_image_workflow(tag: str) -> dict[str, Any]:
    return {
        "inputs": [
            {"key": "prompt", "label": "提示词", "type": "text", "required": True},
            {"key": "provider", "label": "通道", "type": "select", "required": False, "defaultValue": "auto"},
        ],
        "steps": [
            {
                "id": "gen",
                "kind": "capability",
                "capabilityId": "core.code",
                "capabilityConfig": {"tag": tag},
                "inputs": [
                    {"key": "prompt", "label": "提示词", "sourceRef": "input.prompt"},
                    {"key": "provider", "label": "通道", "sourceRef": "input.provider"},
                ],
                "outputs": [
                    {"key": "text", "label": "文本", "type": "text"},
                    {"key": "images", "label": "图片", "type": "image_list"},
                ],
            }
        ],
        "outputs": [
            {"key": "result", "label": "图片", "type": "image_list", "sourceRef": "step.gen.outputs.images"},
            {"key": "summary", "label": "摘要", "type": "text", "sourceRef": "step.gen.outputs.text"},
        ],
    }


def _nested_step(
    *,
    step_id: str = "call_child",
    scene_id: str = "image_generation",
    version: int | None = None,
    inputs: list[dict[str, Any]] | None = None,
    outputs: list[dict[str, Any]] | None = None,
    execution: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg: dict[str, Any] = {"sceneId": scene_id}
    if version is not None:
        cfg["version"] = version
    step: dict[str, Any] = {
        "id": step_id,
        "kind": "capability",
        "capabilityId": "core.scene",
        "capabilityConfig": cfg,
        "inputs": inputs if inputs is not None else [{"key": "prompt", "label": "提示词", "sourceRef": "input.prompt"}],
        "outputs": outputs
        if outputs is not None
        else [
            {"key": "result", "label": "图片", "type": "image_list"},
            {"key": "summary", "label": "摘要", "type": "text"},
        ],
    }
    if execution is not None:
        step["execution"] = execution
    return step


async def _run_parent(
    scene_service: _FakeSceneService,
    workflow: dict[str, Any],
    input_values: dict[str, Any],
    *,
    parent_scene_id: str = "story_storyboard",
    max_general: int = 4,
    extra_providers: list[Any] | None = None,
) -> tuple[Any, _EchoProvider]:
    store = MemoryRunStore()
    registry = ProviderRegistry()
    echo = _EchoProvider()
    registry.register(echo)
    registry.register(SceneProvider(scene_service=scene_service))
    for p in extra_providers or []:
        registry.register(p)
    scheduler = ResourceScheduler(general_limit=max_general)
    executor = WorkflowExecutor(store, registry, scheduler)
    run_service = RunService(store, executor=executor)
    await run_service.submit_run(
        SubmitRunRequest(
            projectKey="nested-test",
            sceneId=parent_scene_id,
            workflow=workflow,
            inputValues=input_values,
        ),
        owner_user_id=None,
        enforce_user_cap=False,
    )
    claimed = await store.claim_next("nested-test", uuid4(), 30)
    assert claimed is not None
    finished = await executor.execute_claimed(claimed)
    return finished, echo


class NestedH3AudioTests(unittest.IsolatedAsyncioTestCase):
    """Nested core.scene wrapping Tela/H3 still hits the provider final gate."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="zane-nested-h3-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def silent_video(self) -> bytes:
        import shutil
        import subprocess
        target = self.root / "silent.mp4"
        subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=c=blue:s=64x64:r=24:d=3", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        str(target)], check=True, capture_output=True)
        return target.read_bytes()

    async def h3_provider(self, data: bytes):
        from backend.domains.settings.repo import MemorySettingsRepo
        from scripts.test_backend_tela_serve import _FakeServeManager
        models = self.root / "models"
        for folder, name in (("diffusion_models", "minimax-h3-ref2va-nvfp4.safetensors"),
                             ("text_encoders", "text.safetensors"), ("vae", "video.safetensors"),
                             ("vae", "audio.safetensors")):
            path = models / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"model")
        exe = self.root / "tela.exe"
        exe.write_bytes(b"exe")
        repo = MemorySettingsRepo()
        await repo.put_checked("tela", 0, {
            "enabled": True, "executablePath": str(exe), "modelsPath": str(models),
            "checkpoints": {"ref2va": "minimax-h3-ref2va-nvfp4.safetensors"},
            "textEncoder": "text.safetensors", "videoVae": "video.safetensors",
            "audioVae": "audio.safetensors", "device": 0, "vramBudget": "auto",
            "timeoutMinutes": 1, "serveEnabled": True, "serveIdleFreeSeconds": 1800,
        })
        manager = _FakeServeManager()
        async def render_video(prompt=None, **kwargs):
            manager.calls.append(("video", prompt, kwargs))
            return data
        manager.render_video = render_video
        return TelaProvider(settings_repo=repo, artifacts_root=self.root / "runs",
                            serve_manager=manager), manager

    async def _run(self, scene_service, workflow, input_values, *, tag, provider, extra_providers=(), owner=None, package_run_id=None):
        store = MemoryRunStore()
        registry = ProviderRegistry()
        registry.register(SceneProvider(scene_service=scene_service))
        registry.register(provider)
        for extra in extra_providers:
            registry.register(extra)
        executor = WorkflowExecutor(store, registry, ResourceScheduler(general_limit=4))
        run_service = RunService(store, executor=executor)
        self.last_service = run_service
        await run_service.submit_run(SubmitRunRequest(projectKey=tag, sceneId=tag, workflow=workflow,
                                                  inputValues=input_values), owner_user_id=owner,
                                     enforce_user_cap=False, package_run_id=package_run_id)
        claimed = await store.claim_next(tag, uuid4(), 30)
        assert claimed is not None
        return await executor.execute_claimed(claimed)

    def _scene(self, audio_inputs: list[dict[str, Any]] | None = None) -> _FakeSceneService:
        svc = _FakeSceneService()
        svc.register("h3_video", {1: {"workflow": {
            "inputs": [{"key": "prompt", "type": "text", "required": True}],
            "steps": [{"id": "h3", "kind": "capability", "capabilityId": "core.tela",
                       "capabilityConfig": {"role": "ref2va"},
                       "inputs": [{"key": "prompt", "sourceRef": "input.prompt"},
                                  {"key": "frames", "valueSource": "literal", "literalValue": 73},
                                  *(audio_inputs or [])],
                       "outputs": [{"key": "result", "type": "video_list"}]}],
            "outputs": [{"key": "video", "type": "video_list", "sourceRef": "step.h3.outputs.result"}]}}})
        return svc

    def _parent(self, audio_value: str | None = None) -> dict[str, Any]:
        inputs = [{"key": "prompt", "sourceRef": "input.prompt"}]
        if audio_value is not None:
            inputs.append({"key": "audio", "valueSource": "literal", "literalValue": audio_value})
        return {"inputs": [{"key": "prompt", "type": "text", "required": True}],
                "steps": [_nested_step(step_id="render", scene_id="h3_video",
                                       inputs=inputs, outputs=[{"key": "video", "type": "video_list"}])]}

    async def test_nested_h3_default_serialized_audio_is_none(self):
        provider, manager = await self.h3_provider(self.silent_video())
        finished = await self._run(self._scene(), self._parent(), {"prompt": "hero"},
                                   tag="nested-h3", provider=provider)
        self.assertEqual(finished.status, "completed", finished.snapshot)
        fields = manager.calls[-1][2]["fields"]
        self.assertEqual(fields["audio"], "none")
        self.assertNotIn("audio_reference", fields)
        self.assertNotIn("refs", fields)

    async def test_nested_h3_actual_http_json_submission_is_none(self):
        import httpx
        import json
        from backend.engine.http_client import SafeHttpClient
        from backend.engine.tela_serve import _TelaProcessLease
        from scripts.test_backend_tela_serve import _FakeProcess
        data = self.silent_video()
        payloads, methods = [], []
        def handle(request):
            methods.append((request.method,request.url.path))
            if request.url.path == "/health":
                return httpx.Response(200,json={"ready": True, "status": "ok", "jobs_in_progress": 0, "jobs_queued": 0})
            if request.method == "POST" and request.url.path == "/v1/videos":
                payloads.append(json.loads(request.content))
                return httpx.Response(202,json={"id": "vid_cpu_fixture", "status": "completed"})
            if request.url.path.endswith("/content"):
                return httpx.Response(200,content=data)
            return httpx.Response(200,json={"ok": True})
        client = SafeHttpClient(transport=httpx.MockTransport(handle),allow_loopback_hosts=True)
        self.addAsyncCleanup(client.aclose)
        manager = TelaServeManager(client=client,process_factory=lambda command,**kw: _FakeProcess(command),
            existing_process_detector=lambda: [],port_allocator=lambda: 43137,health_poll_interval=.01,
            lease=_TelaProcessLease("Zane-Nested-H3-CPU-"+uuid4().hex))
        self.addAsyncCleanup(manager.stop)
        provider, _ = await self.h3_provider(data)
        provider._serve_manager = manager
        finished = await self._run(self._scene(),self._parent(),{"prompt": "synthetic hero"},
            tag="unrelated-package-legacy-publication",provider=provider)
        self.assertEqual(finished.status,"completed",finished.snapshot)
        self.assertEqual(len(payloads),1)
        self.assertEqual(payloads[0]["audio"],"none")
        self.assertEqual(payloads[0]["frames"],73)
        self.assertNotIn("audio_reference",payloads[0])
        self.assertIn(("DELETE","/v1/videos/vid_cpu_fixture"),methods)

    async def test_nested_h3_real_postprocess_backchain_reaches_segment_host(self):
        # Break caught: a nested core.scene has no top-level core.tela step;
        # delivered postprocess bytes need a server-owned link to the actual H3 raw.
        import json
        from hashlib import sha256
        from unittest.mock import AsyncMock, patch
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        from backend.domains.packages.runtime import PackageRuntime
        from backend.domains.packages.service import PackageExecution
        from backend.engine.providers import video_postproc as post
        provider, manager = await self.h3_provider(self.silent_video())
        post_host = post.VideoPostprocessHost(artifacts_root=self.root / "runs")
        post_host._load_settings = AsyncMock(return_value=({"enabled": True, "configured": True,
            "ffprobePath": shutil.which("ffprobe"), "timeoutSeconds": 30}, {}))
        async def cpu_upscale(**kwargs):
            code, _, error = await post.run_process([shutil.which("ffmpeg"), "-v", "error", "-y",
                "-i", str(kwargs["interpolated"]), "-vf", "scale=128:128", "-an", "-c:v", "libx264", str(kwargs["raw"])],
                cwd=kwargs["raw"].parent, timeout_seconds=30, cancel_event=kwargs["cancel_event"])
            self.assertEqual(code, 0, error)
        post_host._upscale = cpu_upscale
        plan = {"schemaVersion": 2, "operation": "video_postprocess", "source": "video", "targetFps": 24,
            "output": {"width": 64, "height": 64, "keepAudio": False}}
        class CpuPostprocessProvider:
            capability_id = "core.code"
            gpu_mode = "none"
            external_receipt_required = False
            async def validate_config(self, config):
                pass
            async def execute(self, ctx):
                first, final = await post_host.execute(ctx, {"version": 2}, plan)
                return ProviderOutcome(status="completed", outputs={"interpolated": first, "upscaled": final})
        svc = self._scene()
        child = svc._scenes["h3_video"]["versions"][1]["workflow"]
        child["steps"].append({"id": "post", "kind": "capability", "capabilityId": "core.code",
            "inputs": [{"key": "video", "sourceRef": "step.h3.outputs.result"}],
            "outputs": [{"key": "upscaled", "type": "video_list"}]})
        child["outputs"][0]["sourceRef"] = "step.post.outputs.upscaled"
        parent = self._parent()
        with patch.object(post, "inspect_video_postproc", new=AsyncMock(return_value={"checks": []})):
            finished = await self._run(svc, parent, {"prompt": "synthetic hero"}, tag="nested-postprocess",
                provider=provider, extra_providers=[CpuPostprocessProvider()], owner="owner", package_run_id="parent")
        self.assertEqual(finished.status, "completed", finished.snapshot)
        self.assertEqual(manager.calls[-1][2]["fields"]["audio"], "none")
        package = SimpleNamespace(package_id="drama_studio", owner_user_id="owner")
        runtime = PackageRuntime(None, self.last_service, AssetService(MemoryAssetRepo(), blob_root=self.root / "assets"),
            SimpleNamespace(get_package_run=AsyncMock(return_value=package)), data_dir=self.root)
        execution = PackageExecution("drama_studio", "parent", None, "owner")
        run_id = str(finished.run_id)
        child_run = await self.last_service.get_run(run_id, owner_scope="owner")
        delivered = next(out["value"][0] for out in runtime._outputs(child_run) if out["type"] == "video_list")
        prepared = await runtime.write_export({"kind": "segment-audio", "phase": "prepare", "targetDurationSec": 3, "tracks": []}, execution)
        try:
            result = await runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
                "clips": [{"runId": run_id, "files": [delivered]}]}, execution)
        except ApiError as error:
            self.fail(f"valid nested H3/postprocess output rejected: {error.code}")
        proof = result["audioReceipt"]["h3Children"][0]
        self.assertEqual(proof["provider"], "core.tela")
        self.assertEqual(proof["stepIds"], ["render__single__h3"])
        self.assertEqual(proof["postprocessStepIds"], ["render__single__post"])
        self.assertEqual(result["audioReceipt"]["rawAudioStreamCount"], 0)
        self.assertEqual(proof["sha256"], sha256(runtime._archive_file(delivered, run_id, "video").read_bytes()).hexdigest())
        self.assertNotEqual(proof["sha256"], proof["rawSha256"])
        self.assertNotEqual(result["file"], delivered)

    async def test_nested_h3_explicit_audio_is_rejected_before_serve(self):
        provider, manager = await self.h3_provider(self.silent_video())
        audio = [{"key": "audio", "sourceRef": "input.audio"}]
        finished = await self._run(self._scene(audio),
                                   self._parent("generate"), {"prompt": "hero"},
                                   tag="nested-h3-deny", provider=provider)
        self.assertEqual(finished.status, "failed")
        self.assertEqual((finished.snapshot.get("error") or {}).get("code"), "H3_NATIVE_AUDIO_FORBIDDEN")
        self.assertEqual(manager.calls, [])


class NestedSceneTests(unittest.IsolatedAsyncioTestCase):
    async def test_latest_and_pinned_version_with_default_value(self) -> None:
        svc = _FakeSceneService()
        svc.register(
            "image_generation",
            {
                1: {"workflow": _child_image_workflow("v1")},
                2: {"workflow": _child_image_workflow("v2")},
            },
        )
        # 1) Auto-track latest published version (v2), omitting optional `provider` so child defaultValue="auto" applies
        wf_latest = {
            "inputs": [{"key": "prompt", "type": "text", "required": True}],
            "steps": [_nested_step()],
            "outputs": [
                {"key": "imgs", "type": "image_list", "sourceRef": "step.call_child.outputs.result"},
                {"key": "txt", "type": "text", "sourceRef": "step.call_child.outputs.summary"},
            ],
        }
        finished, _ = await _run_parent(svc, wf_latest, {"prompt": "hero"})
        self.assertEqual(finished.status, "completed")
        outputs = {o["key"]: o["value"] for o in finished.snapshot["outputs"]}
        self.assertEqual(outputs["call_child"]["summary"], "v2:auto:hero")
        self.assertEqual(outputs["call_child"]["result"], [{"filename": "v2_hero.png", "type": "output"}])

        # 2) Pinned to version 1
        wf_pinned = {
            "inputs": [{"key": "prompt", "type": "text", "required": True}],
            "steps": [_nested_step(version=1)],
            "outputs": [{"key": "txt", "type": "text", "sourceRef": "step.call_child.outputs.summary"}],
        }
        finished_v1, _ = await _run_parent(svc, wf_pinned, {"prompt": "hero"})
        self.assertEqual(finished_v1.status, "completed")
        outputs_v1 = {o["key"]: o["value"] for o in finished_v1.snapshot["outputs"]}
        self.assertEqual(outputs_v1["call_child"]["summary"], "v1:auto:hero")

    async def test_for_each_invokes_nested_scene_and_no_deadlock_with_max_general_1(self) -> None:
        svc = _FakeSceneService()
        svc.register("image_generation", {1: {"workflow": _child_image_workflow("img")}})
        wf = {
            "inputs": [{"key": "prompts", "type": "json", "required": True}],
            "steps": [
                _nested_step(
                    step_id="gen_boards",
                    inputs=[{"key": "prompt", "label": "提示词", "sourceRef": "item"}],
                    outputs=[{"key": "result", "label": "图片", "type": "image_list"}],
                    execution={"mode": "for_each", "sourceRef": "input.prompts", "maxConcurrency": 1, "onError": "stop"},
                )
            ],
            "outputs": [{"key": "boards", "type": "image_list", "sourceRef": "step.gen_boards.outputs.result"}],
        }
        finished, echo = await _run_parent(svc, wf, {"prompts": ["shot1", "shot2"]}, max_general=1)
        self.assertEqual(finished.status, "completed")
        self.assertEqual(len(echo.calls), 2)
        outputs = {o["key"]: o["value"] for o in finished.snapshot["outputs"]}
        items = outputs["gen_boards"]["items"]
        self.assertEqual(
            [it["result"][0]["filename"] for it in items],
            ["img_shot1.png", "img_shot2.png"],
        )
        svc = _FakeSceneService()
        child_wf = {
            "inputs": [
                {"key": "prompt", "type": "text", "required": True},
                {"key": "provider", "type": "select", "required": False, "defaultValue": "auto"},
            ],
            "steps": [
                {
                    "id": "primary",
                    "kind": "capability",
                    "capabilityId": "core.http_request",
                    "capabilityConfig": {},
                    "inputs": [],
                    "outputs": [{"key": "images", "type": "image_list"}],
                    "fallback": {
                        "stepId": "local",
                        "on": "definite_failure",
                        "errorCodes": ["THIRD_PARTY_HTTP_ERROR"],
                    },
                },
                {
                    "id": "local",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "capabilityConfig": {"tag": "fallback"},
                    "inputs": [
                        {"key": "prompt", "sourceRef": "input.prompt"},
                        {"key": "provider", "sourceRef": "input.provider"},
                    ],
                    "outputs": [{"key": "images", "type": "image_list"}],
                    "startCondition": {
                        "match": "all",
                        "rules": [
                            {
                                "id": "r1",
                                "leftRef": "input.provider",
                                "operator": "equals",
                                "rightValue": "local",
                                "valueSource": "literal",
                            }
                        ],
                    },
                },
            ],
            "outputs": [{"key": "result", "type": "image_list", "sourceRef": "step.local.outputs.images"}],
        }
        svc.register("image_generation", {1: {"workflow": child_wf}})
        wf = {
            "inputs": [{"key": "prompt", "type": "text", "required": True}],
            "steps": [_nested_step(outputs=[{"key": "result", "type": "image_list"}])],
            "outputs": [{"key": "imgs", "type": "image_list", "sourceRef": "step.call_child.outputs.result"}],
        }
        finished, _ = await _run_parent(
            svc,
            wf,
            {"prompt": "scene1"},
            extra_providers=[_FailOnceHttpProvider()],
        )
        self.assertEqual(finished.status, "completed")
        outputs = {o["key"]: o["value"] for o in finished.snapshot["outputs"]}
        self.assertEqual(outputs["call_child"]["result"], [{"filename": "fallback_scene1.png", "type": "output"}])
    async def test_rejects_unpublished_scene_and_missing_required_input(self) -> None:
        svc = _FakeSceneService()
        svc.register("draft_only", {})
        wf_unpub = {
            "inputs": [],
            "steps": [_nested_step(scene_id="draft_only", inputs=[])],
            "outputs": [],
        }
        finished, _ = await _run_parent(svc, wf_unpub, {})
        self.assertEqual(finished.status, "failed")
        self.assertEqual((finished.snapshot.get("error") or {}).get("code"), "NESTED_SCENE_NOT_PUBLISHED")

        svc.register("image_generation", {1: {"workflow": _child_image_workflow("v1")}})
        wf_missing = {
            "inputs": [],
            "steps": [_nested_step(inputs=[])],
            "outputs": [],
        }
        finished_missing, _ = await _run_parent(svc, wf_missing, {})
        self.assertEqual(finished_missing.status, "failed")
        self.assertEqual((finished_missing.snapshot.get("error") or {}).get("code"), "NESTED_SCENE_MISSING_INPUT")
    async def test_rejects_cycle_and_max_depth(self) -> None:
        svc = _FakeSceneService()
        # A -> B -> A cycle
        svc.register(
            "scene_b",
            {
                1: {
                    "workflow": {
                        "inputs": [],
                        "steps": [_nested_step(step_id="back_to_a", scene_id="scene_a", inputs=[], outputs=[])],
                        "outputs": [],
                    }
                }
            },
        )
        wf_a = {
            "inputs": [],
            "steps": [_nested_step(step_id="to_b", scene_id="scene_b", inputs=[], outputs=[])],
            "outputs": [],
        }
        finished_cycle, _ = await _run_parent(svc, wf_a, {}, parent_scene_id="scene_a")
        self.assertEqual(finished_cycle.status, "failed")
        self.assertEqual((finished_cycle.snapshot.get("error") or {}).get("code"), "NESTED_SCENE_CYCLE")

        # Depth > 5: root -> s1 -> s2 -> s3 -> s4 -> s5 -> s6
        for idx in range(1, 7):
            next_id = f"s{idx + 1}"
            if idx < 6:
                child = {
                    "inputs": [],
                    "steps": [_nested_step(step_id=f"call_{next_id}", scene_id=next_id, inputs=[], outputs=[])],
                    "outputs": [],
                }
            else:
                child = _child_image_workflow("leaf")
            svc.register(f"s{idx}", {1: {"workflow": child}})
        wf_deep = {
            "inputs": [],
            "steps": [_nested_step(step_id="call_s1", scene_id="s1", inputs=[], outputs=[])],
            "outputs": [],
        }
        finished_deep, _ = await _run_parent(svc, wf_deep, {}, parent_scene_id="root_scene")
        self.assertEqual(finished_deep.status, "failed")
        self.assertEqual((finished_deep.snapshot.get("error") or {}).get("code"), "NESTED_SCENE_DEPTH_EXCEEDED")


if __name__ == "__main__":
    unittest.main()
