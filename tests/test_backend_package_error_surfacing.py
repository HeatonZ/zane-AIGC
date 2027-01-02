"""Tests for package error surfacing: cause preservation, credential-only redaction, marked truncation, error.code and MCP isError."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import FastAPI, Request
import httpx

from backend.contracts.package_mcp import create_package_mcp_router
from backend.core.errors import install_error_handlers
from backend.core.security import Principal, RequestContext
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.packages.models import StartPackageRunRequest
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import CodePackageService, PackageExecution
from backend.domains.runs.service import _to_run_response as _to_run_detail_response
from backend.engine.queue import MemoryRunStore
from backend.js_worker.client import BunJsWorkerClient, JsWorkerError

ROOT = Path(__file__).resolve().parents[1]
SV_SDK_URI = (ROOT / "scene-packages" / "story_video" / "lib" / "sdk.mjs").as_uri()
DS_SDK_URI = (ROOT / "scene-packages" / "drama_studio" / "lib" / "sdk.mjs").as_uri()
UGC_SDK_URI = (ROOT / "scene-packages" / "ugc_commerce" / "lib" / "sdk.mjs").as_uri()

# Concatenated prefixes avoid secret-scanner masking of test fixtures in tool logs.
SK = "sk" + "-"
TOK = "tok" + "_"
BEARER = "bearer" + "-"


class _ScriptedWorker:
    """In-memory package worker stub returning queued handlers (no network/GPU)."""

    def __init__(self) -> None:
        self.handlers: list[Any] = []
        self.calls = 0

    async def invoke(self, method: str, params: dict[str, Any], *, timeout_seconds: float, callbacks: Any) -> dict[str, Any]:
        self.calls += 1
        if not self.handlers:
            return {"result": {"outputs": {"ok": True}}}
        handler = self.handlers.pop(0)
        if callable(handler):
            return await handler(method, params, callbacks)
        if isinstance(handler, BaseException):
            raise handler
        return handler


def _write_pkg(
    packages_root: Path,
    pkg_id: str,
    *,
    index_js: str | None = None,
    tool_name: str = "run_tool",
    executors: list[dict[str, str]] | None = None,
) -> None:
    pkg_dir = packages_root / pkg_id
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "index.mjs").write_text(
        index_js or "export default function() { return { async run() { return { outputs: { ok: true } }; } }; }\n",
        encoding="utf-8",
    )
    spec: dict[str, Any] = {
        "id": pkg_id,
        "title": pkg_id,
        "version": "1.0.0",
        "entry": "index.mjs",
        "inputs": [{"key": "prompt", "type": "text"}],
        "mcp": {"enabled": True, "toolName": tool_name},
    }
    if executors is not None:
        spec["executors"] = executors
    (pkg_dir / "package.json").write_text(
        json.dumps({"name": pkg_id, "zaneScenePackage": spec}, ensure_ascii=False),
        encoding="utf-8",
    )


def _make_gate_report() -> str:
    lines = [
        "叙事严格门禁未通过（story_track= suspense 严格模式），共 8 条必改、2 条建议：",
        "- [必改] 第1处：开场三句未出现明确冲突信号；改法：首句加入具体欠债金额与催缴期限",
        "- [必改] 第2处：主角动机模糊，缺少行动目标；改法：补一句他必须在今晚凑齐钱的原因",
        "- [必改] 第3处：冲突双方力量悬殊未交代；改法：用一句对话交代对方掌握的把柄",
        "- [必改] 第4处：中段转折依赖巧合，缺少伏笔；改法：在第2段埋入旧账本细节",
        "- [必改] 第5处：反派台词脸谱化，缺少现实利益逻辑；改法：改成具体利益交换条件",
        "- [必改] 第6处：高潮前信息密度不足，场景切换生硬；改法：用物件特写承接转场",
        "- [必改] 第7处：人物动机铺垫不足导致结尾翻盘不可信；改法：提前写出主角退让的底线",
        "- [必改] 第8处：结尾没有回扣开篇债务意象；改法：最后一个镜头回到空碗与欠条特写",
        "- [建议] 第1处：环境描写可再压缩半句，给动作戏让出时长",
        "- [建议] 第2处：旁白第二句书面语偏重，可口语化",
        "请按上述「必改」项重写故事正文并补齐 hook_line / twist_or_insight / takeaway 字段；"
        "若本篇确属偏温情/纪实克制题材请切到 story_track=\"warm_chronicle\"。"
        "叙事门禁已锁定为 strict，不支持降级跳过。",
    ]
    return "\n".join(lines)


class _TempServiceMixin:
    def _tmp_dir(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="zane_err_surface_")
        self.addCleanup(tmp.cleanup)  # type: ignore[attr-defined]
        return Path(tmp.name)


class PackageErrorPersistenceTests(_TempServiceMixin, unittest.IsolatedAsyncioTestCase):
    async def _run_with_error(self, exc: BaseException) -> dict[str, Any]:
        root = self._tmp_dir()
        packages_root = root / "packages"
        _write_pkg(packages_root, "pkg_err")
        credit_repo = MemoryCreditRepo()
        await credit_repo.apply_delta(
            user_id="u1", delta_units=100000, kind="grant", ref_type="test", ref_id="seed",
            idempotency_key="seed:u1", actor_user_id=None, note="seed",
        )
        repo = MemoryPackageRepo(credit_repo=credit_repo)
        worker = _ScriptedWorker()
        worker.handlers.append(exc)
        svc = CodePackageService(repo, packages_root=packages_root, js_worker=worker)  # type: ignore[arg-type]
        principal = Principal("u1", "Alice", "user", True, package_ids=("pkg_err",))
        res = await asyncio.wait_for(
            svc.start_run(
                "pkg_err",
                StartPackageRunRequest(packageRunId=f"prun-{uuid4().hex[:12]}", inputs={"prompt": "hi"}),
                principal=principal,
                enforce_package_acl=True,
            ),
            timeout=10,
        )
        self.assertEqual(res.status, "failed")
        err = res.snapshot.get("error")
        self.assertIsInstance(err, dict)
        return err

    async def test_message_field_cause_survives_and_credentials_redacted(self) -> None:
        k1 = "keyvalue" + "1234567890abcdef"
        k2 = TOK + "live_99887766"
        raw = (
            "子场景 LLM 输出校验失败：缺少第3段转折 message: 模型返回的 JSON 字段 storyLines 为空，"
            f"请检查 prompt 模板中的 constraints；api_key=\"{k1}\" token={k2}"
        )
        err = await self._run_with_error(JsWorkerError("WORKER_ERROR", raw))
        self.assertEqual(err["code"], "WORKER_ERROR")
        self.assertIn("模型返回的 JSON 字段 storyLines 为空", err["message"])
        self.assertIn("请检查 prompt 模板中的 constraints", err["message"])
        self.assertNotIn(k1, err["message"])
        self.assertNotIn(k2, err["message"])
        self.assertIn("[REDACTED]", err["message"])
        self.assertFalse(err.get("truncated", False))
        self.assertFalse(err["message"].endswith("…[TRUNCATED]"))

    async def test_json_error_payload_stays_valid_and_preserves_message(self) -> None:
        secret = "jsonkey" + "9876543210abcdef"
        payload = {
            "code": "LLM_BAD",
            "message": "真实原因：参考图第3张模糊且人物崩坏",
            "api_key": secret,
            "retry": False,
        }
        err = await self._run_with_error(JsWorkerError("WORKER_ERROR", json.dumps(payload, ensure_ascii=False)))
        parsed = json.loads(err["message"])
        self.assertIsInstance(parsed, dict)
        self.assertEqual(parsed["code"], "LLM_BAD")
        self.assertEqual(parsed["message"], "真实原因：参考图第3张模糊且人物崩坏")
        self.assertIs(parsed["retry"], False)
        self.assertEqual(parsed["api_key"], "[REDACTED]")
        self.assertNotIn(secret, err["message"])

    async def test_escaped_quote_secret_and_basic_auth_fully_redacted(self) -> None:
        part1, part2 = "sk-abc1234567890", "tail_secret_piece"
        # JSON string whose secret contains an escaped quote
        raw_json = json.dumps({"api_key": part1 + '"' + part2, "message": "真实病因保留"}, ensure_ascii=False)
        err = await self._run_with_error(JsWorkerError("WORKER_ERROR", raw_json))
        parsed = json.loads(err["message"])
        self.assertEqual(parsed["message"], "真实病因保留")
        self.assertEqual(parsed["api_key"], "[REDACTED]")
        self.assertNotIn(part2, err["message"])

        b64 = "dXNlcjpzZWNyZXQtcGFzc3dvcmQ="  # test fixture base64
        err_basic = await self._run_with_error(JsWorkerError("WORKER_ERROR", f"401 Unauthorized Authorization: Basic {b64}"))
        self.assertNotIn(b64, err_basic["message"])
        self.assertIn("401 Unauthorized", err_basic["message"])

    async def test_unclosed_quote_secret_redacted_to_end_of_line(self) -> None:
        leaked_tail = "unclosed quote secret words should not leak"
        raw = f'password="{leaked_tail}\n下一行病因保留 message: 第3段为空'
        err = await self._run_with_error(JsWorkerError("WORKER_ERROR", raw))
        self.assertNotIn("unclosed", err["message"])
        self.assertNotIn("secret words should not leak", err["message"])
        self.assertIn("password=", err["message"])
        self.assertIn("[REDACTED]", err["message"])
        self.assertIn("下一行病因保留 message: 第3段为空", err["message"])

    async def test_overlong_credentials_are_fully_redacted_with_no_tail_leak(self) -> None:
        # 1) 5000-char token= value: previously first 4096 masked, last 904 leaked (and no truncation flag).
        long_tok = "K9" * 2500
        err1 = await self._run_with_error(JsWorkerError("WORKER_ERROR", f"token={long_tok}"))
        self.assertNotIn("K9", err1["message"])
        self.assertIn("[REDACTED]", err1["message"])

        # 2) 5000-char Bearer token
        long_bearer = "b7" * 2500
        err2 = await self._run_with_error(JsWorkerError("WORKER_ERROR", f"Authorization failed for Bearer {long_bearer} at edge"))
        self.assertNotIn("b7", err2["message"])
        self.assertIn("at edge", err2["message"])

        # 3) 2500-char URL userinfo password
        long_pw = "p8" * 1250
        err3 = await self._run_with_error(JsWorkerError("WORKER_ERROR", f"connect https://user:{long_pw}@example.com/v1 failed"))
        self.assertNotIn("p8", err3["message"])
        self.assertIn("[REDACTED]@example.com/v1", err3["message"])

        # 4) 603-char bare sk- token (beyond old 512 cap broke \b lookahead)
        long_sk = SK + ("A1" * 300)
        err4 = await self._run_with_error(JsWorkerError("WORKER_ERROR", f"auth rejected {long_sk} upstream"))
        self.assertNotIn("A1", err4["message"])
        self.assertIn("[REDACTED]", err4["message"])

    async def test_overlong_json_password_stays_valid_json(self) -> None:
        for n in (4097, 12000):
            with self.subTest(secret_len=n):
                secret = "P7" * (n // 2)
                payload = json.dumps({"password": secret, "message": "正常病因保留"}, ensure_ascii=False)
                err = await self._run_with_error(JsWorkerError("WORKER_ERROR", payload))
                parsed = json.loads(err["message"])
                self.assertEqual(parsed["password"], "[REDACTED]")
                self.assertEqual(parsed["message"], "正常病因保留")
                self.assertNotIn("P7", err["message"])

    async def test_sanitizer_regexes_are_linear_on_adversarial_inputs(self) -> None:
        from backend.core.error_text import sanitize_package_error_text

        samples = [
            "a" * 65536,
            "http://user:" + "a" * 65000,
            "http://" + "a" * 64000,
            "password=\"" + "a\\\"" * 20000,
            "token=" + '"' * 30000,
            "api_key: " + "x" * 65000 + " ",
            ("password=abc " * 6000),
            ("a" * 500 + " ") * 120,
        ]
        for idx, sample in enumerate(samples):
            start = time.perf_counter()
            cleaned, _ = sanitize_package_error_text(sample)
            elapsed = time.perf_counter() - start
            self.assertLess(elapsed, 0.5, f"sample#{idx} sanitizer took {elapsed:.3f}s (>0.5s budget)")
            self.assertLessEqual(len(cleaned), 4000)

    async def test_bearer_and_url_userinfo_credentials_redacted(self) -> None:
        bearer_secret = BEARER + "secret-abcdef123456"
        raw = f"upstream 502 via https://user:pw123456@example.com/v1 Authorization: Bearer {bearer_secret}"
        err = await self._run_with_error(JsWorkerError("WORKER_ERROR", raw))
        self.assertNotIn("pw123456", err["message"])
        self.assertNotIn(bearer_secret, err["message"])
        self.assertIn("example.com/v1", err["message"])

    async def test_long_error_truncated_at_4000_with_marker_and_flag(self) -> None:
        long_text = "病因开头：第3段缺失\n" + ("必改细节行 abcdefghijklmnopqrstuvwxyz 0123456789\n" * 200) + "尾部修复指引不应保留"
        self.assertGreater(len(long_text), 4000)
        err = await self._run_with_error(JsWorkerError("WORKER_ERROR", long_text))
        self.assertTrue(err["message"].endswith("…[TRUNCATED]"), err["message"][-40:])
        self.assertLessEqual(len(err["message"]), 4000)
        self.assertIs(err.get("truncated"), True)
        self.assertIn("病因开头：第3段缺失", err["message"])
        self.assertNotIn("尾部修复指引不应保留", err["message"])

    async def test_gate_report_over_500_and_short_error_not_truncated(self) -> None:
        gate_report = _make_gate_report()
        self.assertGreater(len(gate_report), 500)
        self.assertLess(len(gate_report), 4000)
        err = await self._run_with_error(JsWorkerError("WORKER_ERROR", gate_report))
        self.assertEqual(err["message"], gate_report)
        self.assertIn("第8处：结尾没有回扣开篇债务意象", err["message"])
        self.assertIn("warm_chronicle", err["message"])
        self.assertFalse(err.get("truncated", False))

        short_msg = "普通错误：第 2 段缺失"
        err_short = await self._run_with_error(JsWorkerError("WORKER_ERROR", short_msg))
        self.assertEqual(err_short["message"], short_msg)
        self.assertFalse(err_short.get("truncated", False))

    async def test_secret_before_truncation_boundary_is_redacted(self) -> None:
        secret = TOK + "boundary_secret_123456789"
        text = ("前置诊断 " * 600) + f" token={secret} " + ("后续堆栈细节\n" * 300)
        err = await self._run_with_error(JsWorkerError("WORKER_ERROR", text))
        self.assertIs(err.get("truncated"), True)
        self.assertNotIn(secret, err["message"])
        self.assertIn("[REDACTED]", err["message"])

    async def _run_failed_and_self_detail(self, exc: BaseException) -> tuple[dict[str, Any], Any]:
        root = self._tmp_dir()
        packages_root = root / "packages"
        _write_pkg(packages_root, "pkg_err")
        credit_repo = MemoryCreditRepo()
        repo = MemoryPackageRepo(credit_repo=credit_repo)
        worker = _ScriptedWorker()
        worker.handlers.append(exc)
        svc = CodePackageService(repo, packages_root=packages_root, js_worker=worker)  # type: ignore[arg-type]
        principal = Principal("u1", "Alice", "user", True, package_ids=("pkg_err",))
        res = await asyncio.wait_for(
            svc.start_run(
                "pkg_err",
                StartPackageRunRequest(packageRunId=f"prun-{uuid4().hex[:12]}", inputs={"prompt": "hi"}),
                principal=principal,
                enforce_package_acl=True,
            ),
            timeout=10,
        )
        self.assertEqual(res.status, "failed")
        detail = await svc.get_self_run_by_id(principal, res.packageRunId)
        return res.snapshot["error"], detail

    async def test_child_run_id_and_error_code_reach_snapshot_and_self_detail(self) -> None:
        err, detail = await self._run_failed_and_self_detail(
            JsWorkerError("CODE_EXECUTION_FAILED", "工作台场景「video」执行失败：对白标签不完整", run_id="run-child-7")
        )
        self.assertEqual(err["code"], "CODE_EXECUTION_FAILED")
        self.assertEqual(err["runId"], "run-child-7")
        self.assertEqual(detail.status, "failed")
        self.assertEqual(detail.errorCode, "CODE_EXECUTION_FAILED")
        self.assertEqual(detail.errorRunId, "run-child-7")
        self.assertIn("对白标签不完整", detail.error or "")

    async def test_missing_run_id_keeps_error_code_only(self) -> None:
        err, detail = await self._run_failed_and_self_detail(JsWorkerError("CODE_EXECUTION_FAILED", "boom"))
        self.assertNotIn("runId", err)
        self.assertEqual(detail.errorCode, "CODE_EXECUTION_FAILED")
        self.assertIsNone(detail.errorRunId)
        self.assertEqual(detail.error, "boom")


class ChildSceneErrorPropagationTests(_TempServiceMixin, unittest.IsolatedAsyncioTestCase):
    async def _failed_run_detail(self, code: str, message: str) -> Any:
        store = MemoryRunStore()
        row = await store.submit_run(
            run_id=uuid4(), project_key="default", scene_id="fixture_scene", scene_version=1,
            owner_user_id="u1", package_run_id=None, resumed_from_run_id=None, rerun_from_run_id=None,
            step_count=1, max_reserved_credits=0, submission={}, snapshot={},
        )
        failed_row = replace(row, status="failed", snapshot={**row.snapshot, "error": {"code": code, "message": message}})
        return _to_run_detail_response(failed_row)

    def _runtime(self, detail: Any, tmp: Path) -> PackageRuntime:
        runs_stub = SimpleNamespace(submit_run=AsyncMock(return_value=detail))
        runtime = PackageRuntime(None, runs_stub, None, MemoryPackageRepo(), data_dir=tmp)  # type: ignore[arg-type]
        runtime._workflow = AsyncMock(return_value=(1, "pub-1", {"inputs": [], "steps": []}))  # type: ignore[method-assign]
        runtime._outputs = lambda run: []  # type: ignore[method-assign]
        return runtime

    async def test_run_error_message_keeps_cause_and_redacts_credentials(self) -> None:
        secret = SK + "childsecret123456789"
        detail = await self._failed_run_detail(
            "THIRD_PARTY_HTTP_ERROR",
            f"上游 502 message: 模型服务返回空 choices api_key={secret}",
        )
        self.assertIsNotNone(detail.error)
        self.assertIn("模型服务返回空 choices", detail.error or "")
        self.assertNotIn(secret, detail.error or "")
        self.assertIn("[REDACTED]", detail.error or "")

    async def test_run_scene_returns_error_code_and_clean_message(self) -> None:
        tmp = self._tmp_dir()
        detail = await self._failed_run_detail(
            "TELA_MEDIA_UNVERIFIED",
            f"媒体验证失败 message: references 第2张未验证 token={TOK}child_987654321",
        )
        runtime = self._runtime(detail, tmp)
        out = await runtime.run_scene(
            {"key": "main", "sceneId": "fixture_scene", "versionId": "pub-1"},
            {"inputValues": {}},
            PackageExecution("pkg_x", "prun_x", None, "u1"),
        )
        self.assertEqual(out["status"], "failed")
        self.assertEqual(out.get("errorCode"), "TELA_MEDIA_UNVERIFIED")
        self.assertIn("references 第2张未验证", str(out.get("error")))
        self.assertNotIn(TOK + "child_987654321", str(out.get("error")))

    async def test_end_to_end_child_error_code_and_message_via_real_bun_and_sdk(self) -> None:
        tmp = self._tmp_dir()
        packages_root = tmp / "packages"
        executors = [{"key": "main", "sceneId": "fixture_scene", "versionId": "pub-1"}]

        def index_for(sdk_uri: str) -> str:
            return (
                f'import {{ runBoundScene }} from "{sdk_uri}";\n'
                "export default function createPkg(framework) {\n"
                "  return { async run(inputs) {\n"
                '    const r = await runBoundScene(framework, { scene: "main", inputValues: { prompt: inputs.prompt || "hi" }, title: "t" });\n'
                "    return { outputs: { ok: true, media: r.media || r.images || [] } };\n"
                "  } };\n"
                "}\n"
            )

        _write_pkg(packages_root, "pkg_sv", index_js=index_for(SV_SDK_URI), executors=executors)
        _write_pkg(packages_root, "pkg_ds", index_js=index_for(DS_SDK_URI), executors=executors)
        _write_pkg(packages_root, "pkg_ugc", index_js=index_for(UGC_SDK_URI), executors=executors)

        secret = SK + "e2esecret123456789"
        for pkg_id, sdk_label in (("pkg_sv", "story_video"), ("pkg_ds", "drama_studio"), ("pkg_ugc", "ugc_commerce")):
            with self.subTest(package=sdk_label):
                detail = await self._failed_run_detail(
                    "TELA_MEDIA_UNVERIFIED",
                    f"媒体验证失败 message: 第3张参考图模糊，需重新上传 api_key={secret}",
                )
                runtime = self._runtime(detail, tmp)
                credit_repo = MemoryCreditRepo()
                await credit_repo.apply_delta(
                    user_id="u1", delta_units=100000, kind="grant", ref_type="test", ref_id=f"seed:{pkg_id}",
                    idempotency_key=f"seed:{pkg_id}", actor_user_id=None, note="seed",
                )
                repo = MemoryPackageRepo(credit_repo=credit_repo)
                svc = CodePackageService(
                    repo,
                    packages_root=packages_root,
                    js_worker=BunJsWorkerClient(),
                    scene_runner=runtime.run_scene,
                )
                principal = Principal("u1", "Alice", "user", True, package_ids=("pkg_sv", "pkg_ds", "pkg_ugc"))
                res = await asyncio.wait_for(
                    svc.start_run(
                        pkg_id,
                        StartPackageRunRequest(packageRunId=f"e2e-{pkg_id}-{uuid4().hex[:8]}", inputs={"prompt": "hi"}),
                        principal=principal,
                        enforce_package_acl=True,
                    ),
                    timeout=30,
                )
                self.assertEqual(res.status, "failed")
                err = res.snapshot["error"]
                self.assertEqual(err["code"], "TELA_MEDIA_UNVERIFIED")
                self.assertIn("第3张参考图模糊，需重新上传", err["message"])
                self.assertIn("message:", err["message"])
                self.assertNotIn(secret, err["message"])
                self.assertIn("[REDACTED]", err["message"])
                # 失败可诊断：ugc_commerce 的 sdk 把失败子运行 ID 挂在 Error.sceneRunId 上，
                # 经 worker 错误帧带回平台回执；其它包的 sdk 未声明该字段，不应伪造。
                if pkg_id == "pkg_ugc":
                    self.assertEqual(err.get("runId"), detail.runId)
                else:
                    self.assertNotIn("runId", err)


class PackageMcpErrorSurfacingTests(_TempServiceMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.root = self._tmp_dir()
        self.packages_root = self.root / "packages"
        _write_pkg(self.packages_root, "pkg_err", tool_name="run_pkg_err")
        _write_pkg(self.packages_root, "pkg_other", tool_name="run_pkg_other")
        self.credit_repo = MemoryCreditRepo()
        await self.credit_repo.apply_delta(
            user_id="u1", delta_units=100000, kind="grant", ref_type="test", ref_id="mcp-seed",
            idempotency_key="mcp-seed:u1", actor_user_id=None, note="seed",
        )
        self.repo = MemoryPackageRepo(credit_repo=self.credit_repo)
        self.worker = _ScriptedWorker()
        self.svc = CodePackageService(self.repo, packages_root=self.packages_root, js_worker=self.worker)  # type: ignore[arg-type]
        self.principal = Principal("u1", "Alice", "user", True, package_ids=("pkg_err", "pkg_other"))

        app = FastAPI()
        install_error_handlers(app, redact_errors=False)

        async def resolve_context(_request: Request) -> RequestContext:
            return RequestContext(
                request_id="req-err-surface",
                public_user_only=False,
                is_public_entry=False,
                principal=self.principal,
            )

        app.include_router(
            create_package_mcp_router(
                self.svc,  # type: ignore[arg-type]
                resolve_context,
                release_id="test-rel",
                mount_root_mcp=True,
            )
        )
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mcp.test")
        )

    async def _call(self, path: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        resp = await self.client.post(
            path,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertIn("result", body, body)
        return body["result"]

    async def test_failed_action_run_returns_mcp_error_and_keeps_data(self) -> None:
        secret = SK + "mcpsecret123456789"
        self.worker.handlers.append(
            JsWorkerError(
                "STORY_TOO_SHORT",
                f"正文门禁未过 message: 至少需要 300 字，当前只有 120 字 api_key={secret}",
            )
        )
        path = "/mcp/packages/pkg_err"
        res = await self._call(path, "run_pkg_err", {"prompt": "hi", "clientRequestId": f"fail-{uuid4().hex[:8]}"})
        sc = res["structuredContent"]
        self.assertTrue(res["isError"], sc)
        self.assertIs(sc["ok"], False)
        self.assertEqual(sc["error"]["code"], "STORY_TOO_SHORT")
        self.assertIn("至少需要 300 字，当前只有 120 字", sc["error"]["message"])
        self.assertNotIn(secret, sc["error"]["message"])
        self.assertEqual(sc["data"]["status"], "failed")
        self.assertEqual(sc["data"]["snapshot"]["error"]["code"], "STORY_TOO_SHORT")
        self.assertEqual(sc["data"]["snapshot"]["error"]["message"], sc["error"]["message"])
        self.assertNotIn("cancelled", sc)
        self.assertEqual(json.loads(res["content"][0]["text"]), sc)

        run_id = sc["data"]["packageRunId"]
        # get_run_status on package path AND base path (/mcp resolves to base with 2 packages)
        for qpath in ("/mcp/packages/pkg_err", "/mcp"):
            st = await self._call(qpath, "get_run_status", {"packageRunId": run_id})
            self.assertTrue(st["isError"], st)
            self.assertIs(st["structuredContent"]["ok"], False)
            self.assertEqual(st["structuredContent"]["error"]["code"], "STORY_TOO_SHORT")
            self.assertEqual(st["structuredContent"]["data"]["status"], "failed")

        # base path cancel_run / action tool also covered by shared wrapper; check base wait_run too
        w_base = await self._call("/mcp", "wait_run", {"packageRunId": run_id, "timeoutSeconds": 2})
        self.assertTrue(w_base["isError"], w_base)
        self.assertIs(w_base["structuredContent"]["ok"], False)

        # wait_run on terminal failed run also reports failure (not timedOut)
        wr = await self._call("/mcp/packages/pkg_err", "wait_run", {"packageRunId": run_id, "timeoutSeconds": 2})
        self.assertTrue(wr["isError"], wr)
        self.assertIs(wr["structuredContent"]["ok"], False)
        self.assertIs(wr["structuredContent"]["data"]["timedOut"], False)

    async def test_completed_and_async_running_stay_non_error(self) -> None:
        done = await self._call("/mcp/packages/pkg_err", "run_pkg_err", {"prompt": "ok", "clientRequestId": f"done-{uuid4().hex[:8]}"})
        self.assertFalse(done["isError"], done)
        self.assertIs(done["structuredContent"]["ok"], True)
        self.assertEqual(done["structuredContent"]["data"]["status"], "completed")
        self.assertNotIn("cancelled", done["structuredContent"])
        self.assertNotIn("error", done["structuredContent"])

        release = asyncio.Event()

        async def slow_ok(method: str, params: dict[str, Any], callbacks: Any) -> dict[str, Any]:
            await release.wait()
            return {"result": {"outputs": {"ok": True}}}

        self.worker.handlers.append(slow_ok)
        running = await self._call(
            "/mcp/packages/pkg_err", "run_pkg_err", {"prompt": "bg", "asyncMode": True, "clientRequestId": f"bg-{uuid4().hex[:8]}"}
        )
        self.assertFalse(running["isError"], running)
        self.assertIs(running["structuredContent"]["ok"], True)
        self.assertEqual(running["structuredContent"]["data"]["status"], "running")
        self.assertNotIn("cancelled", running["structuredContent"])

        # Running row on get_run_status / wait_run timeout is also non-error.
        run_id = running["structuredContent"]["data"]["packageRunId"]
        st = await self._call("/mcp/packages/pkg_err", "get_run_status", {"packageRunId": run_id})
        self.assertFalse(st["isError"])
        self.assertEqual(st["structuredContent"]["data"]["status"], "running")
        wt = await self._call("/mcp/packages/pkg_err", "wait_run", {"packageRunId": run_id, "timeoutSeconds": 1})
        self.assertFalse(wt["isError"])
        self.assertIs(wt["structuredContent"]["data"]["timedOut"], True)

        release.set()
        for task in list(self.svc._active_tasks.values()):
            await asyncio.wait_for(asyncio.shield(task), timeout=5)

    async def test_cancelled_run_has_explicit_cancel_semantics(self) -> None:
        self.worker.handlers.append(asyncio.CancelledError())
        res = await self._call(
            "/mcp/packages/pkg_err", "run_pkg_err", {"prompt": "hi", "clientRequestId": f"canc-{uuid4().hex[:8]}"}
        )
        sc = res["structuredContent"]
        self.assertFalse(res["isError"], sc)
        self.assertIs(sc["ok"], True)
        self.assertIs(sc.get("cancelled"), True)
        self.assertEqual(sc["error"]["code"], "PACKAGE_RUN_CANCELLED")
        self.assertEqual(sc["data"]["snapshot"]["error"]["code"], "PACKAGE_RUN_CANCELLED")

        run_id = sc["data"]["packageRunId"]
        st = await self._call("/mcp/packages/pkg_err", "get_run_status", {"packageRunId": run_id})
        self.assertFalse(st["isError"])
        self.assertIs(st["structuredContent"].get("cancelled"), True)
        self.assertIs(st["structuredContent"]["ok"], True)

        cr = await self._call("/mcp/packages/pkg_err", "cancel_run", {"packageRunId": run_id})
        self.assertFalse(cr["isError"])
        self.assertIs(cr["structuredContent"]["ok"], True)
        self.assertIs(cr["structuredContent"].get("cancelled"), True)

    async def test_failed_cancel_reason_fallback_uses_top_level_cancel_reason(self) -> None:
        from backend.contracts.package_mcp import _run_result_envelope

        data = {
            "packageRunId": "run-cancel-reason-only",
            "packageId": "pkg_err",
            "status": "failed",
            "cancelReason": "user_cancelled",
            "snapshot": {"cancelReason": None},
        }
        body, is_error = _run_result_envelope(data, "rid-1")
        self.assertFalse(is_error)
        self.assertIs(body["ok"], True)
        self.assertIs(body.get("cancelled"), True)
        self.assertEqual(body["error"]["code"], "PACKAGE_RUN_CANCELLED")

        # Running run with cancelReason on top level must NOT be treated as cancelled terminal.
        running = dict(data, status="running")
        r_body, r_is_error = _run_result_envelope(running, "rid-2")
        self.assertFalse(r_is_error)
        self.assertNotIn("cancelled", r_body)

    async def test_duplicate_client_request_id_remains_error_unchanged(self) -> None:
        req_id = f"dup-{uuid4().hex[:8]}"
        first = await self._call("/mcp/packages/pkg_err", "run_pkg_err", {"prompt": "hi", "clientRequestId": req_id})
        self.assertFalse(first["isError"])
        second = await self._call("/mcp/packages/pkg_err", "run_pkg_err", {"prompt": "hi", "clientRequestId": req_id})
        self.assertTrue(second["isError"])
        sc = second["structuredContent"]
        self.assertIs(sc["ok"], False)
        self.assertEqual(sc["error"]["code"], "PACKAGE_RUN_ALREADY_EXISTS")
        self.assertNotIn("cancelled", sc)


if __name__ == "__main__":
    unittest.main()
