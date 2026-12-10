import { runPythonJsonProcess } from "./pythonJsonProcess.js";

export interface QwenTtsRunnerInput {
  text: string; mode: string; model: string; modelPath: string; device: string; outputPath: string;
  language?: string; voice?: string; instruct?: string; referenceAudioPath?: string; referenceText?: string;
  seed?: number; topK?: number; topP?: number; temperature?: number; repetitionPenalty?: number; maxNewTokens?: number;
}
export interface QwenTtsCommandOptions { signal?: AbortSignal; timeoutMs: number }
export type QwenTtsCommand = (pythonPath: string, runnerPath: string, input: QwenTtsRunnerInput, options: QwenTtsCommandOptions) => Promise<{ code: number | null; stdout: string; stderr: string }>;

export const runQwenTtsCommand: QwenTtsCommand = (python, runner, input, options) =>
  runPythonJsonProcess(python, runner, input, options, {
    label: "Qwen3-TTS runner", code: "QWEN_TTS", launchError: "无法启动 Qwen3-TTS runner",
    stdoutBytes: 256_000, stderrBytes: 8192,
    send(stdin, json) { stdin.write(json, () => {}); if (!stdin.destroyed) stdin.end(); },
  });
