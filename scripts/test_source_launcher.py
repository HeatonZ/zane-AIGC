"""Private source composition boundary tests; no driver, database, Bun or production service."""
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

path=Path(__file__).with_name("start-source.py")
spec=importlib.util.spec_from_file_location("source_launcher",path)
launcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(launcher)

class SourceLauncherTests(unittest.TestCase):
    def test_default_stays_closed_and_frontend_env_contains_no_backend_state(self):
        env={**os.environ,"PGPASSWORD":"test-db-secret","ZANE_QWEN_PILOT_DSN":"test-db-secret",
             "ZANE_QWEN_PILOT_AUTHORIZER":"secret:gate","HTTP_PROXY":"test-proxy","ZANE_ADMIN_TOKEN":"test-admin-secret"}
        with tempfile.TemporaryDirectory() as tmp:
            child=launcher.frontier_env(Path(tmp),"test",tmp,env)
            self.assertFalse(any(k in child for k in ("PGPASSWORD","ZANE_QWEN_PILOT_DSN","ZANE_QWEN_PILOT_AUTHORIZER","HTTP_PROXY","ZANE_ADMIN_TOKEN","PYTHONPATH")))
            self.assertEqual((child["NODE_ENV"],child["BUN_RUNTIME_TRANSPILER_CACHE_PATH"]),("production","0"))
            module_path=Path(tmp)/"qwen_reader"/"__main__.py";module_path.parent.mkdir();module_path.touch()
            package=ModuleType("qwen_reader")
            package.__main__=SimpleNamespace(__file__=str(module_path),configured_app=lambda settings:(settings["ZANE_QWEN_PILOT_DSN"],settings["ZANE_QWEN_PILOT_AUTHORIZER"]))
            with patch.dict(sys.modules,{"qwen_reader":package}):
                self.assertEqual(launcher.configured_authority(Path(tmp),env),("test-db-secret","secret:gate"))
            p=subprocess.run([sys.executable,"-B",str(path)],cwd=tmp,env=child,capture_output=True,timeout=5)
            self.assertEqual((p.returncode,p.stdout),(2,b""))
            self.assertIn(b"not enabled",p.stderr)

    def test_owned_child_announces_and_quits_on_control_pipe(self):
        program=("import json,socket,sys; s=socket.socket();s.bind(('127.0.0.1',0));s.listen();"
                 "print(json.dumps(dict(event='ready',component='frontend',release='test',port=s.getsockname()[1])),flush=True);"
                 "assert sys.stdin.readline()=='stop\\n';s.close()")
        with tempfile.TemporaryDirectory() as tmp:
            with launcher.owned_child([sys.executable,"-B","-u","-c",program],tmp,dict(os.environ)) as p:
                port=launcher.wait_hello(p,"test")
                with socket.create_connection(("127.0.0.1",port),timeout=2): pass
            self.assertEqual(p.returncode,0)
            with socket.socket() as s:
                s.settimeout(1);self.assertNotEqual(s.connect_ex(("127.0.0.1",port)),0)
            bad=("import pathlib,socket,sys; s=socket.socket();s.bind(('127.0.0.1',0));s.listen();"
                 "pathlib.Path('own-port').write_text(str(s.getsockname()[1]));print('invalid',flush=True);"
                 "assert sys.stdin.readline()=='stop\\n';s.close()")
            with self.assertRaisesRegex(launcher.Unavailable,"invalid"):
                with launcher.owned_child([sys.executable,"-B","-u","-c",bad],tmp,dict(os.environ)) as rejected:
                    launcher.wait_hello(rejected,"test")
            self.assertEqual(rejected.returncode,0);self.assertTrue(rejected.stdin.closed and rejected.stdout.closed)
            with socket.socket() as s:
                s.settimeout(1);self.assertNotEqual(s.connect_ex(("127.0.0.1",int((Path(tmp)/"own-port").read_text()))),0)
        for text,error in (("","exited"),(json.dumps({"event":"other"}),"invalid")):
            with self.assertRaisesRegex(launcher.Unavailable,error):
                launcher.wait_hello(SimpleNamespace(stdout=io.StringIO(text)),"test")

    def test_private_api_and_static_get_do_not_share_credentials(self):
        seen=[]
        class Static(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path,self.headers.get("Cookie"),self.headers.get("Authorization")))
                self.send_response(200);self.send_header("Set-Cookie","from-static=discard");self.end_headers();self.wfile.write(b"blob")
            def log_message(self,*args):pass
        incoming={"REQUEST_METHOD":"GET","HTTP_HOST":"127.0.0.1:32100","HTTP_COOKIE":"fixture Only",
                  "HTTP_AUTHORIZATION":"fixture Only","PATH_INFO":"/app"}
        headers=[]
        def start(status,fields):headers.append((status,dict(fields)))
        def api(env,begin):
            self.assertEqual(env["HTTP_AUTHORIZATION"],"fixture Only");begin("401 Unauthorized",[]);return [b"authority"]
        with HTTPServer(("127.0.0.1",0),Static) as http:
            http.timeout=2;worker=threading.Thread(target=http.handle_request,daemon=True);worker.start()
            app=launcher.compose(api,http.server_port,32100)
            self.assertEqual(b"".join(app(incoming,start)),b"blob");worker.join(3);self.assertFalse(worker.is_alive())
            self.assertEqual(seen,[("/app",None,None)]);self.assertNotIn("Set-Cookie",headers[-1][1])
            self.assertEqual(b"".join(app({**incoming,"PATH_INFO":launcher.QWEN},start)),b"authority")
            self.assertEqual(headers[-1][0],"401 Unauthorized")
            self.assertEqual(b"".join(app({**incoming,"PATH_INFO":"/api/unmigrated"},start)),b"")
            self.assertEqual(headers[-1][0],"404 Not Found")
