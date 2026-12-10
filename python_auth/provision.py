"""Explicit offline bootstrap for a new private database; never called by the runtime."""
from pathlib import Path
import re

from .authority import make_password_verifier, _transaction


def check_fresh_private(cur, login_role, guard_role, *, disposable=False):
    """Read-only gate shared by bootstrap and the optional disposable contract."""
    cur.execute("""SELECT current_user, current_database(), d.datdba=current_user::regrole::oid,
          current_setting('server_version_num')::int, inet_server_addr()::text, inet_server_port()
          FROM pg_database d WHERE datname=current_database()""")
    owner, db, owns, version, host, port = cur.fetchone()
    if (not re.fullmatch(r"zane_auth_test_[a-z0-9_]+" if disposable else r"zane_auth_(?:test|private)_[a-z0-9_]+", db) or not owns
            or len({owner, login_role, guard_role}) != 3 or not 190000 <= version < 200000
            or host not in ("127.0.0.1/32", "127.0.0.1", "::1/128", "::1") or port <= 1024 or port in (5432, 8799, 8800)):
        raise ValueError("dedicated new loopback PostgreSQL 19 private database required")
    cur.execute("""SELECT rolname FROM pg_roles r WHERE rolname=ANY(%s) AND NOT
          (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
          AND NOT EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member=r.oid OR m.roleid=r.oid)""",
                ([owner, login_role, guard_role],))
    if {r[0] for r in cur.fetchall()} != {owner, login_role, guard_role}:
        raise ValueError("three separate unprivileged private roles required")
    cur.execute("SELECT EXISTS(SELECT 1 FROM pg_default_acl WHERE defaclrole=current_user::regrole::oid)")
    if cur.fetchone() != (False,):
        raise ValueError("fresh dedicated owner must not have custom default grants")
    cur.execute("""SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=ANY(%s) AND
        (has_database_privilege(rolname,current_database(),'CREATE') OR has_schema_privilege(rolname,'public','CREATE')))""",
                ([login_role,guard_role],))
    if cur.fetchone() != (False,):
        raise ValueError("runtime roles must not have database or public schema CREATE")
    cur.execute("""SELECT count(*) FROM pg_namespace WHERE nspname NOT IN ('pg_catalog','pg_toast',
                'information_schema','public') AND nspname NOT LIKE 'pg_temp_%' AND nspname NOT LIKE 'pg_toast_temp_%'""")
    if cur.fetchone() != (0,):
        raise ValueError("empty private database required")
    cur.execute("""SELECT EXISTS(SELECT 1 FROM pg_class WHERE relnamespace='public'::regnamespace)
                  OR EXISTS(SELECT 1 FROM pg_proc WHERE pronamespace='public'::regnamespace)
                  OR EXISTS(SELECT 1 FROM pg_type WHERE typnamespace='public'::regnamespace)""")
    if cur.fetchone() != (False,):
        raise ValueError("empty public schema required")


def provision_private(connect_owner, login_role, guard_role, *, account_id, username, display_name, password):
    """Own one new database, install the schema/ACL atomically and seed one private admin."""
    from psycopg import sql  # optional; importing the candidate requires only the standard library

    if (not all(isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,62}", v) for v in (login_role, guard_role))
            or login_role == guard_role or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", account_id)
            or not re.fullmatch(r"[a-zA-Z0-9_.-]{3,64}", username) or not 1 <= len(display_name.strip()) <= 100):
        raise ValueError("invalid explicit private bootstrap arguments")
    verifier = make_password_verifier(password)
    with _transaction(connect_owner) as cur:
        check_fresh_private(cur, login_role, guard_role)
        cur.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        for role in (login_role, guard_role):
            cur.execute(sql.SQL("GRANT USAGE ON SCHEMA zane_auth_private TO {}").format(sql.Identifier(role)))
        login = sql.Identifier(login_role)
        cur.execute(sql.SQL("GRANT SELECT(id,username,role,enabled,auth_version,password_verifier) "
                            "ON zane_auth_private.accounts TO {}").format(login))
        for name in ("issue_session(text,bigint,text,bytea)", "pin_identity(bytea)", "pin_for_logout(bytea)",
                     "revoke_session(bytea)"):
            # All function names and argument types are fixed source constants.
            cur.execute(sql.SQL("GRANT EXECUTE ON FUNCTION zane_auth_private.{} TO {}").format(sql.SQL(name), login))
        cur.execute(sql.SQL("GRANT EXECUTE ON FUNCTION zane_auth_private.pin_admin(bytea,text) TO {}")
                    .format(sql.Identifier(guard_role)))
        cur.execute("INSERT INTO zane_auth_private.accounts(id,username,display_name,role,password_verifier) "
                    "VALUES(%s,%s,%s,'admin',%s)", (account_id, username.lower(), display_name.strip(), verifier))
