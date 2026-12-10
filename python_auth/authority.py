"""Private PostgreSQL identity authority. No environment, listener, or existing-DB defaults."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass, field


class AuthError(Exception):
    def __init__(self, status, code, message, retry_after=None):
        super().__init__(message)
        self.status, self.code, self.retry_after = status, code, retry_after


def unauthorized():
    return AuthError(401, "AUTH_REQUIRED", "请登录或配置有效的私有凭证")


def failed_login():
    return AuthError(401, "LOGIN_FAILED", "账号、密码无效或账户已停用")


@dataclass(frozen=True, slots=True)
class AuthEvidence:
    """Trusted adapter output. Never take a digest from a request or serialize it."""
    token_digest: bytes = field(repr=False)
    expected_actor: str | None = None

    @classmethod
    def from_token(cls, token, expected_actor=None):
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,512}", token):
            raise unauthorized()
        if expected_actor is not None and (not isinstance(expected_actor, str) or len(expected_actor) > 128):
            raise AuthError(409, "IDENTITY_CHANGED", "登录身份已变化，请重新加载页面")
        return cls(hashlib.sha256(token.encode("ascii")).digest(), expected_actor or None)


@dataclass(frozen=True, slots=True)
class Principal:
    id: str
    role: str


def _evidence(evidence):
    if not isinstance(evidence, AuthEvidence) or type(evidence.token_digest) is not bytes or len(evidence.token_digest) != 32:
        raise unauthorized()
    return evidence


# Fixed bounded work: the stored string cannot choose CPU/memory parameters.
# A missing or malformed account performs the same KDF rather than returning early.
_DUMMY = "scrypt-v1:" + "00" * 16 + ":" + "00" * 32
_VERIFIER = re.compile(r"scrypt-v1:([0-9a-f]{32}):([0-9a-f]{64})\Z")


def _derive(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**15, r=8, p=3,
                          dklen=32, maxmem=64 * 1024 * 1024)


def make_password_verifier(password):
    """For explicitly provisioned offline accounts, never an HTTP operation."""
    if not isinstance(password, str) or not 10 <= len(password.encode("utf-16-le")) // 2 <= 256:
        raise ValueError("invalid private account password")
    salt = secrets.token_bytes(16)
    return "scrypt-v1:" + salt.hex() + ":" + _derive(password, salt).hex()


def _matches(password, encoded):
    found = _VERIFIER.fullmatch(encoded) if isinstance(encoded, str) else None
    match = found or _VERIFIER.fullmatch(_DUMMY)
    result = hmac.compare_digest(_derive(password, bytes.fromhex(match[1])), bytes.fromhex(match[2]))
    return bool(found and result)


@contextmanager
def _transaction(connect):
    conn = connect()
    try:
        if conn.info.transaction_status.name != "IDLE":
            raise RuntimeError("fresh idle auth connection required")
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            yield cur
    finally:
        conn.close()


def _active_transaction(cur):
    if cur.connection.info.transaction_status.name != "INTRANS":
        raise RuntimeError("active outer transaction required")
    cur.execute("SELECT current_setting('transaction_isolation')")
    if cur.fetchone() != ("read committed",):
        raise RuntimeError("READ COMMITTED required")


def _identity(cur, evidence, *, exclusive=False):
    ev = _evidence(evidence)
    _active_transaction(cur)
    sql = ("SELECT * FROM zane_auth_private.pin_for_logout(%s)" if exclusive else
           "SELECT * FROM zane_auth_private.pin_identity(%s)")
    cur.execute(sql, (ev.token_digest,))
    row = cur.fetchone()
    if row is None or row[2] is not True:
        raise unauthorized()
    public, version_ok, _ = row
    if public["enabled"] is not True or version_ok is not True:
        raise AuthError(401, "ACCOUNT_DISABLED", "账户已停用或会话已失效")
    if ev.expected_actor is not None and ev.expected_actor != public["id"]:
        raise AuthError(409, "IDENTITY_CHANGED", "登录身份已变化，请重新加载页面")
    return public


def require_admin_in_tx(cursor, evidence):
    """Return the current public principal or raise. Never commit/release outer locks."""
    ev = _evidence(evidence)
    _active_transaction(cursor)
    cursor.execute("SELECT * FROM zane_auth_private.pin_admin(%s,%s)", (ev.token_digest, ev.expected_actor))
    row = cursor.fetchone()
    if row is None:
        raise unauthorized()
    code, subject = row
    if code == "ACCOUNT_DISABLED":
        raise AuthError(401, code, "账户已停用或会话已失效")
    if code == "IDENTITY_CHANGED":
        raise AuthError(409, code, "登录身份已变化，请重新加载页面")
    if code == "ADMIN_REQUIRED":
        raise AuthError(403, "ADMIN_REQUIRED", "需要管理员权限")
    if code != "OK" or not isinstance(subject, str) or not subject:
        raise RuntimeError("invalid private authority decision")
    return Principal(subject, "admin")


class PostgresAuthority:
    """Private login-service connection factory: fresh, exclusive Psycopg connections."""
    def __init__(self, connect):
        self._connect = connect

    def initialized(self):
        with _transaction(self._connect) as cur:
            cur.execute("SELECT EXISTS(SELECT 1 FROM zane_auth_private.accounts WHERE enabled AND role='admin')")
            return cur.fetchone()[0]

    def login(self, username, password):
        with _transaction(self._connect) as cur:
            cur.execute("SELECT id,auth_version,password_verifier FROM zane_auth_private.accounts WHERE username=%s",
                        (username.lower(),))
            row = cur.fetchone()
        # No database transaction during slow password verification.
        if not _matches(password, row[2] if row else None) or row is None:
            raise failed_login()
        token = secrets.token_urlsafe(32)
        digest = AuthEvidence.from_token(token).token_digest
        with _transaction(self._connect) as cur:
            cur.execute("SELECT zane_auth_private.issue_session(%s,%s,%s,%s)", (*row, digest))
            public, = cur.fetchone()
            if public is None:
                raise failed_login()
        # Commit succeeded before a raw token can be delivered. On uncertain commit never retry.
        return public, token

    def account(self, evidence):
        with _transaction(self._connect) as cur:
            return _identity(cur, evidence)

    def logout(self, evidence):
        with _transaction(self._connect) as cur:
            _identity(cur, evidence, exclusive=True)
            cur.execute("SELECT zane_auth_private.revoke_session(%s)", (evidence.token_digest,))
            if cur.fetchone() != (True,):
                raise unauthorized()
