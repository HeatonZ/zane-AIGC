"""Opt-in one-read check. The caller owns a disposable PG, its seeded non-default row and cleanup."""
import sys
sys.dont_write_bytecode=True
import argparse
import base64
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import socket
import subprocess
import tempfile
import threading

ROOT=Path(__file__).resolve().parents[1]
entry=ROOT/"scripts/start-source.py"
spec=importlib.util.spec_from_file_location("source_launcher",entry)
launcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(launcher)
OS=("SystemRoot","SYSTEMROOT","WINDIR","SystemDrive","PATH","Path","PATHEXT","ComSpec","USERPROFILE","HOME",
    "HOMEDRIVE","HOMEPATH","LOCALAPPDATA","APPDATA","ProgramFiles","ProgramFiles(x86)","PROCESSOR_ARCHITECTURE","TEMP","TMP","TMPDIR")

def check(value,msg):
    if not value:raise RuntimeError(msg)

def get(port,path,headers=None):
    c=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
    try:
        c.request("GET",path,headers=headers or {});r=c.getresponse()
        return r.status,r.read(65536),r.headers
    finally:c.close()

def from_browser(origin,edge,base):
    node=shutil.which("node")
    check(node and edge.is_file(),"provide an installed browser and Node test driver")
    with tempfile.TemporaryDirectory(prefix="zane-source-browser-") as temp:
        profile=Path(temp)/"profile";profile.mkdir()
        args=[node,str(ROOT/"scripts/fixtures/source-browser.mjs"),origin,str(profile),str(edge.resolve())]
        p=subprocess.Popen(args,env={**base,"TEMP":temp,"TMP":temp,"TMPDIR":temp},cwd=temp,
                           stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding="utf-8",start_new_session=os.name!="nt")
        try: out=p.communicate(timeout=42)[0]
        except subprocess.TimeoutExpired:
            if os.name=="nt":
                subprocess.run(["taskkill","/T","/F","/PID",str(p.pid)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5)
            else:os.killpg(p.pid,signal.SIGKILL)
            p.wait(timeout=5);raise RuntimeError("browser fixture timed out") from None
        check(p.returncode==0,"browser fixture did not complete")
        receipt=json.loads(out)
        check(receipt["successfulQwenGets"]==1 and receipt["unmigratedAuth"]==404,"unexpected browser result")
        return receipt["api"]

def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--disposable-pg",action="store_true")
    cli.add_argument("--edge",type=Path,help="optional isolated real Chromium; no test hook enters application code")
    opt=cli.parse_args()
    check(opt.disposable_pg and os.environ.get("ZANE_SOURCE_SMOKE_DISPOSABLE")=="1","both disposable-test gates are required")
    from psycopg.conninfo import conninfo_to_dict
    dsn=os.environ.get("ZANE_SOURCE_SMOKE_DSN","")
    try:info=conninfo_to_dict(dsn)
    except Exception:raise RuntimeError("invalid test database configuration") from None
    check(info.get("host")=="127.0.0.1" and info.get("hostaddr","127.0.0.1")=="127.0.0.1" and "service" not in info
          and info.get("dbname","").startswith("zane_source_smoke_") and info.get("user") and info.get("port"),"dedicated loopback database required")
    outputs=("dist","dist-server","build",".vite","src/.vite","qwen_reader/__pycache__","scripts/__pycache__")
    check(not any((ROOT/name).exists() for name in outputs),"use a clean checkout without deployment outputs")
    # Expected business values never enter the application's environment, command line, responses or browser driver.
    expected=json.load(sys.stdin)
    check(type(expected.get("revision")) is int and expected["revision"]>0 and isinstance(expected.get("device"),str) and expected["device"],"non-default independent expected row is required on stdin")
    base={k:os.environ[k] for k in OS if k in os.environ}
    runtime={**base,**{k:os.environ[k] for k in ("PYTHONPATH","LD_LIBRARY_PATH","ZANE_SOURCE_BUN") if k in os.environ},
        "PSYCOPG_IMPL":"python","PYTHONDONTWRITEBYTECODE":"1","ZANE_QWEN_PILOT_DSN":dsn,
        "ZANE_QWEN_PILOT_AUTHORIZER":"scripts.test_qwen_settings_read:fixture_gate","ZANE_RELEASE_ID":"disposable-source-check"}
    with launcher.owned_child([sys.executable,"-B",str(entry),"--private-source-pilot","--control-stdin"],ROOT,runtime) as p:
        hello=queue.Queue(1);threading.Thread(target=lambda:hello.put(p.stdout.readline(2048)),daemon=True).start()
        try: announced=json.loads(hello.get(timeout=24))
        except (queue.Empty,ValueError):raise RuntimeError("source entry did not announce private listening") from None
        check(announced["event"]=="source-listening" and announced["host"]=="127.0.0.1" and not announced["dbVerified"],"bad source receipt")
        port=announced["port"];origin=f"http://127.0.0.1:{port}"
        if opt.edge:
            api=from_browser(origin,opt.edge,base);status=api["status"];raw=api["body"].encode();etag=api["etag"];cache=api["cacheControl"]
        else:
            status,shell,_=get(port,"/app");check(status==200 and b"/assets/" in shell and b"/src/main.tsx" not in shell,"source shell unavailable")
            status,raw,h=get(port,launcher.QWEN,{"Authorization":"Bearer fixture-admin"});etag=h.get("ETag");cache=h.get("Cache-Control")
        check(status==200 and cache=="no-store","authorized synthetic read failed")
        data=json.loads(raw); digest=base64.b64encode(hashlib.sha1(raw,usedforsecurity=False).digest()).decode()[:27]
        check(data.get("format")=="zane-studio.qwen-tts/v1" and all(data.get(k)==expected[k] for k in ("revision","device"))
              and etag==f'W/"{len(raw):x}-{digest}"',"independent row or ETag mismatch")
    for port in (port,announced["internalFrontendPort"]):
        with socket.socket() as owned:
            owned.settimeout(.3);check(owned.connect_ex(("127.0.0.1",port))!=0,"listener still active")
    check(p.returncode==0 and not any((ROOT/name).exists() for name in outputs),"source cleanup failed")
    print("PASS: one authorized synthetic read, unchanged output paths, both source listeners closed")

if __name__=="__main__":
    try:main()
    except (RuntimeError,OSError,ValueError,KeyError) as e:
        # No DSN, provider response, browser profile or request credential belongs in logs.
        print("SOURCE_SMOKE_FAILED"+(": "+str(e) if type(e) is RuntimeError else ""),file=sys.stderr);sys.exit(2)
