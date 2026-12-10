"""Frozen Node HTTP reference vs the Python source. All identities, paths and data are synthetic."""
import base64
import hashlib
import http.client
import json
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import MagicMock
from uuid import UUID
from wsgiref.simple_server import make_server

from qwen_reader import ApiError, create_app, make_reader
from qwen_reader.__main__ import QuietHandler
from qwen_reader.route import DOCUMENT_KEY, PATH


GOLDEN = json.loads((Path(__file__).with_name("fixtures") / "qwen-read-golden.json").read_text(encoding="utf-8"))
ROWS = GOLDEN["observations"]
TAG = ROWS["fresh"]["etag"]
ADMIN = {"Authorization": "Bearer fixture-admin"}
SAVED = {"id": "qwen-tts", "modelPath": "S:/synthetic/models", "device": "cpu", "revision": 1,
         "enabled": False, "runnerPath": "S:/synthetic/runner.py", "timeoutSeconds": 18, "pythonPath": "S:/synthetic/python.exe"}
PARTIAL = {"revision": 2, "pythonPath": "S:/synthetic/only"}


def fixture_gate(env):
    # Test identities only. Product code never maps a request header, bearer or cookie to a role.
    bearer = env.get("HTTP_AUTHORIZATION", "")
    cookie = next((v.strip()[13:] for v in env.get("HTTP_COOKIE", "").split(";")
                   if v.strip().startswith("zane_session=")), "")
    token = bearer[7:] if bearer.startswith("Bearer ") else cookie
    if not token or len(token) > 512:
        raise ApiError(401, "AUTH_REQUIRED", "请登录或配置AI凭证")
    if token not in ("fixture-admin", "fixture-user"):
        raise ApiError(401, "AUTH_REQUIRED", "登录或AI凭证已失效")
    if env.get("HTTP_X_ZANE_ACTOR") and env["HTTP_X_ZANE_ACTOR"] != token:
        raise ApiError(409, "IDENTITY_CHANGED", "登录身份已变化，请重新加载页面")
    if token != "fixture-admin":
        raise ApiError(403, "ADMIN_REQUIRED", "需要管理员权限")
    return True


