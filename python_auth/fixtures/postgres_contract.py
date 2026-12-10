"""Manual only: three factories to new, disposable, local PG19 roles. Never take ambient DSNs."""
import http.client
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from queue import Queue
import secrets
import time
from threading import Thread
from wsgiref.simple_server import WSGIRequestHandler, make_server

from .. import AuthError, AuthEvidence, IngressPolicy, PostgresAuthority, create_private_auth_app, require_admin_in_tx
from ..authority import make_password_verifier
from ..http import COOKIE, LOGIN, LOGOUT, SELF, STATUS
from ..provision import check_fresh_private, provision_private


def run_contract(connect_owner, connect_login, connect_guard):
    if not __debug__:
        raise RuntimeError("private PG proof requires assertions enabled; no connection attempted")
    from psycopg import sql
    factories = (connect_owner, connect_login, connect_guard)
    info = []
    for opener in factories:
        with opener() as conn:
            if not conn.autocommit or conn.info.transaction_status.name != "IDLE":
                raise ValueError("fresh idle autocommit factories required")
            info.append(conn.execute("""SELECT current_database(),current_user,inet_server_addr()::text,inet_server_port(),
                  current_setting('server_version_num')::int FROM pg_roles WHERE rolname=current_user AND NOT
                  (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)""").fetchone())
    if (not all(info) or not info[0][0].startswith("zane_auth_test_") or
            len({(r[0], *r[2:]) for r in info}) != 1 or len({r[1] for r in info}) != 3 or
            info[0][2] not in ("127.0.0.1/32", "127.0.0.1", "::1/128", "::1") or info[0][3] <= 1024 or
            info[0][3] in (5432, 8799, 8800) or not 190000 <= info[0][4] < 200000):
        raise ValueError("three isolated roles in the same dedicated loopback PG19 test database required")
    owner_name, login_name, guard_name = (r[1] for r in info)
    pw = secrets.token_urlsafe(24)
    passed = []
    bootstrap = lambda: provision_private(connect_owner, login_name, guard_name, account_id="alpha",
                        username="private-admin", display_name="Private admin", password=pw)
    # A negative permission test never commits a GRANT and never REVOKEs an existing grant.
    with connect_owner() as owner, owner.transaction(force_rollback=True), owner.cursor() as cur:
        check_fresh_private(cur, login_name, guard_name, disposable=True)
        cur.execute(sql.SQL("ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO {}").format(sql.Identifier(guard_name)))
        try:
            check_fresh_private(cur, login_name, guard_name, disposable=True)
        except ValueError as denied:
            if "default grants" not in str(denied):
                raise
        else:
            raise AssertionError("unexpected inherited grant accepted")
        cur.execute("SELECT to_regnamespace('zane_auth_private') IS NULL")
        assert cur.fetchone() == (True,)
        passed.append("widened default ACL rejected inside rolled-back transaction")
    bootstrap()
    service = PostgresAuthority(connect_login)

    def verify(label, actual):
        if not actual:
            raise AssertionError(label)
        passed.append(label)

    def auth_error(fn, status, code):
        try:
            fn()
        except AuthError as error:
            return (error.status, error.code) == (status, code)
        return False

    def sql_denied(conn, statement):
        try:
            conn.execute(statement)
        except Exception as error:
            return getattr(error, "sqlstate", None) == "42501"
        return False

    @contextmanager
    def tx(opener):
        with opener() as c, c.transaction(), c.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            yield cur

    def guard(ev, write=None, opener=connect_guard):
        with tx(opener) as cur:
            result = require_admin_in_tx(cur, ev)
            if write:
                cur.execute("INSERT INTO zane_auth_probe.events(event) VALUES(%s)", (write,))
            return result

    def raw_gate(ev):
        with connect_guard() as c:
            return c.execute("SELECT * FROM zane_auth_private.pin_admin(%s,%s)",
                             (ev.token_digest, ev.expected_actor)).fetchone()

    def with_pid(opener, q):
        def connected():
            c = opener()
            q.put(c.info.backend_pid)
            return c
        return connected

    def wait_block(observe, waiter, holder):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            if holder in observe.execute("SELECT pg_blocking_pids(%s)", (waiter,)).fetchone()[0]:
                return
            time.sleep(.015)
        raise AssertionError("no observed PG row-lock wait")

    with connect_owner() as owner:
        verify("dedicated non-superuser owns fixed-path functions",
               owner.execute("""SELECT bool_and(p.proowner=current_user::regrole::oid
                    AND p.proconfig @> ARRAY['search_path=pg_catalog, pg_temp']) FROM pg_proc p
                    WHERE pronamespace='zane_auth_private'::regnamespace""").fetchone() == (True,))
        with connect_guard() as g:
            grants = g.execute("""SELECT proname FROM pg_proc WHERE pronamespace='zane_auth_private'::regnamespace
                     AND has_function_privilege(current_user,oid,'EXECUTE') ORDER BY 1""").fetchall()
            verify("guard only executes the minimal oracle", grants == [("pin_admin",)] and
                   not g.execute("SELECT has_schema_privilege(current_user,'zane_auth_private','CREATE')").fetchone()[0])
            verify("guard cannot read/modify accounts or sessions",
                   all(sql_denied(g, stmt) for stmt in ("SELECT id FROM zane_auth_private.accounts",
                       "SELECT token_digest FROM zane_auth_private.sessions", "UPDATE zane_auth_private.accounts SET role=role WHERE false",
                       "UPDATE zane_auth_private.sessions SET revoked_at=NULL WHERE false",
                       "SELECT zane_auth_private.revoke_session(NULL::bytea)")))
        with connect_login() as l:
            verify("login cannot elevate an account or directly alter sessions",
                   sql_denied(l,"UPDATE zane_auth_private.accounts SET role='admin' WHERE false")
                   and sql_denied(l,"UPDATE zane_auth_private.sessions SET revoked_at=NULL WHERE false"))
        verify("no public execute grants", owner.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_proc p,
                 LATERAL aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) acl
                 WHERE p.pronamespace='zane_auth_private'::regnamespace AND acl.grantee=0 AND
                 acl.privilege_type='EXECUTE')""").fetchone() == (True,))
        owner.execute("CREATE SCHEMA zane_auth_probe")
        owner.execute("CREATE TABLE zane_auth_probe.events(event text PRIMARY KEY)")
        owner.execute(sql.SQL("GRANT USAGE ON SCHEMA zane_auth_probe TO {}").format(sql.Identifier(guard_name)))
        owner.execute(sql.SQL("GRANT INSERT ON zane_auth_probe.events TO {}").format(sql.Identifier(guard_name)))
        owner.execute("INSERT INTO zane_auth_private.accounts(id,username,display_name,role,password_verifier) "
                      "VALUES('beta','private-user','User','user',%s)", (make_password_verifier(pw),))
        try:
            owner.execute("UPDATE zane_auth_private.accounts SET username='new-name' WHERE id='alpha'")
        except Exception as exc:
            assert getattr(exc, "sqlstate", None) == "P0001"
        verify("immutable login name", owner.execute("SELECT username FROM zane_auth_private.accounts WHERE id='alpha'")
               .fetchone() == ("private-admin",))

    # Exercise a real HTTP transport, not WSGI env dictionaries or header-selected roles.
    class Quiet(WSGIRequestHandler):
        def log_message(self, *args):
            pass
    with make_server("127.0.0.1", 0, lambda *_: [], handler_class=Quiet) as server:
        host = "127.0.0.1:" + str(server.server_port)
        origin = "http://" + host
        server.set_app(create_private_auth_app(service, IngressPolicy(origin)))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        def request(method, path, body=None, **headers):
            data = None if body is None else json.dumps(body).encode()
            if data is not None:
                headers.update({"Content-Type":"application/json", "Origin":origin})
            c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                c.request(method,path,data,headers)
                res = c.getresponse()
                return res.status, dict(res.getheaders()), json.loads(res.read())
            finally:
                c.close()
        try:
            status, _, flags = request("GET", STATUS)
            verify("HTTP status is capability not identity", status == 200 and flags["initialized"] and "user" not in flags)
            verify("bad login generic", request("POST", LOGIN, {"username":"missing","password":pw})[2]["code"]=="LOGIN_FAILED")
            status, hdr, body = request("POST",LOGIN,{"username":"PRIVATE-ADMIN","password":pw})
            ck = hdr["Set-Cookie"].split(";")[0]
            verify("genuine login only sets private cookie", status==200 and ck.startswith(COOKIE+"=")
                   and body["user"]["id"]=="alpha" and "password" not in str(body))
            token = ck.split("=",1)[1]
            ev = AuthEvidence.from_token(token, "alpha")
            s, h, user = request("GET",SELF,Cookie=ck)
            verify("HTTP real account + no-store", s==200 and h["Cache-Control"]=="no-store" and user["user"]==body["user"])
            verify("bad bearer takes precedence", request("GET",SELF,Cookie=ck,Authorization="Bearer not-an-issued-token")[0]==401)
            verify("actor mismatch", request("GET",SELF,Cookie=ck,**{"X-Zane-Actor":"beta"})[2]["code"]=="IDENTITY_CHANGED")
            verify("new authority instance can restore session", PostgresAuthority(connect_login).account(ev)["id"]=="alpha")
            with connect_owner() as o:
                stored = o.execute("SELECT token_digest,extract(epoch from (expires_at-created_at)) "
                                   "FROM zane_auth_private.sessions WHERE account_id='alpha'").fetchone()
                verify("only digest stored, expiry within 24h tolerance", stored[0]==ev.token_digest and
                       86399 <= float(stored[1]) <= 86401 and token.encode()!=stored[0])
            verify("genuine logout invalidates cookie", request("POST",LOGOUT,{},Cookie=ck)[0]==200 and
                   request("GET",SELF,Cookie=ck)[0]==401 and raw_gate(ev) is None)
        finally:
            server.shutdown()
            thread.join(3)
    admin = lambda: AuthEvidence.from_token(service.login("private-admin",pw)[1], "alpha")
    a = admin()
    user = AuthEvidence.from_token(service.login("private-user",pw)[1])
    verify("guard returns only admin subject", guard(a).id=="alpha" and raw_gate(a)==("OK","alpha"))
    verify("unauthenticated or ordinary callers disclose no subject",
           raw_gate(AuthEvidence.from_token("unknown-candidate")) is None and raw_gate(user)==("ADMIN_REQUIRED",None)
           and auth_error(lambda:guard(user),403,"ADMIN_REQUIRED"))
    wrong_actor = AuthEvidence(a.token_digest,"beta")
    verify("mismatched actor discloses no subject", raw_gate(wrong_actor)==("IDENTITY_CHANGED",None))

    with connect_owner() as observe, ThreadPoolExecutor(max_workers=1) as pool:
        # Holder has performed a real downgrade first but has not yet committed it.
        q = Queue()
        with connect_owner() as holder, holder.transaction():
            holder.execute("UPDATE zane_auth_private.accounts SET role='user' WHERE id='alpha'")
            waiter = pool.submit(lambda:auth_error(lambda:guard(a,"stale",with_pid(connect_guard,q)),401,"ACCOUNT_DISABLED"))
            wait_block(observe, q.get(timeout=3), holder.info.backend_pid)
        verify("earlier downgrade fenced across a real lock wait", waiter.result(timeout=4) and
               raw_gate(a)==("ACCOUNT_DISABLED",None) and
               observe.execute("SELECT count(*) FROM zane_auth_probe.events").fetchone()==(0,))
        observe.execute("UPDATE zane_auth_private.accounts SET role='admin' WHERE id='alpha'")
        a = admin()
        # Holder has pinned a valid principal and written. Logout cannot finish before its commit.
        q = Queue()
        with tx(connect_guard) as cur:
            require_admin_in_tx(cur,a)
            cur.execute("INSERT INTO zane_auth_probe.events VALUES('accepted')")
            waiter = pool.submit(PostgresAuthority(with_pid(connect_login,q)).logout, a)
            wait_block(observe, q.get(timeout=3), cur.connection.info.backend_pid)
        waiter.result(timeout=4)
        verify("earlier authorized write commits before logout", raw_gate(a) is None and
               observe.execute("SELECT event FROM zane_auth_probe.events").fetchall()==[("accepted",)])
        a = admin()
        # Use DB time, not the replay process clock, to pass expiry while a guard waits.
        q = Queue()
        with connect_owner() as holder, holder.transaction():
            holder.execute("SELECT id FROM zane_auth_private.accounts WHERE id='alpha' FOR UPDATE")
            observe.execute("UPDATE zane_auth_private.sessions SET expires_at=clock_timestamp()+interval '0.75 seconds' "
                            "WHERE token_digest=%s",(a.token_digest,))
            waiter = pool.submit(lambda:auth_error(lambda:guard(a,"expired",with_pid(connect_guard,q)),401,"AUTH_REQUIRED"))
            wait_block(observe, q.get(timeout=3), holder.info.backend_pid)
            end=time.monotonic()+4
            while not observe.execute("SELECT expires_at<=clock_timestamp() FROM zane_auth_private.sessions WHERE token_digest=%s",
                                      (a.token_digest,)).fetchone()[0]:
                if time.monotonic()>end:
                    raise AssertionError("database clock failed to reach expiry")
                time.sleep(.02)
        verify("expiry is evaluated after the lock wait", waiter.result(timeout=4) and raw_gate(a) is None)
        a = admin()
        observe.execute("UPDATE zane_auth_private.accounts SET enabled=false WHERE id='alpha'")
        verify("disable immediately invalidates account and guard", raw_gate(a)==("ACCOUNT_DISABLED",None)
               and auth_error(lambda:service.account(a),401,"ACCOUNT_DISABLED"))
        observe.execute("UPDATE zane_auth_private.accounts SET enabled=true WHERE id='alpha'")
        a = admin()
        new_pw = secrets.token_urlsafe(24)
        observe.execute("UPDATE zane_auth_private.accounts SET password_verifier=%s WHERE id='alpha'",(make_password_verifier(new_pw),))
        verify("password change invalidates session and old password", raw_gate(a)==("ACCOUNT_DISABLED",None)
               and auth_error(lambda:service.login("private-admin",pw),401,"LOGIN_FAILED"))
        verify("no unexpected business writes", observe.execute("SELECT event FROM zane_auth_probe.events").fetchall()==[("accepted",)])
    return passed
