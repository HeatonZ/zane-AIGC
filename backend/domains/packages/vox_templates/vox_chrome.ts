/**
 * Vox 4.12.0 — 顶层 `chrome` 开关解析（页眉 / 页脚 / AI 角标）。
 *
 * 纯函数、零 import，便于 bun 单测；任何非法值一律回落默认，绝不抛错。
 * 正式口径只有 `chrome` 对象（不存在 showChrome / aiBadge 别名）。
 */

export type VoxChromeBadge = 'inline' | 'corner' | 'none';

export interface VoxChromeSpec {
  /** 默认 true；false = 整个页眉层不渲染（左竖条 / label / 进度线 / 页码 / AI 文本全无），不留空白条 */
  header?: boolean;
  /** reserved：当前引擎没有底部 chrome，此键先接受、无渲染效果 */
  footer?: boolean;
  /** 默认 `header ? 'inline' : 'none'`；'corner' = 引擎层右下角极简低透明度小字 */
  badge?: VoxChromeBadge;
}

export interface ResolvedVoxChrome {
  header: boolean;
  footer: boolean;
  badge: VoxChromeBadge;
}

/** 页眉右上 / 右下角角标共用文案 */
export const VOX_AI_BADGE_TEXT = 'AI 生成 · 故事虚构';

export const DEFAULT_VOX_CHROME: ResolvedVoxChrome = {
  header: true,
  footer: true,
  badge: 'inline',
};

/**
 * 把任意输入（缺省 / 非对象 / 字段类型不符）收敛成合法 chrome 配置。
 * - header / footer：只认 boolean，缺省或非法回落 true
 * - badge：只认 'inline' | 'corner' | 'none'；缺省或非法回落 `header ? 'inline' : 'none'`
 */
export function resolveVoxChrome(raw?: unknown): ResolvedVoxChrome {
  const src =
    raw && typeof raw === 'object' && !Array.isArray(raw)
      ? (raw as Record<string, unknown>)
      : {};
  const header = typeof src.header === 'boolean' ? src.header : true;
  const footer = typeof src.footer === 'boolean' ? src.footer : true;
  const rawBadge = src.badge;
  const badge: VoxChromeBadge =
    rawBadge === 'inline' || rawBadge === 'corner' || rawBadge === 'none'
      ? rawBadge
      : header
        ? 'inline'
        : 'none';
  return {header, footer, badge};
}
