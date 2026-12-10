"""Explicit, loopback-only source launcher. No workbench auth/DSN is discovered or inferred."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from wsgiref.simple_server import WSGIRequestHandler, make_server

from . import create_app, make_reader


class StartupError(Exception):
    pass


def configured_app(settings):
    """Assembly is explicit. No connection is made until an authorized, valid GET/HEAD."""
    spec = settings.get("ZANE_QWEN_PILOT_AUTHORIZER", "")
    dsn = settings.get("ZANE_QWEN_PILOT_DSN", "")
    module, colon, name = spec.partition(":")
    if not dsn or not colon or not name.isidentifier() or not all(p.isidentifier() for p in module.split(".")):
        raise StartupError("set an explicit pilot DSN and trusted module:authorizer; no listener started")
    try:
        authorize = getattr(importlib.import_module(module), name)
        if not callable(authorize):
            raise TypeError()
    except Exception:
        raise StartupError("trusted authorizer could not be loaded; no listener started") from None
    try:
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        if psycopg.__version__ != "3.3.10" or psycopg.pq.__impl__ != "python":
            raise ValueError()
        info = conninfo_to_dict(dsn)
        host = info.get("host")
        if (host not in ("127.0.0.1", "::1") or "service" in info or info.get("hostaddr", host) != host
                or not all(info.get(key) for key in ("dbname", "user", "port"))):
            raise ValueError()
        if not 1 <= int(info["port"]) <= 65535:
            raise ValueError()
    except Exception:
        # Do not echo a DSN, driver exception or a password when reporting bad setup.
        raise StartupError("need the locked pure Psycopg driver/libpq and an explicit local pilot database") from None
    def connect():
        return psycopg.connect(dsn, hostaddr=host, connect_timeout=5,
                               options="-c default_transaction_read_only=on")
    return create_app(make_reader(connect), authorize)


class QuietHandler(WSGIRequestHandler):
    def log_message(self, fmt, *args):
        # This bounded pilot does not log request paths, query strings or identities.
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve-local", action="store_true", help="explicitly opt in to a private local listener")
    if not parser.parse_args(argv).serve_local:
        parser.error("opt-in required (--serve-local); no listener started")
    try:
        app = configured_app(os.environ)
    except StartupError as exc:
        print(f"qwen-reader: {exc}", file=sys.stderr)
        return 2
    with make_server("127.0.0.1", 0, app, handler_class=QuietHandler) as server:
        # Signal only that this listener is bound, not that a database/user/session was verified.
        print(json.dumps({"event": "qwen-reader-listening", "host": "127.0.0.1", "port": server.server_port}), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
