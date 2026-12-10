"""Transport/unit gates only; see python_auth.fixtures.postgres_contract for real-PG evidence."""
import hashlib
from io import BytesIO
import json
import subprocess
import sys
from pathlib import Path
import unittest

from python_auth import AuthError, AuthEvidence, IngressPolicy, create_private_auth_app, request_evidence
from python_auth.http import COOKIE, LOGIN, LOGOUT, SELF, STATUS, LoginLimiter


class Stub:
    def __init__(self):
        self.calls = []
    def initialized(self):
        self.calls.append("status")
        return True
    def login(self, name, password):
        self.calls.append("login")
        return {"id": "fixture", "role": "admin"}, "private-fake-unit-credential"
    def account(self, evidence):
        self.calls.append("self")
        return {"id": "fixture", "role": "admin"}
    def logout(self, evidence):
        self.calls.append("logout")


def invoke(app, path, method="GET", data=b"", **extra):
    env = {"REQUEST_METHOD": method, "PATH_INFO": path, "HTTP_HOST": "private.local", "REMOTE_ADDR": "127.0.0.1",
           "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(data)), "wsgi.input": BytesIO(data), **extra}
    response = []
    raw = b"".join(app(env, lambda status, headers: response.extend((int(status[:3]), dict(headers)))))
    return *response, json.loads(raw)


class PrivateAuthHttpTest(unittest.TestCase):
    def setUp(self):
        self.db = Stub()
        self.app = create_private_auth_app(self.db, IngressPolicy("https://private.local"))
    def test_private_routes_and_live_cookie_do_not_grant_identity(self):
        for route in ("/api/auth/setup", "/api/auth/register", "/api/auth/cdk/login", "/api/v1/settings/qwen-tts"):
            self.assertEqual(invoke(self.app, route)[0], 404)
        for extra in ({"HTTP_X_ZANE_ROLE": "admin"}, {"HTTP_COOKIE": "zane_session=not-ours"},
                      {"HTTP_COOKIE": COOKIE+"=a; "+COOKIE+"=b"},
                      {"HTTP_AUTHORIZATION": "Basic other", "HTTP_COOKIE": COOKIE+"=a"}):
            self.assertEqual(invoke(self.app, SELF, **extra)[0], 401)
        self.assertEqual(self.db.calls, [])
        _, headers, status = invoke(self.app, STATUS)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual((status["initialized"], status["setupAllowed"], status["cdkLogin"]), (True, False, False))
        self.assertNotIn("user", status)
    def test_credentials_priority_redaction_and_limits(self):
        ev = request_evidence({"HTTP_COOKIE": COOKIE+"=wrong", "HTTP_AUTHORIZATION": "Bearer right", "HTTP_X_ZANE_ACTOR": "u"})
        self.assertEqual(ev, AuthEvidence(hashlib.sha256(b"right").digest(), "u"))
        self.assertNotIn("token_digest", repr(ev))
        for val in ("", "é", "x"*513, "a b"):
            with self.assertRaises(AuthError):
                AuthEvidence.from_token(val)
    def test_login_cookie_origin_and_input_contract(self):
        data = b'{"username":"admin","password":"demo"}'
        for extra in ({}, {"HTTP_ORIGIN": "https://other.local"}, {"HTTP_HOST": "other.local", "HTTP_X_FORWARDED_HOST": "private.local"},
                      {"HTTP_ORIGIN": "https://private.local", "HTTP_SEC_FETCH_SITE": "cross-site"}):
            self.assertEqual(invoke(self.app, LOGIN, "POST", data, **extra)[0], 403)
        kwargs = {"HTTP_ORIGIN": "https://private.local"}
        for bad in (b'{"username":"a","username":"b","password":"p"}', b'{"role":"admin"}', b'"x"', b'\xff'):
            self.assertEqual(invoke(self.app, LOGIN, "POST", bad, **kwargs)[0], 400)
        self.assertEqual(invoke(self.app, LOGIN, "POST", b"x"*4097, **kwargs)[0], 413)
        self.assertEqual(self.db.calls, [])
        code, headers, body = invoke(self.app, LOGIN, "POST", data, **kwargs)
        self.assertEqual(code, 200)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly; SameSite=Strict; Secure", cookie)
        self.assertNotIn("Domain=", cookie)
        self.assertNotIn("private-fake-unit-credential", str(body))
        self.assertEqual(invoke(self.app, LOGOUT, "POST", HTTP_COOKIE=cookie.split(";")[0])[0], 403)
        self.assertIn("Max-Age=0", invoke(self.app, LOGOUT, "POST", HTTP_COOKIE=cookie.split(";")[0], **kwargs)[1]["Set-Cookie"])
    def test_login_rate_limit_all_attempts_and_key_bounds(self):
        data = b'{"username":"a","password":"x"}'
        for _ in range(8):
            self.assertEqual(invoke(self.app, LOGIN, "POST", data, HTTP_ORIGIN="https://private.local")[0], 200)
        code, headers, body = invoke(self.app, LOGIN, "POST", data, HTTP_ORIGIN="https://private.local",
                                     HTTP_X_FORWARDED_FOR="192.0.2.1")
        self.assertEqual((code, body["code"]), (429, "LOGIN_RATE_LIMITED"))
        self.assertGreater(int(headers["Retry-After"]), 0)
        t = [0]; limits = LoginLimiter(lambda: t[0])
        for _ in range(8):
            with limits.attempt("A", "192.0.2.40"):
                pass
        with self.assertRaises(AuthError):
            with limits.attempt("a", "192.0.2.41"):
                pass
        t[0] = 901
        with limits.attempt("a", "192.0.2.41"):
            pass
    def test_no_public_listener_and_storage_failures_redacted(self):
        for value in ("http://192.0.2.1", "https://u:p@private.local", "https://private.local/path"):
            with self.assertRaises(ValueError):
                IngressPolicy(value)
        class Broken(Stub):
            def initialized(self):
                raise RuntimeError("never expose a credential or path")
        result = invoke(create_private_auth_app(Broken(), IngressPolicy("https://private.local")), STATUS)
        self.assertEqual((result[0], result[2]["code"]), (503, "PRIVATE_AUTH_UNAVAILABLE"))
        self.assertNotIn("never expose", str(result))

    def test_optimized_fixture_stops_before_driver_or_factory(self):
        probe = """import sys
sys.path.insert(0,'.')
from python_auth.fixtures.postgres_contract import run_contract
def forbidden():
    raise AssertionError('factory called')
try:
    run_contract(forbidden, forbidden, forbidden)
except RuntimeError as e:
    if 'assertions enabled' not in str(e) or 'psycopg' in sys.modules: raise
else:
    raise SystemExit(1)
"""
        for flag in ("-O", "-OO"):
            with self.subTest(flag=flag):
                subprocess.run([sys.executable, "-I", "-S", "-B", flag, "-c", probe],
                               cwd=Path(__file__).resolve().parents[1], check=True, timeout=5)
