/** 积分金额精度转换（与服务端一致的展示归一化，不依赖任何 Node/服务端模块）。 */
export const CREDIT_UNITS_PER_POINT = 100;

export function toUnits(points: number): number {
  if (!Number.isFinite(points)) throw new Error("积分金额必须是有限数字");
  return Math.round(points * CREDIT_UNITS_PER_POINT);
}

export function fromUnits(units: number): number {
  if (!Number.isFinite(units)) throw new Error("积分金额必须是有限数字");
  return Math.round(units) / CREDIT_UNITS_PER_POINT;
}

export function normalizePoints(points: number): number {
  return fromUnits(toUnits(points));
}

/** 对外展示用：固定两位小数并去掉多余的 0（0.05 / 12 / 12.5）。 */
export function formatPoints(points: number): string {
  return normalizePoints(points).toFixed(2).replace(/\.?0+$/, "");
}
