"""Opt-in, private source composition. Python owns the REST interface; Bun serves frontend blobs only."""
import sys
sys.dont_write_bytecode = True

import argparse
import http.client
import json
import os
import queue
import re
import shutil
import signal
import socketserver
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

HERE = Path(__file__).resolve().parents[1]
LOOP = "127.0.0.1"
QWEN = "/api/v1/settings/qwen-tts"
PRIVATE_AUTH = frozenset(("/api/auth/status","/api/auth/login","/api/v1/self/account","/api/v1/self/logout"))
PRIVATE_API = PRIVATE_AUTH | {QWEN,QWEN+"/"}
STATIC = {"/frontend/ready", "/basic-image-layout.svg", "/commerce-pack.svg", "/long-text-video.svg"}
ASSET = re.compile(r"/assets/[A-Za-z0-9._-]+-[A-Za-z0-9_-]{8,}\.(?:js|css|svg|png|jpe?g|webp|woff2?)\Z")
STATIC_HEADERS = {"content-type","content-length","cache-control","etag","x-content-type-options","content-security-policy","x-dns-prefetch-control"}
class Unavailable(Exception):
    """Only fixed diagnostic categories leave this private bootstrap."""

class PrivateServer(WSGIServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
        self.setup_environ()
    def get_request(self):
        client, address = super().get_request()
        client.settimeout(6)
        return client, address

class QuietRequests(WSGIRequestHandler):
    def log_message(self, format, *args):  # Do not log paths, cookies or query strings.
        pass

def empty(start, status, headers=()):
    start(status,[("Content-Length","0"),("Cache-Control","no-store"),*headers])
    return []

def compose(api, frontend_port, public_port, *, private_admin=False):
    """Use only on this private loopback pilot. A public listener must not register the admin slice."""
    host=f"{LOOP}:{public_port}"
    shell=STATIC | ({"/admin"} if private_admin else {"/","/app"})
    def app(env, start):
        path=env.get("PATH_INFO","")
        # The private authorities check Host/Origin against the actual listener and preserve their auth/error order.
        # No other route reaches these handlers, and only the static path below may contact Bun.
        if private_admin and path in PRIVATE_API: return api(env,start)
        if env.get("HTTP_HOST") != host or env.get("HTTP_ORIGIN") not in (None, "http://"+host):
            return empty(start,"400 Bad Request")
        if not private_admin and path in (QWEN,QWEN+"/"):
            return api(env,start)  # Only the trusted Python authority sees user credentials / decides access.
        if path not in shell and not ASSET.fullmatch(path):
            return empty(start,"404 Not Found")
        method=env["REQUEST_METHOD"]
        if method not in ("GET","HEAD"):
            return empty(start,"405 Method Not Allowed",[("Allow","GET, HEAD")])
        # No input URL / credential / request header is passed across this boundary.
        upstream=http.client.HTTPConnection(LOOP,frontend_port,timeout=5)
        try:
            upstream.request(method,path)
            response=upstream.getresponse()
            if response.status not in (200,404): raise OSError("invalid static response")
            headers=[(k,v) for k,v in response.getheaders() if k.lower() in STATIC_HEADERS]
        except (OSError,http.client.HTTPException):
            upstream.close()
            return empty(start,"502 Bad Gateway")
        start(f"{response.status} {response.reason}",headers)
        if method=="HEAD":
            upstream.close()
            return []
        def stream():
            try:
                while block:=response.read(65536): yield block
            finally:
                upstream.close()
        return stream()
    return app

def configured_authority(root,environ):
    # The integrated source checkout, not an ambient module of the same name, must own the slice.
    if not (root/"qwen_reader"/"__main__.py").is_file(): raise Unavailable("backend source unavailable")
    sys.path.insert(0,str(root))
    try:
        from qwen_reader import __main__ as actual
        if Path(actual.__file__).resolve().parent != (root/"qwen_reader").resolve():
            raise Unavailable("backend source mismatch")
        return actual.configured_app(environ)  # No bind; factory enforces DSN + trusted authorization.
    except Exception:
        # Driver and auth factories may see secrets; never print their exceptions.
        raise Unavailable("backend unavailable or not configured") from None
    finally:
        sys.path.pop(0)

ADMIN_DB_KEYS=("ZANE_SOURCE_LOGIN_DSN","ZANE_SOURCE_QWEN_READ_DSN","ZANE_SOURCE_QWEN_WRITE_DSN")

def private_db_factories(environ,driver,parse):
    """Three independently provisioned roles of one explicit loopback DB. Never grant or discover credentials."""
    if any(v for k,v in environ.items() if k.upper().startswith("PG") or k.upper() in {"HTTP_PROXY","HTTPS_PROXY","ALL_PROXY"}):
        raise ValueError("ambient database or proxy configuration is not accepted")
    roles=[]
    for key in ADMIN_DB_KEYS:
        if not environ.get(key): raise ValueError("missing private role")
        info=parse(environ[key])
        if not info or set(info)-{"host","port","dbname","user","password","sslmode","require_auth"}: raise ValueError("unexpected connection option")
        if info.get("host") not in {"127.0.0.1","::1"} or not re.fullmatch(r"[1-9][0-9]{0,4}",info.get("port","")) or int(info["port"])>65535:
            raise ValueError("expected one numeric loopback address and port")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,62}",info.get(k,"")) for k in ("dbname","user")) or not info.get("password"):
            raise ValueError("dedicated database and explicit role credentials are required")
        if info["dbname"].lower() in {"postgres","template0","template1"} or info["user"].lower()=="postgres" or info["user"].lower().startswith("pg_"):
            raise ValueError("a dedicated non-default database and roles are required")
        if info.get("sslmode","disable") not in {"disable","require","verify-full"} or info.get("require_auth","scram-sha-256")!="scram-sha-256":
            raise ValueError("unsupported connection policy")
        # Server-side limits continue to run while the synchronous request waits for PostgreSQL.
        roles.append({**info,"hostaddr":info["host"],"sslmode":info.get("sslmode","disable"),"require_auth":"scram-sha-256",
                      "connect_timeout":5,"options":"-c lock_timeout=2s -c statement_timeout=5s -c transaction_timeout=10s"})
    if len({(r["host"],r["port"],r["dbname"]) for r in roles})!=1 or len({r["user"] for r in roles})!=3:
        raise ValueError("private roles must be distinct accounts on one database")
    return tuple((lambda r=r:driver.connect(**r)) for r in roles)

