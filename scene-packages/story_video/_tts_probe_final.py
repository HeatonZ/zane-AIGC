import os, sys
os.environ["HF_HUB_CACHE"] = "D:/project/index-tts/checkpoints/hf_cache"
sys.path.insert(0, "D:/project/comfyui/new/ComfyUI/custom_nodes/tts_audio_suite")
sys.path.insert(0, "D:/project/comfyui/new/ComfyUI/custom_nodes/tts_audio_suite/engines/index_tts")
sys.path.insert(0, "D:/project/comfyui/new/ComfyUI")
os.chdir("D:/project/comfyui/new/ComfyUI")
from indextts.infer_v2_5 import IndexTTS2
model_dir = "D:/project/index-tts/checkpoints"
reference = "D:/project/comfyui/input/fiverr_sam_voice_ref.wav"
output = "F:/project/zane/scene-packages/story_video/sample_voiceover.wav"
text = "This is a short local speech synthesis test. The sample checks that the existing IndexTTS installation can create a clear voiceover file. It does not define the story video pipeline or select a final voice. This is only a technical test."
tts = IndexTTS2(cfg_path=model_dir+"/config.yaml", model_dir=model_dir, use_bf16=True, device="cuda:0", use_deepspeed=False, use_cuda_kernel=False, use_qwen_emo=False)
print("IndexTTS2 loaded", flush=True)
tts.infer(spk_audio_prompt=reference, text=text, output_path=output, lang="EN")
print("DONE", output, os.path.getsize(output), flush=True)
