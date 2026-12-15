import json,subprocess
from pathlib import Path
base=Path(r"F:\project\zane\scene-packages\story_video")
py=r"D:\project\index-tts\.venv\Scripts\python.exe"
script=base/"scripts"/"speech_pipeline_v2.py"
trans=base/"sample_transcript.json"
subprocess.run([py,str(script),"transcribe","--audio",str(base/"sample_voiceover.wav"),"--output",str(trans),"--language","en","--whisper-model","base"],check=True)
d=json.loads(trans.read_text(encoding="utf-8"))
for s in d["segments"]: assert 0 <= s["start"] < s["end"]
(base/"_verify_e2e.mjs").write_text('import fs from "node:fs/promises"; import create,{__test} from "./index.mjs"; const st=JSON.parse(await fs.readFile(process.argv[2],"utf8")); const cues=__test.timing(st); let value={projects:{story:{project:"story",episodes:{e01:{episode:"e01",timing:cues,segments:{}}}}}}; const fw={store:{get:async()=>({value,revision:0}),set:async(_k,v)=>{value=v}},env:{projectDirectory:process.argv[3]},log:()=>{}}; const r=await create(fw).run({inputs:{action:"export_edit_package",project:"story",episode:"e01",images_json:JSON.stringify([{name:"still",path:process.argv[4],duration:16.68}]),audio_path:process.argv[5],duration:16.68,fps:25}}); console.log(JSON.stringify(r.outputs));',encoding="utf-8")
subprocess.run(["node",str(base/"_verify_e2e.mjs"),str(trans),str(base),str(base/"sample_still.png"),str(base/"sample_voiceover.wav")],check=True)