def configured_admin(root,environ):
    """Validate the real source adapters and role configuration before opening either socket."""
    auth_file=root/"python_auth"/"__init__.py"; settings_file=root/"qwen_reader"/"private_patch.py"
    if not (auth_file.is_file() and settings_file.is_file()): raise Unavailable("private auth and settings source adapters are required")
    sys.path.insert(0,str(root))
    try:
        import python_auth as authority
        from qwen_reader import private_patch as settings
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        if (Path(authority.__file__).resolve()!=auth_file.resolve() or Path(settings.__file__).resolve()!=settings_file.resolve()
                or not callable(settings.create_private_read) or not callable(settings.create_private_patch)
                or not callable(authority.create_private_auth_app) or psycopg.__version__!="3.3.10" or psycopg.pq.__impl__!="python"):
            raise ValueError("private adapter or driver mismatch")
        login,reader,writer=private_db_factories(environ,psycopg,conninfo_to_dict)
    except Exception:
        raise Unavailable("check private source modules, the pinned pure driver and three explicit loopback role configurations") from None
    finally: sys.path.pop(0)

    def bind(origin):
        try:
            auth=authority.create_private_auth_app(authority.PostgresAuthority(login),authority.IngressPolicy(origin))
            read=settings.create_private_read(reader,trusted_origin=origin)
            write=settings.create_private_patch(writer,trusted_origin=origin)
        except Exception: raise Unavailable("could not bind private source adapters to the actual listener") from None
        def dispatch(env,start):
            if env.get("PATH_INFO") in PRIVATE_AUTH: return auth(env,start)
            if env.get("PATH_INFO") not in (QWEN,QWEN+"/"): return empty(start,"404 Not Found")
            method=env.get("REQUEST_METHOD")
            if method in ("GET","HEAD"): return read(env,start)
            if method=="PATCH": return write(env,start)
            return empty(start,"405 Method Not Allowed",[("Allow","GET, HEAD, PATCH")])
        return dispatch
    return bind

def frontier_env(root,release,scratch,environ,*,private_admin=False):
    keep=("SYSTEMROOT","SystemRoot","WINDIR","SystemDrive","PATHEXT","COMSPEC","ComSpec","PROCESSOR_ARCHITECTURE","NUMBER_OF_PROCESSORS")
    system_dir=environ.get("SystemRoot") or environ.get("WINDIR")
    if os.name=="nt" and not system_dir: raise Unavailable("Windows runtime directory unavailable")
    return {**{k:environ[k] for k in keep if k in environ}, "PATH":str(Path(system_dir)/"System32") if os.name=="nt" else os.defpath, "TEMP":scratch,"TMP":scratch,"TMPDIR":scratch,
            "BUN_RUNTIME_TRANSPILER_CACHE_PATH":"0","NODE_ENV":"production","DO_NOT_TRACK":"1","NO_COLOR":"1",
            "ZANE_SOURCE_ROOT":str(root),"ZANE_RELEASE_ID":release,**({"ZANE_SOURCE_UI_PROFILE":"private-admin"} if private_admin else {})}

