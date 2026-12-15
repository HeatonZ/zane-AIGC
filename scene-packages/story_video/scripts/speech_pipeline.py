import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(r"D:\project\index-tts")
COMFY = Path(r"D:\project\comfyui\new\ComfyUI")
SUITE = COMFY / "custom_nodes" / "tts_audio_suite"
MODEL_DIR = ROOT / "checkpoints"


def setup_imports():
    os.environ.setdefault("HF_HUB_CACHE", str(MODEL_DIR / "hf_cache"))
    for p in (SUITE, SUITE / "engines" / "index_tts", COMFY):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    os.chdir(COMFY)


def synthesize(args):
    setup_imports()
    from indextts.infer_v2_5 import IndexTTS2
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    tts = IndexTTS2(cfg_path=str(MODEL_DIR / "config.yaml"), model_dir=str(MODEL_DIR),
                    use_bf16=True, device="cuda:0", use_deepspeed=False,
                    use_cuda_kernel=False, use_qwen_emo=False)
    tts.infer(spk_audio_prompt=str(Path(args.reference).resolve()), text=args.text,
              output_path=str(output), lang=args.language)
    if not output.is_file() or output.stat().st_size < 8000:
        raise RuntimeError("IndexTTS produced no usable audio file")
    print(json.dumps({"ok": True, "output": str(output), "size": output.stat().st_size}, ensure_ascii=False))


def transcribe(args):
    setup_imports()
    import whisper
    audio = Path(args.audio).resolve()
    model = whisper.load_model(args.whisper_model, device="cuda")
    result = model.transcribe(str(audio), language=args.language, word_timestamps=False,
                              fp16=True, verbose=False)
    segments = [{"start": float(s["start"]), "end": float(s["end"]),
                 "text": str(s["text"]).strip()} for s in result.get("segments", [])
                if str(s.get("text", "")).strip()]
    if not segments:
        raise RuntimeError("ASR returned no timestamped segments")
    target = Path(args.output).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"language": result.get("language", args.language),
                                  "audio": str(audio), "segments": segments},
                                 ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "output": str(target), "segment_count": len(segments),
                      "duration": segments[-1]["end"]}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("synthesize")
    p.add_argument("--text", required=True)
    p.add_argument("--reference", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--language", default="ZH")
    p.set_defaults(func=synthesize)
    p = sub.add_parser("transcribe")
    p.add_argument("--audio", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--language", default="zh")
    p.add_argument("--whisper-model", default="base")
    p.set_defaults(func=transcribe)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
