import { lstat, mkdtemp, rename, rm } from "node:fs/promises";
import path from "node:path";
import { HttpError } from "../errors.js";
import { throwIfAborted } from "./cancellation.js";
import { runTelaCommand } from "./telaProcess.js";
import type { TelaServeManager } from "./telaServe.js";
import { probeVideoFile } from "./videoPostprocProcess.js";
import type { TelaService } from "../services/telaService.js";
import type { RelayVsrUpscaleInput, RelayVsrUpscaler } from "../services/videoPostprocService.js";

const selector = "relayvsr:x2";
const maxOutputBytes = 8 * 1024 ** 3;

async function assertOutput(file: string) {
  const info = await lstat(file).catch(() => undefined);
  if (!info?.isFile() || info.size <= 0 || info.size > maxOutputBytes) {
    throw new HttpError(502, "RelayVSR 输出不存在或大小越界", "VIDEO_POSTPROC_OUTPUT_INVALID");
  }
}

function checkExit(stage: string, code: number | null, stderr: string) {
  if (code !== 0) {
    throw new HttpError(502, `${stage} 失败（退出码 ${code ?? "未知"}）：${stderr.slice(-500)}`, "VIDEO_POSTPROC_PROCESS_FAILED");
  }
}

export function createRelayVsrUpscaler({ telaServe, telaService, ffprobePath }: {
  telaServe: Pick<TelaServeManager, "upscale">;
  telaService: Pick<TelaService, "read" | "command">;
  ffprobePath: string;
}): RelayVsrUpscaler {
  const ffmpegPath = path.join(path.dirname(ffprobePath), process.platform === "win32" ? "ffmpeg.exe" : "ffmpeg");
  const runFfmpeg = (args: string[], modelsPath: string, timeoutMs: number, signal?: AbortSignal) =>
    runTelaCommand(ffmpegPath, args, { modelsPath, timeoutMs, signal });
  return {
    async upscale(input: RelayVsrUpscaleInput) {
      const { inputPath, outputPath, workDirectory, targetWidth, targetHeight, modelsPath: modelsOverride, timeoutMs, signal } = input;
      throwIfAborted(signal);
      if (![targetWidth, targetHeight].every(value => Number.isSafeInteger(value) && value > 0)) {
        throw new HttpError(400, "RelayVSR 目标宽高必须是正整数", "VIDEO_POSTPROC_INPUT_INVALID");
      }
      const deadline = performance.now() + timeoutMs;
      const timeoutError = () => new HttpError(504, "RelayVSR 视频后处理超时", "VIDEO_POSTPROC_PROCESS_FAILED");
      const remaining = () => {
        throwIfAborted(signal);
        const ms = Math.ceil(deadline - performance.now());
        if (ms <= 0) throw timeoutError();
        return ms;
      };
      const settings = telaService.read();
      const modelsPath = modelsOverride ?? settings.modelsPath;
      const ref = path.resolve(inputPath);
      const tempDir = await mkdtemp(path.join(path.resolve(workDirectory), "relayvsr-"));
      const raw = path.join(tempDir, "relayvsr-x2.mp4");
      try {
        let useCli = !settings.serveEnabled;
        if (!useCli) {
          try {
            await telaServe.upscale({
              executable: settings.executablePath, modelsPath, device: settings.device,
              refs: [ref], options: [`upscaler=${selector}`], out: raw, maxVideoBytes: maxOutputBytes,
              idleFreeSeconds: settings.serveIdleFreeSeconds, timeoutMs: remaining(), signal,
            });
          } catch (error) {
            if (!(error instanceof HttpError) || error.code !== "TELA_SERVE_UNSUPPORTED") throw error;
            useCli = true;
          }
        }
        if (useCli) {
          const result = await telaService.command(settings.executablePath, [
            "render", "--models", modelsPath, "--device", String(settings.device), "--input", ref,
            "--upscaler", selector, "--output", raw,
          ], { modelsPath, timeoutMs: remaining(), signal });
          checkExit("RelayVSR CLI", result.code, result.stderr);
        }

        await assertOutput(raw);
        const probeTimeout = AbortSignal.timeout(remaining());
        const probeSignal = signal ? AbortSignal.any([signal, probeTimeout]) : probeTimeout;
        let probe;
        try { probe = await probeVideoFile(ffprobePath, raw, { signal: probeSignal }); }
        catch (error) {
          throwIfAborted(signal);
          if (probeTimeout.aborted) throw timeoutError();
          throw error;
        }

        let final = raw;
        if (probe.video.width !== targetWidth || probe.video.height !== targetHeight) {
          final = path.join(tempDir, "resized.mp4");
          const result = await runFfmpeg([
            "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-i", raw,
            "-map", "0:v:0", "-an", "-vf", `scale=${targetWidth}:${targetHeight}`,
            "-c:v", "libx264", "-crf", "14", "-preset", "slow", final,
          ], modelsPath, remaining(), signal);
          checkExit("ffmpeg", result.code, result.stderr);
          if (probe.hasAudio) {
            const muxed = path.join(tempDir, "muxed.mp4");
            const mux = await runFfmpeg([
              "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-i", final,
              "-f", "mov", "-i", raw, "-map", "0:v:0", "-map", "1:a:0?", "-c", "copy", muxed,
            ], modelsPath, remaining(), signal);
            checkExit("ffmpeg audio mux", mux.code, mux.stderr);
            final = muxed;
          }
          await assertOutput(final);
        }
        remaining();
        await rename(final, outputPath);
      } catch (error) {
        throwIfAborted(signal);
        if (error instanceof HttpError && (error.code === "TELA_PROCESS_TIMEOUT" || error.code === "TELA_SERVE_UNAVAILABLE" && /启动超时/.test(error.message))) throw timeoutError();
        if (error instanceof HttpError && error.code === "TELA_PROCESS_FAILED") {
          throw new HttpError(error.status, error.message, "VIDEO_POSTPROC_PROCESS_FAILED");
        }
        throw error;
      } finally {
        await rm(tempDir, { recursive: true, force: true }).catch(() => undefined);
      }
    },
  };
}