def wait_hello(child,release,*,private_admin=False):
    lines=queue.Queue(1)
    threading.Thread(target=lambda: lines.put(child.stdout.readline(2048)),daemon=True).start()
    try: line=lines.get(timeout=18)
    except queue.Empty: raise Unavailable("frontend readiness timed out") from None
    if not line: raise Unavailable("frontend exited before readiness")
    try:
        hello=json.loads(line)
        port=hello["port"]
        if not (hello["event"]=="ready" and hello["component"]=="frontend" and hello["release"]==release and
                hello.get("ui")==("private-admin" if private_admin else None) and type(port) is int and 0<port<65536):
            raise ValueError
        return port
    except (ValueError, KeyError, TypeError):
        raise Unavailable("invalid frontend readiness receipt") from None

@contextmanager
def owned_child(argv,cwd,env):
    """Stop on our own stdin pipe first; never terminate by process name."""
    child=subprocess.Popen(argv,cwd=cwd,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL,text=True,encoding="utf-8")
    try:
        yield child
    finally:
        try:
            if child.poll() is None:
                child.stdin.write("stop\n");child.stdin.flush()
        except (BrokenPipeError,OSError,ValueError):
            pass
        try: child.stdin.close()
        except OSError: pass
        try: child.wait(timeout=4)
        except subprocess.TimeoutExpired:
            child.terminate()
            try: child.wait(timeout=2)
            except subprocess.TimeoutExpired: child.kill();child.wait(timeout=2)
        child.stdout.close()

@contextmanager
def source_server(root,release,api,bun=None,*,private_admin=False):
    root=Path(root).resolve()
    entry="private-source-admin.tsx" if private_admin else "main.tsx"
    if not (root/"src"/entry).is_file() or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}",release or "") or not callable(api):
        raise Unavailable("source, release or trusted backend missing")
    exe=bun or shutil.which("bun")
    if not exe or not Path(exe).is_file(): raise Unavailable("set ZANE_SOURCE_BUN to the pinned Bun executable")
    if Path(tempfile.gettempdir()).resolve().is_relative_to(root): raise Unavailable("temporary files must be outside the source root")
    argv=[exe,"run","--no-env-file","--no-install",str(root/"frontend"/"source.mjs")]
    with tempfile.TemporaryDirectory(prefix="zane-source-") as temp, owned_child(argv,temp,frontier_env(root,release,temp,os.environ,private_admin=private_admin)) as child:
        private_port=wait_hello(child,release,private_admin=private_admin)
        with make_server(LOOP,0,None,server_class=PrivateServer,handler_class=QuietRequests) as server:
            server.timeout=.2
            bound=api(f"http://{LOOP}:{server.server_port}") if private_admin else api
            server.set_app(compose(bound,private_port,server.server_port,private_admin=private_admin))
            yield server,child,private_port

def main():
    cli=argparse.ArgumentParser(description=__doc__)
    mode=cli.add_mutually_exclusive_group()
    mode.add_argument("--private-source-pilot",action="store_true",help="start only the loopback read-only pilot")
    mode.add_argument("--private-source-admin",action="store_true",help="start the private Qwen admin profile with real PostgreSQL identity and settings")
    cli.add_argument("--control-stdin",action="store_true",help="also stop on controller EOF or a stop line")
    options=cli.parse_args()
    if not (options.private_source_pilot or options.private_source_admin): raise Unavailable("private source pilot not enabled")
    root=HERE  # Both runtimes start from this very checkout; no external source-tree binding.
    app=configured_admin(root,os.environ) if options.private_source_admin else configured_authority(root,os.environ)
    stop=threading.Event()
    if options.control_stdin:
        def read_control():
            for line in sys.stdin:
                if line.strip()=="stop": break
            stop.set()
        threading.Thread(target=read_control,daemon=True).start()
    for event in (signal.SIGINT,signal.SIGTERM):
        signal.signal(event,lambda *_: stop.set())
    release=os.environ.get("ZANE_RELEASE_ID","")
    with source_server(root,release,app,bun=os.environ.get("ZANE_SOURCE_BUN"),private_admin=options.private_source_admin) as (server,child,frontend_port):
        print(json.dumps({"event":"source-listening","host":LOOP,"port":server.server_port,"release":release,
              "scope":"private-qwen-admin" if options.private_source_admin else "private-qwen-read-slice",
              **({"entryPath":"/admin"} if options.private_source_admin else {}),"dbVerified":False,"internalFrontendPort":frontend_port,"frontendPid":child.pid},separators=(",",":")),flush=True)
        while not stop.is_set():
            if child.poll() is not None: raise Unavailable("frontend stopped")
            server.handle_request()
    return 0

if __name__=="__main__":
    try: sys.exit(main())
    except Unavailable as exc: print("SOURCE_UNAVAILABLE: "+str(exc),file=sys.stderr); sys.exit(2)
    except (OSError,KeyboardInterrupt): print("SOURCE_STOPPED",file=sys.stderr); sys.exit(2)