@contextmanager
def listener(app):
    with make_server("127.0.0.1", 0, app, handler_class=QuietHandler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(3)
            assert not thread.is_alive()


def get(port, method="GET", target=PATH, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, target, headers={"Accept-Encoding": "identity", **(ADMIN if headers is None else headers)})
        reply = conn.getresponse()
        return reply.status, {k.lower(): v for k, v in reply.getheaders()}, reply.read()
    finally:
        conn.close()


class QwenReadTests(unittest.TestCase):
    def observation(self, reply):
        status, fields, raw = reply
        rid = fields["x-request-id"]
        self.assertEqual(UUID(rid).version, 4)
        self.assertNotIn("x-powered-by", fields)
        self.assertNotIn("www-authenticate", fields)
        etag = fields.get("etag")
        body = json.loads(raw) if raw else ""
        if raw:
            self.assertEqual(int(fields["content-length"]), len(raw))
        if isinstance(body, dict) and "requestId" in body:
            self.assertEqual(body["requestId"], rid)
            self.assertEqual(list(body), ["error", "code", "requestId"])
            digest = base64.b64encode(hashlib.sha1(raw, usedforsecurity=False).digest()).decode()[:27]
            self.assertEqual(etag, f'W/"{len(raw):x}-{digest}"')
            body["requestId"], etag = "<matches-header>", "<weak-etag-depends-on-unredacted-request-id>"
        return {"status": status, "cache": fields.get("cache-control"), "type": fields.get("content-type"),
                "allow": fields.get("allow"), "length": fields.get("content-length"), "etag": etag,
                "vary": fields.get("vary"), "requestIdHeader": True, "body": body}

    def test_node_19_over_loopback(self):
        row, reads = None, []
        def read(*key):
            self.assertEqual(key, DOCUMENT_KEY)
            reads.append(key)
            return row
        cases = {
            "fresh": {}, "repeat": {}, "bareQuestion": {"target": PATH+"?"}, "slash": {"target": PATH+"/"},
            "unknownKeyEmptyValue": {"target": PATH+"?x="}, "unknownKeyRepeated": {"target": PATH+"?x=a&x=b"},
            "unauth": {"headers": {}}, "badBearer": {"headers": {"Authorization": "Bearer invalid"}},
            "userBadQuery": {"headers": {"Authorization": "Bearer fixture-user"}, "target": PATH+"?x="},
            "wrongActor": {"headers": {**ADMIN, "X-Zane-Actor": "another-fixture"}},
            "cookieAdmin": {"headers": {"Cookie": "zane_session=fixture-admin"}},
            "cookieAdminButBadBearer": {"headers": {"Cookie": "zane_session=fixture-admin", "Authorization": "Bearer invalid"}},
            "head": {"method": "HEAD"}, "conditional": {"headers": {**ADMIN, "If-None-Match": TAG}},
            "conditionalNoCache": {"headers": {**ADMIN, "If-None-Match": TAG, "Cache-Control": "no-cache"}},
            "publicEvenAdmin": {}, "saved": {}, "afterStale": {}, "partialImport": {},
        }
        self.assertEqual(set(cases), set(ROWS))
        with listener(create_app(read, fixture_gate)) as private, listener(create_app(read, fixture_gate, public_entry=True)) as public:
            ids = set()
            for name, args in cases.items():
                with self.subTest(name=name):
                    before = len(reads)
                    row = SAVED if name in ("saved", "afterStale") else PARTIAL if name == "partialImport" else None
                    reply = get(public if name == "publicEvenAdmin" else private, **args)
                    expected = ROWS[name]
                    if isinstance(expected, str):
                        expected = ROWS[expected]
                    self.assertEqual(self.observation(reply), expected)
                    self.assertEqual(len(reads)-before, int(reply[0] in (200, 304)))
                    self.assertNotIn(reply[1]["x-request-id"], ids)
                    ids.add(reply[1]["x-request-id"])

    def test_fail_closed_and_no_implicit_connection(self):
        read = MagicMock(side_effect=AssertionError("unauthorized storage read"))
        for gate in (None, lambda env: False, lambda env: None):
            with listener(create_app(read, gate)) as port:
                self.assertEqual(get(port, target=PATH+"?x=", headers={**ADMIN, "X-Zane-Actor": "admin"})[0], 403)
        read.assert_not_called()
        # Ignore any host DB/auth settings: the no-config source entry must not bind or dial.
        env = {"SYSTEMROOT": os.environ.get("SYSTEMROOT", ""), "PYTHONUTF8": "1"}
        p = subprocess.run([sys.executable, "-B", "-m", "qwen_reader", "--serve-local"], timeout=5, env=env,
                           cwd=Path(__file__).resolve().parents[1], capture_output=True)
        self.assertEqual((p.returncode, p.stdout), (2, b""))

    def test_transaction_guard_and_private_errors(self):
        connect = MagicMock()
        conn = connect.return_value
        conn.info.transaction_status.name = "IDLE"
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ({"revision": 1},)
        reader = make_reader(connect)
        with self.assertRaises(ValueError):
            reader("@other", "settings", "qwen-tts")
        connect.assert_not_called()
        self.assertEqual(reader(*DOCUMENT_KEY), {"revision": 1})
        self.assertEqual(cursor.execute.call_args_list[0].args, ("SET TRANSACTION READ ONLY",))
        self.assertEqual(cursor.execute.call_args_list[1].args[1], DOCUMENT_KEY)
        conn.transaction.return_value.__exit__.assert_called_once()
        conn.close.assert_called_once()
        conn.reset_mock()
        conn.info.transaction_status.name = "INTRANS"
        with self.assertRaises(RuntimeError):
            reader(*DOCUMENT_KEY)
        conn.cursor.assert_not_called()
        conn.close.assert_called_once()
        with listener(create_app(lambda *_: {"revision": True, "internalPath": "/private-fixture"}, fixture_gate)) as port:
            status, _, body = get(port)
            self.assertEqual((status, json.loads(body)["code"]), (500, "INTERNAL_ERROR"))
            self.assertNotIn(b"private-fixture", body)


if __name__ == "__main__":
    unittest.main()
