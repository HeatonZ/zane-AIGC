"""Private PATCH admission/projection and ephemeral HTTP. No real credentials, database or model."""
import io
import json
import unittest
from unittest.mock import Mock

from qwen_reader.patch_contract import MAX_SETTINGS_BODY, cookie_origin_allowed, prepare_update, project_confirmed, read_json
from qwen_reader.route import ApiError, json_bytes, weak_etag


FULL = {"revision": 0, "enabled": False, "pythonPath": " S:\\synthetic\\python.exe ", "runnerPath": " /synthetic/qwen-runner.py ",
        "modelPath": " S:/synthetic/models ", "device": " cpu:test ", "timeoutSeconds": 18}


class PrivatePatchContract(unittest.TestCase):
    def test_two_confirmed_node_wire_receipts_with_full_replacement(self):
        for raw, size, tag in ((FULL, 285, 'W/"11d-XLKoI4BPO+OkMROQ4nc7srBpspg"'),
                               ({k: (1 if k == "revision" else v) for k, v in FULL.items()
                                 if k not in ("device", "timeoutSeconds")}, 284, 'W/"11c-MEkwAmPjmTEA7CY1W4mCt4jw+hc"')):
            dto = prepare_update(raw)
            self.assertEqual((dto.python_path, dto.runner_path, dto.model_path),
                             ("S:\\synthetic\\python.exe", "/synthetic/qwen-runner.py", "S:/synthetic/models"))
            snap = {"id": "qwen-tts", "revision": dto.revision + 1, "enabled": dto.enabled, "pythonPath": dto.python_path,
                    "runnerPath": dto.runner_path, "modelPath": dto.model_path, "device": dto.device, "timeoutSeconds": dto.timeout_seconds}
            receipt = project_confirmed(snap, dto.revision)
            self.assertEqual((len(receipt), receipt["configured"], receipt["enabled"]), (11, True, False))
            self.assertEqual((len(json_bytes(receipt)), weak_etag(json_bytes(receipt))), (size, tag))
            self.assertEqual(prepare_update({**raw, "revision": float(dto.revision)}).revision, dto.revision)
        for bad in (None, {}, {**snap, "revision": 1}, {**snap, "id": "other"}, {**snap, "extra": 1}):
            with self.assertRaises(RuntimeError):
                project_confirmed(bad, 1)

    def test_strict_fields_defaults_paths_and_jsonb_unicode(self):
        for patch in ({"enabled": 1}, {"revision": -1}, {"revision": 0.2}, {"pythonPath": ""},
                      {"modelPath": " ".ljust(20)}, {"modelPath": "relative"}, {"runnerPath": "//not-local"},
                      {"device": "  "}, {"timeoutSeconds": 3601}, {"device": "x\0y"},
                      {"runnerPath": "/x\ud800"}, {"configured": True}, {"nextAction": "write"}):
            with self.subTest(keys=list(patch)), self.assertRaises(ApiError) as err:
                prepare_update({**FULL, **patch})
            self.assertEqual((err.exception.status, err.exception.code), (400, "QWEN_TTS_INVALID_CONFIG"))
        for missing in ("enabled", "modelPath", "revision"):
            with self.assertRaises(ApiError):
                prepare_update({k: v for k, v in FULL.items() if k != missing})
        self.assertEqual(prepare_update({**FULL, "device": "\ufeff🌙 "}).device, "🌙")
        self.assertEqual(prepare_update({**FULL, "pythonPath": "/" + "🌙"*511 + "a"}).python_path[-1], "a")
        with self.assertRaises(ApiError):
            prepare_update({**FULL, "pythonPath": "/" + "🌙"*512})

    def test_body_is_bounded_and_parse_errors_do_not_disclose_content(self):
        body = json.dumps(FULL).encode()
        env = {"CONTENT_TYPE": "application/json; charset=utf-8", "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body)}
        self.assertEqual(read_json(env), FULL)
        stream = Mock()
        for changes, code in (({"CONTENT_LENGTH": str(MAX_SETTINGS_BODY+1)}, 413), ({"CONTENT_LENGTH": ""}, 411),
                              ({"CONTENT_TYPE": "text/plain"}, 400), ({"HTTP_CONTENT_ENCODING": "gzip"}, 415)):
            with self.assertRaises(ApiError) as err:
                read_json({**env, **changes, "wsgi.input": stream})
            self.assertEqual(err.exception.status, code)
        stream.read.assert_not_called()
        for invalid in (b'{"private":', b'{"n": NaN}', b'\xff'):
            with self.assertRaises(ApiError) as err:
                read_json({**env, "CONTENT_LENGTH": str(len(invalid)), "wsgi.input": io.BytesIO(invalid)})
            self.assertEqual(err.exception.code, "INVALID_JSON")
            self.assertNotIn("private", str(err.exception))
        origin = "http://127.0.0.1:43210"
        self.assertTrue(cookie_origin_allowed({"HTTP_ORIGIN": origin}, origin))
        self.assertFalse(cookie_origin_allowed({"HTTP_ORIGIN": "http://other", "HTTP_HOST": "other"}, origin))
        self.assertFalse(cookie_origin_allowed({}, origin))
        from qwen_reader.private_patch import _private_origin
        self.assertTrue(_private_origin("http://[::1]:43210"))
        for unsafe in ("null", "*", "http://0.0.0.0:8080", "http://127.0.0.1", "http://user@127.0.0.1:99",
                       "http://127.0.0.1:80/path", "http://127.0.0.1:99?", "http://127.0.0.1:99#x"):
            self.assertFalse(_private_origin(unsafe))


    def test_private_loopback_status_order_receipts_and_unknown_write_outcome(self):
        from http.client import HTTPConnection
        from uuid import UUID
        from qwen_reader.private_patch import BoundWrite, _create_patch_transport
        from qwen_reader.route import PATH
        from scripts.test_qwen_settings_read import listener
        calls, seen = [], set()
        def commit(v):
            calls.append(v.revision)
            if isinstance(outcome, Exception):
                raise outcome
            return {"id": "qwen-tts", "revision": v.revision+1, "enabled": v.enabled, "pythonPath": v.python_path,
                    "runnerPath": v.runner_path, "modelPath": v.model_path, "device": v.device, "timeoutSeconds": v.timeout_seconds}
        def begin(env):
            # Explicit test stand-in, NOT real authentication or PostgreSQL evidence.
            bearer = env.get("HTTP_AUTHORIZATION")
            if bearer == "Bearer fixture-user":
                raise ApiError(403, "ADMIN_REQUIRED", "需要管理员权限")
            if bearer != "Bearer fixture-admin" and env.get("HTTP_COOKIE") != "zane_private_session=fixture":
                raise ApiError(401, "AUTH_REQUIRED", "请登录或配置AI凭证")
            return BoundWrite(commit)
        def proxy(env, start):
            return app(env, start)
        with listener(proxy) as port:
            origin = f"http://127.0.0.1:{port}"
            app = _create_patch_transport(begin, trusted_origin=origin)
            def hit(status, code, headers, target=PATH, raw=FULL):
                client = HTTPConnection("127.0.0.1", port, timeout=4)
                try:
                    client.request("PATCH", target, body=json.dumps(raw).encode(), headers={"Content-Type": "application/json", **headers})
                    reply = client.getresponse()
                    data = reply.read()
                    parsed = json.loads(data)
                    self.assertEqual(reply.status, status)
                    self.assertEqual(reply.getheader("Cache-Control"), "no-store")
                    self.assertEqual(reply.getheader("ETag"), weak_etag(data))
                    self.assertEqual(int(reply.getheader("Content-Length")), len(data))
                    rid = reply.getheader("X-Request-ID")
                    self.assertEqual(UUID(rid).version, 4)
                    self.assertNotIn(rid, seen)
                    seen.add(rid)
                    if code:
                        self.assertEqual((parsed["code"], parsed["requestId"]), (code, rid))
                        self.assertIsNone(reply.getheader("Vary"))
                    else:
                        self.assertEqual(reply.getheader("Vary"), "Accept-Encoding")
                        self.assertEqual(reply.getheader("ETag"), 'W/"11d-XLKoI4BPO+OkMROQ4nc7srBpspg"')
                    return parsed
                finally:
                    client.close()
            admin = {"Authorization": "Bearer fixture-admin"}
            cookie = {"Cookie": "zane_private_session=fixture"}
            outcome = None
            hit(401, "AUTH_REQUIRED", {}, PATH+"?wrong=", {})
            hit(403, "ADMIN_REQUIRED", {"Authorization": "Bearer fixture-user"}, PATH+"?wrong=", {})
            hit(400, "QWEN_TTS_INVALID_SETTINGS", admin, PATH+"?wrong=", {})
            hit(400, "QWEN_TTS_INVALID_CONFIG", admin, raw={**FULL, "configured": True})
            hit(403, "INVALID_REQUEST_ORIGIN", {**cookie, "Origin": "http://other"}, raw={})
            hit(403, "INVALID_REQUEST_ORIGIN", cookie)
            hit(400, "QWEN_TTS_INVALID_SETTINGS", {**cookie, "Origin": origin}, PATH+"?bad", {})
            hit(403, "INVALID_REQUEST_ORIGIN", {**admin, "Host": "not-the-pinned-host"})
            hit(403, "INVALID_REQUEST_ORIGIN", {**admin, "Origin": "http://wrong.example"})
            hit(403, "INVALID_REQUEST_ORIGIN", {**admin, "Sec-Fetch-Site": "cross-site"})
            self.assertEqual(calls, [])
            self.assertEqual(hit(200, None, admin)["revision"], 1)
            outcome = ApiError(409, "RESOURCE_REVISION_CONFLICT", "Qwen3-TTS 配置已变化，请重新读取同一配置后核对")
            hit(409, "RESOURCE_REVISION_CONFLICT", admin)
            outcome = ApiError(403, "ADMIN_REQUIRED", "需要管理员权限")
            hit(403, "ADMIN_REQUIRED", admin)
            outcome = RuntimeError("simulated lost ack / confidential")
            result = hit(503, "QWEN_TTS_WRITE_UNCONFIRMED", admin)
            self.assertNotIn("confidential", result["error"])
            self.assertEqual(calls, [0, 0, 0, 0])  # one call per accepted write; the unknown write wasn't retried
            app = _create_patch_transport(begin, trusted_origin=origin, public_entry=True)
            hit(404, "PUBLIC_ENDPOINT_UNAVAILABLE", admin)
            self.assertEqual(calls, [0, 0, 0, 0])


if __name__ == "__main__":
    unittest.main()
