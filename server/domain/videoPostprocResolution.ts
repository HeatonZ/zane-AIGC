import { HttpError } from "../errors.js";

export const VIDEO_POSTPROC_DEFAULT_SHORT_SIDE = 1080;

export interface VideoPostprocDimensions {
  width: number;
  height: number;
}

function invalid(message: string): never {
  throw new HttpError(400, message, "VIDEO_POSTPROC_INPUT_INVALID");
}

function positiveInteger(value: number, name: string): number {
  if (!Number.isSafeInteger(value) || value < 1) invalid(name + " 必须是正整数");
  return value;
}

function evenDimension(value: number, name: string): number {
  positiveInteger(value, name);
  if (value % 2 !== 0) invalid(name + " 必须是偶数");
  return value;
}

/**
 * Match the SeedVR2 custom-node resize geometry: the requested value is the
 * short edge, the long edge is truncated by torchvision's integer resize, and
 * the result is rounded down to an even codec dimension.
 */
export function seedvr2TargetDimensions(sourceWidth: number, sourceHeight: number, shortSide: number): VideoPostprocDimensions {
  positiveInteger(sourceWidth, "源视频宽度");
  positiveInteger(sourceHeight, "源视频高度");
  positiveInteger(shortSide, "目标短边");
  if (shortSide % 2 !== 0) invalid("目标短边必须是偶数");
  const sourceShort = Math.min(sourceWidth, sourceHeight);
  const sourceLong = Math.max(sourceWidth, sourceHeight);
  const scaledLong = Math.floor((shortSide * sourceLong) / sourceShort);
  const evenLong = scaledLong - (scaledLong % 2);
  if (evenLong < 2) invalid("目标长边计算结果无效");
  if (shortSide < 64 || evenLong < 64 || shortSide > 7680 || evenLong > 7680) {
    invalid("目标宽高必须在 64–7680 范围内");
  }
  return sourceWidth <= sourceHeight
    ? { width: shortSide, height: evenLong }
    : { width: evenLong, height: shortSide };
}

export function resolveVideoPostprocTarget(
  sourceWidth: number,
  sourceHeight: number,
  requested?: VideoPostprocDimensions,
): VideoPostprocDimensions {
  const sourceShort = Math.min(sourceWidth, sourceHeight);
  if (!requested) {
    const targetShort = Math.max(VIDEO_POSTPROC_DEFAULT_SHORT_SIDE, sourceShort + (sourceShort % 2));
    return seedvr2TargetDimensions(sourceWidth, sourceHeight, targetShort);
  }
  const width = evenDimension(requested.width, "目标宽度");
  const height = evenDimension(requested.height, "目标高度");
  if (width < 64 || height < 64 || width > 7680 || height > 7680) invalid("目标宽高必须在 64–7680 范围内");
  const targetShort = Math.min(width, height);
  if (targetShort < sourceShort) invalid("SeedVR2 目标短边不能小于源视频短边");
  const expected = seedvr2TargetDimensions(sourceWidth, sourceHeight, targetShort);
  if (expected.width !== width || expected.height !== height) {
    invalid("目标宽高必须保持源视频宽高比；期望 " + expected.width + "×" + expected.height);
  }
  return expected;
}
