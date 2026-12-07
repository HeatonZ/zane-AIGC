"""Zane Workbench runner for the official qwen-tts package.

The workbench sends one JSON object on stdin and expects one JSON object on
stdout. Diagnostics belong on stderr so the runner can be used by stdio
clients without corrupting the protocol.
"""

import json
import os
import sys
from pathlib import Path


_MODEL_CACHE = {}
# `qwen_tts` prints its flash-attn warning to stdout at import time, which would
# corrupt the single-JSON stdout protocol. Keep the real stdout for our receipt
# and route every library print to stderr instead.
_STDOUT = sys.stdout.buffer
sys.stdout = sys.stderr


def _write_error(message: str) -> None:
    # A spawned child may inherit a legacy console code page. Write UTF-8 bytes
    # directly so Chinese diagnostics never raise UnicodeEncodeError.
    sys.stderr.buffer.write((message + "\n").encode("utf-8", "replace"))
    sys.stderr.buffer.flush()


def _to_numpy(value):
    if hasattr(value, "detach"):
        value = value.detach().cpu().numpy()
    return value


def _load_model(path, device, torch):
    key = (path, device)
    if key not in _MODEL_CACHE:
        from qwen_tts import Qwen3TTSModel

        _MODEL_CACHE[key] = Qwen3TTSModel.from_pretrained(
            path,
            device_map=device,
            dtype=torch.bfloat16,
        )
    return _MODEL_CACHE[key]


def _normalize_language(value):
    language = str(value or "Auto").strip()
    aliases = {
        "auto": "Auto", "chinese": "Chinese", "english": "English",
        "french": "French", "german": "German", "italian": "Italian",
        "japanese": "Japanese", "korean": "Korean", "portuguese": "Portuguese",
        "russian": "Russian", "spanish": "Spanish",
        "中文": "Chinese", "英语": "English",
    }
    return aliases.get(language.lower(), language)


def main() -> int:
    try:
        # Node always writes UTF-8. `sys.stdin` follows the locale code page when
        # spawned without a console, which mangles Chinese into surrogates.
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        import numpy as np
        import soundfile as sf
        import torch

        output_path = Path(request["outputPath"]).resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        text = request["text"]
        mode = request["mode"]
        configured_model = request["modelPath"]
        requested_model = request.get("model") or ""
        if requested_model and requested_model != configured_model:
            default_root = Path(configured_model).parent
            suffix = {"custom_voice": "CustomVoice", "voice_design": "VoiceDesign", "voice_clone": "Base"}[mode]
            candidate = default_root / f"Qwen3-TTS-12Hz-1.7B-{suffix}"
            if candidate.is_dir() and candidate.name not in configured_model:
                model_path = str(candidate)
            else:
                model_path = configured_model
        else:
            model_path = configured_model
        model = _load_model(model_path, request.get("device", "cuda:0"), torch)
        language = _normalize_language(request.get("language"))
        generate_kwargs = {}
        for source, target in [("seed", "seed"), ("topK", "top_k"), ("topP", "top_p"), ("temperature", "temperature"), ("repetitionPenalty", "repetition_penalty"), ("maxNewTokens", "max_new_tokens")]:
            if request.get(source) is not None:
                generate_kwargs[target] = request[source]
        if mode == "custom_voice":
            wavs, sample_rate = model.generate_custom_voice(
                text=text,
                language=language,
                speaker=request.get("voice") or "vivian",
                instruct=request.get("instruct") or None,
                **generate_kwargs,
            )
        elif mode == "voice_design":
            wavs, sample_rate = model.generate_voice_design(
                text=text,
                language=language,
                instruct=request.get("instruct") or "自然、清晰、稳定的语音",
                **generate_kwargs,
            )
        elif mode == "voice_clone":
            reference_audio = request.get("referenceAudioPath")
            if not reference_audio:
                raise ValueError("voice_clone 缺少 referenceAudioPath")
            reference_text = request.get("referenceText") or None
            wavs, sample_rate = model.generate_voice_clone(
                text=text,
                language=language,
                ref_audio=reference_audio,
                ref_text=reference_text,
                x_vector_only_mode=reference_text is None,
                **generate_kwargs,
            )
        else:
            raise ValueError(f"不支持的 Qwen3-TTS 模式: {mode}")

        if not wavs:
            raise RuntimeError("Qwen3-TTS 没有返回音频")
        audio = np.asarray(_to_numpy(wavs[0]))
        sf.write(output_path, audio, sample_rate, format="WAV")
        _STDOUT.write((json.dumps({"audioPath": str(output_path)}, ensure_ascii=False) + "\n").encode("utf-8"))
        _STDOUT.flush()
        return 0
    except Exception as error:
        _write_error(f"Qwen3-TTS runner failed: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
