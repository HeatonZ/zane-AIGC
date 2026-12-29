"""Strict offline Concat 0.2.14 stdio peer for host export tests."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trace", required=True)
    parser.add_argument("--mode", default="done")
    parser.add_argument("--delay", type=float, default=0)
    parser.add_argument("--media-duration", type=float, default=4)
    parser.add_argument("--spawn-child", action="store_true")
    parser.add_argument("--output-template", default="")
    parser.add_argument("--mcp", choices=["headless"], required=True)
    args = parser.parse_args()
    root = Path(os.environ["CONCAT_MCP_ROOTS"]).resolve()
    project = root / "concat"
    trace = Path(args.trace)
    media: dict[str, Path] = {}
    timeline: dict = {"clips": [], "tracks": [], "media": []}
    output: Path | None = None
    initialized = False
    opened = False
    saved = False
    needs_reopen = False
    waits = 0
    document_path = project / "document.json"

    def persist() -> None:
        document_path.write_text(json.dumps(timeline, ensure_ascii=False, allow_nan=False), encoding="utf-8")

    def corrupt(snapshot: dict) -> dict:
        if args.mode == "missing-clip-id":
            snapshot["clips"][0].pop("id")
        elif args.mode == "duplicate-clip-id":
            snapshot["clips"][-1]["id"] = snapshot["clips"][0]["id"]
        elif args.mode == "wrong-media-order":
            snapshot["clips"][0]["media"] = snapshot["clips"][-1]["media"]
        elif args.mode == "timeline-mismatch":
            snapshot["clips"][-1]["start"] += 0.2
        elif args.mode == "shuffled-timeline":
            snapshot["clips"].reverse()
        elif args.mode == "wrong-clip-count":
            snapshot["clips"].pop()
        elif args.mode == "non-finite-start":
            snapshot["clips"][0]["start"] = float("nan")
        elif args.mode == "huge-start":
            snapshot["clips"][0]["start"] = 10 ** 400
        elif saved and args.mode == "final-swapped-ids":
            first, last = snapshot["clips"][0], snapshot["clips"][-1]
            first["id"], last["id"] = last["id"], first["id"]
        elif saved and args.mode == "final-timeline-mismatch":
            snapshot["clips"][-1]["start"] += 0.2
        elif saved and args.mode == "final-source-mismatch":
            snapshot["clips"][0]["sourceStart"] += 0.2
        elif saved and args.mode == "final-media-mismatch":
            snapshot["clips"][0]["media"] = snapshot["clips"][-1]["media"]
        elif args.mode == "extra-invalid-clip":
            snapshot["clips"].append(None)
        elif args.mode == "extra-unknown-clip":
            snapshot["clips"].append({"id": "extra", "kind": "image", "start": 0, "duration": 1})
        elif args.mode == "unexpected-text-clip":
            snapshot["clips"].append({"id": "extra", "kind": "text", "start": 0, "duration": 1, "text": "unexpected"})
        elif saved and args.mode == "caption-missing":
            snapshot["clips"] = [clip for clip in snapshot["clips"] if clip["kind"] == "video"]
        elif saved and args.mode == "caption-mismatch":
            next(clip for clip in snapshot["clips"] if clip["kind"] == "text")["text"] = "wrong text"
        elif not saved and args.mode == "initial-wrong-media":
            snapshot["clips"][0]["media"] = snapshot["clips"][-1]["media"]
        elif not saved and args.mode == "initial-timeline-mismatch":
            snapshot["clips"][-1]["start"] += 0.2
        return snapshot

    def record(event: str, **fields) -> None:
        with trace.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"event": event, "pid": os.getpid(), "root": str(root), **fields}) + "\n")

    def reply(request: dict, payload: dict, *, tool: bool = False, error: bool = False) -> None:
        if tool:
            result = {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": error}
            if args.mode != "text-only":
                result["structuredContent"] = payload
        else:
            result = payload
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)

    def check_keys(arguments: dict, required: set[str], optional: set[str] | None = None) -> None:
        assert required <= set(arguments), (required, arguments)
        assert set(arguments) <= required | (optional or set()), arguments

    def inside(value: str) -> Path:
        path = Path(value).resolve()
        assert path.is_relative_to(root), (path, root)
        return path

    def spawn_child() -> None:
        child = subprocess.Popen([sys.executable, "-c",
                                  "import time; from pathlib import Path; "
                                  "handle=Path('child.lock').open('wb'); time.sleep(3600)"],
                                 cwd=project, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        record("child", childPid=child.pid)

    record("started")
    for raw in sys.stdin:
        request = json.loads(raw)
        assert request["jsonrpc"] == "2.0"
        if request.get("method") == "notifications/initialized":
            initialized = True
            record("initialized")
            continue
        if request["method"] == "initialize":
            params = request["params"]
            assert params["protocolVersion"] == "2025-06-18"
            if args.mode == "init-timeout":
                time.sleep(3600)
            server_info: object = {"name": "concat", "version": "0.2.14"}
            invalid_server_info = {
                "bad-server-info": ["not-an-object"], "bad-server-info-string": "not-an-object",
                "bad-server-info-number": 1, "bad-server-info-null": None,
            }
            if args.mode in invalid_server_info:
                server_info = invalid_server_info[args.mode]
            reply(request, {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                            "serverInfo": server_info})
            continue
        assert initialized
        assert request["method"] == "tools/call"
        name = request["params"]["name"]
        arguments = request["params"]["arguments"]
        record(name, arguments=arguments)
        if args.mode == "content-null":
            print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"content": None, "isError": False}}), flush=True)
            continue
        if args.mode == "invalid-json":
            print("not-json", flush=True)
            continue
        if args.mode == "oversized":
            print("x" * (8 * 1024 * 1024 + 1), flush=True)
            continue
        if args.mode == "rpc-error":
            print(json.dumps({"jsonrpc": "2.0", "id": request["id"],
                              "error": {"code": -32602, "message": "Invalid params"}}), flush=True)
            continue
        if name == "project_create":
            check_keys(arguments, {"location", "name", "video"})
            assert inside(arguments["location"]) == root
            assert arguments["name"] == "concat"
            if args.mode == "stderr-flood":
                sys.stderr.write("diagnostic " * (1024 * 1024 // 10))
                sys.stderr.flush()
            if args.mode == "locked":
                reply(request, {"error": {"code": "refused", "message": "project folder is locked"}}, tool=True, error=True)
                continue
            project.mkdir(exist_ok=True)
            (project / "concat.lock").write_text("locked", encoding="utf-8")
            opened = True
            needs_reopen = False
            reply(request, {"project": {"name": "concat"}, "timeline": timeline}, tool=True)
        elif name == "media_probe":
            check_keys(arguments, {"path"})
            path = inside(arguments["path"])
            assert path.is_file() and path.parent == project / "editing_media"
            reply(request, {"duration": args.media_duration, "streams": [{"kind": "video"}, {"kind": "audio"}]}, tool=True)
        elif name == "media_import":
            check_keys(arguments, {"path", "file"})
            assert inside(arguments["path"]) == project
            assert opened and not needs_reopen
            path = inside(arguments["file"])
            assert path.is_file()
            created = f"m{len(media) + 1}"
            media[created] = path
            timeline["media"].append({"id": created, "path": str(path)})
            reply(request, {"createdId": created, "timeline": timeline}, tool=True)
        elif name == "clips_add_sequence":
            check_keys(arguments, {"path", "mediaIds", "start"}, {"ripple", "trackId"})
            assert inside(arguments["path"]) == project
            assert opened and not needs_reopen
            assert arguments["start"] == 0
            assert arguments["mediaIds"] and all(value in media for value in arguments["mediaIds"])
            for index, media_id in enumerate(arguments["mediaIds"]):
                timeline["clips"].append({"id": f"c{index + 1}", "kind": "video", "media": media_id,
                                           "start": index * args.media_duration, "duration": args.media_duration, "sourceStart": 0.0})
            reply(request, {"createdId": timeline["clips"][-1]["id"], "timeline": timeline}, tool=True)
        elif name == "clip_trim":
            check_keys(arguments, {"path", "clipId", "edge", "delta", "ripple"})
            assert inside(arguments["path"]) == project
            assert opened and not needs_reopen
            assert arguments["ripple"] is True
            assert arguments["edge"] in {"end", "start"}
            clip = next(clip for clip in timeline["clips"] if clip["id"] == arguments["clipId"])
            if args.mode in {"trim-failed", "trim-locked", "trim-timeout"}:
                if args.spawn_child:
                    spawn_child()
                if args.mode == "trim-timeout":
                    time.sleep(3600)
                message = "project folder is locked" if args.mode == "trim-locked" else "trim refused"
                reply(request, {"error": {"code": "refused", "message": message}}, tool=True, error=True)
                continue
            delta = arguments["delta"]
            if arguments["edge"] == "end":
                assert delta < 0
                shift = delta
            else:
                assert delta > 0
                clip["sourceStart"] += delta
                shift = -delta
            clip["duration"] += shift
            assert clip["duration"] > 0
            index = timeline["clips"].index(clip)
            for following in timeline["clips"][index + 1:]:
                following["start"] += shift
            reply(request, {"timeline": timeline}, tool=True)
        elif name == "captions_add":
            check_keys(arguments, {"path", "captions", "style", "offsetY"})
            assert inside(arguments["path"]) == project
            assert opened and not needs_reopen
            assert arguments["captions"]
            assert "fontPath" not in arguments["style"] and "offsetY" not in arguments["style"]
            assert set(arguments["style"]) <= {"fontFamily", "fontSize", "maxWidth", "color", "background"}
            timeline["captions"] = arguments["captions"]
            for index, cue in enumerate(arguments["captions"]):
                timeline["clips"].append({"id": f"caption-{index}", "kind": "text", "text": cue["text"],
                                          "start": cue["start"], "duration": cue["end"] - cue["start"], "end": cue["end"]})
            reply(request, {"createdId": "caption-lane", "timeline": timeline}, tool=True)
        elif name == "project_save":
            check_keys(arguments, {"path"})
            assert inside(arguments["path"]) == project
            assert opened
            persist()
            saved = True
            needs_reopen = True
            reply(request, {}, tool=True)
        elif name == "project_close":
            check_keys(arguments, {"path"}, {"save"})
            assert inside(arguments["path"]) == project
            assert opened
            if arguments.get("save") is True:
                persist()
                saved = True
            opened = False
            needs_reopen = False
            timeline = {"clips": [], "tracks": [], "media": []}
            media.clear()
            reply(request, {}, tool=True)
        elif name == "project_open":
            check_keys(arguments, {"path"})
            assert inside(arguments["path"]) == project
            assert not opened
            assert document_path.is_file()
            timeline = json.loads(document_path.read_text(encoding="utf-8"))
            media.clear()
            media.update({item["id"]: Path(item["path"]) for item in timeline["media"]})
            opened = True
            needs_reopen = False
            reply(request, {"project": {"name": "concat"}, "timeline": timeline}, tool=True)
        elif name == "timeline_read":
            check_keys(arguments, {"path"})
            assert inside(arguments["path"]) == project
            assert opened
            if needs_reopen:
                reply(request, {"error": {"code": "not_reopened",
                                          "message": "the saved document must be reopened before it can be verified"}},
                      tool=True, error=True)
                continue
            snapshot = corrupt(json.loads(json.dumps(timeline)))
            reply(request, {"timeline": snapshot}, tool=True)
        elif name == "export_start":
            check_keys(arguments, {"path", "output"}, {"codec", "crf", "preset"})
            assert inside(arguments["path"]) == project
            assert opened and not needs_reopen
            output = inside(arguments["output"])
            assert output == project / "episode.mp4"
            if args.mode == "busy":
                reply(request, {"error": {"code": "busy", "message": "one export is already running"}}, tool=True, error=True)
                continue
            if args.spawn_child:
                spawn_child()
            if args.mode == "eof":
                os._exit(17)
            reply(request, {"job": "j1"}, tool=True)
        elif name == "export_wait":
            check_keys(arguments, {"job", "timeoutSeconds"})
            assert arguments["job"] == "j1"
            assert 0 < arguments["timeoutSeconds"] <= 600
            waits += 1
            print(json.dumps({"jsonrpc": "2.0", "method": "notifications/progress",
                              "params": {"progressToken": "j1", "progress": waits}}), flush=True)
            if args.mode == "timeout":
                time.sleep(3600)
            time.sleep(args.delay)
            if args.mode == "failed":
                reply(request, {"state": "failed", "error": {"code": "failed", "message": "encoder failed"}}, tool=True)
            elif waits == 1:
                reply(request, {"state": "running", "stage": "rendering", "fraction": 0.5}, tool=True)
            else:
                assert output is not None
                if args.output_template:
                    shutil.copyfile(Path(args.output_template), output)
                else:
                    payload = b"\x00\x00\x00\x18ftypmp42FAKE:" + b"|".join(
                        media[clip["media"]].read_bytes() for clip in timeline["clips"] if clip["kind"] == "video"
                    )
                    output.write_bytes(b"" if args.mode == "empty-output" else payload)
                reply(request, {"state": "done", "output": str(output), "width": 720, "height": 1280}, tool=True)
        else:
            raise AssertionError(f"unexpected tool: {name}")


if __name__ == "__main__":
    main()
