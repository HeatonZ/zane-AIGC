import json,subprocess,sys
from pathlib import Path
base=Path(r"F:\project\zane\scene-packages\story_video")
script=base/"scripts"/"speech_pipeline_v2.py"
py=r"D:\project\index-tts\.venv\Scripts\python.exe"
trans=base/"sample_transcript.json"
subprocess.run([py,str(script),"transcribe","--audio",str(base/"sample_voiceover.wav"),"--output",str(trans),"--language","en","--whisper-model","base"],check=True)
d=json.loads(trans.read_text(encoding="utf-8"))
for s in d["segments"]:
    assert 0 <= s["start"] < s["end"]
mod=base/"index.mjs"
(base/"_verify.mjs").write_text('import {__test} from "./index.mjs"; import fs from "node:fs"; const t=JSON.parse(fs.readFileSync(process.argv[2],"utf8")); console.log(JSON.stringify({cues:__test.timing(t).length,srtTime:__test.time(t.segments.at(-1).end),xmlWellFormed:__test.xmlTimeline("test",[],"",__test.timing(t),t.segments.at(-1).end,25).endsWith("</fcpxml>")}));',encoding="utf-8")
subprocess.run(["node",str(base/"_verify.mjs"),str(trans)],check=True)
