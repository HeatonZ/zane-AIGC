import React, {useEffect, useState} from 'react';
import {
  AbsoluteFill,
  Audio,
  Img,
  Sequence,
  continueRender,
  delayRender,
  interpolate,
  random,
  staticFile,
  useCurrentFrame,
} from 'remotion';
import activeSpecData from './active_spec.json';
import {
  CameraBeatSpec,
  CameraMovePreset,
  DepthParallaxStage,
  EditorialHeader,
  EvidenceCalloutBadge,
  FlashCut,
  FullBleedShot,
  HandDrawnSvg,
  HighlighterSwipe,
  KineticStoryCaption,
  MagnifierLoupe,
  MatchCutObject,
  PaperConfettiLayer,
  PaperMaskWipe,
  PaperSlideTransition,
  SfxCue,
  SpotlightFocus,
  StampSeal,
  StarburstRays,
  TearWipeTransition,
  VOX_COLORS,
  VoxFlipCard,
  VoxFlipSpec,
  VoxLayerMotionSpec,
  VoxMatchCutSpec,
  VoxPeelReveal,
  VoxPeelSpec,
  VoxPropLayer,
  VoxPropSpec,
  VoxRackFocusSpec,
  VoxStampOverlay,
  VoxStampOverlaySpec,
  VoxTilt3dSpec,
  VoxWipeSpec,
  WashiTape,
  WhipTransition,
  clamp01,
  easeInOutCubic,
  easeOutBack,
  easeOutCubic,
  evalCameraBeats,
  progress,
  resolveCameraMove,
} from './VoxKit';
import {VOX_AI_BADGE_TEXT, resolveVoxChrome} from './vox_chrome';
import type {ResolvedVoxChrome, VoxChromeSpec} from './vox_chrome';

/**
 * VoxStoryEngine v3.0 — True Vox Motion-Graphics + Multi-Beat Camera Choreography
 *
 * 支持 11 种视觉新闻与实景叙事模板（100% 向后兼容 v2.x）：
 * 实景/景深（7 种）：
 *   hook_25d | full_callout | depth_title | ruler_measure | spotlight_pan | formula_breakdown | closure_seal
 * 纯正 Vox 信息图/纸媒切出（4 种，v3.0 新增）：
 *   bar_compare | unit_grid_reveal | evidence_desk | kinetic_stat_punch
 */

export interface MetricCardSpec {
  label: string;
  value: string;
  unit?: string;
  subLine?: string;
  alertTag?: string;
  accentColor?: string;
  x?: number;
  y?: number;
  enterAt?: number;
}

export interface FormulaRowSpec {
  text: string;
  highlight?: string;
  at: number;
  accentColor?: string;
}

export interface BarCompareSpec {
  kicker?: string;
  title: string;
  subtitle?: string;
  propSrc?: string;
  maxValue?: number;
  /** 数值标签锚点：'row'（默认，旧行为：数字固定在标签行末）| 'bar'（数字锚定柱体右端，随柱长移动） */
  labelAnchor?: 'row' | 'bar';
  /** 轴刻度小数位；不填沿用旧行为（Math.round 取整） */
  tickDecimals?: number;
  /** 直接指定 0/25/50/75/100% 五个等距刻度标签（从 0 到 maxValue），优先于 maxValue 均分 */
  ticks?: number[];
  baseBar: {
    label: string;
    value: number;
    unit: string;
    color?: string;
    subTag?: string;
    /** 数值小数位；不填沿用旧行为（整数四舍五入） */
    valueDecimals?: number;
    /** 收敛后直接显示的文本（如 '19.0'）；优先于 valueDecimals，滚动过程中仍按数值变化 */
    valueText?: string;
  };
  compareBar: {
    label: string;
    value: number;
    unit: string;
    color?: string;
    deltaLabel: string;
    deltaColor?: string;
    subTag?: string;
    valueDecimals?: number;
    valueText?: string;
  };
  verdict?: string;
  verdictAt?: number;
  compareAt?: number;
}

export interface UnitGridRevealSpec {
  kicker?: string;
  title: string;
  rows: number;
  cols: number;
  floorPrefix?: string;
  fillStartAt?: number;
  fillDur?: number;
  unitLabel?: string;
  counterSubLabel?: string;
  activeColor?: string;
  hotColor?: string;
  stages: Array<{
    at: number;
    label: string;
    value?: string;
    subText?: string;
    highlightColor?: string;
    odometerFrom?: number;
    odometerTo?: number;
    odometerDur?: number;
    odometerPrefix?: string;
    odometerSuffix?: string;
  }>;
}

export interface EvidenceCardSpec {
  tag?: string;
  title: string;
  propSrc?: string;
  propMaxH?: number;
  doc?: {
    header: string;
    lines: string[];
    highlightLineIndex?: number;
    highlightColor?: string;
    stampText?: string;
  };
  highlightText?: string;
  highlightColor?: string;
  rotate?: number;
  enterAt?: number;
}

export interface EvidenceDeskSpec {
  theme?: 'warm' | 'slate';
  kicker?: string;
  title: string;
  left: EvidenceCardSpec;
  right: EvidenceCardSpec;
  arrowAt?: number;
  verdict?: string;
  verdictAt?: number;
  verdictColor?: string;
}

export interface KineticStatPunchSpec {
  theme?: 'ink' | 'warm' | 'crimson';
  kicker?: string;
  headline: string;
  headlineColor?: string;
  headlineSize?: number;
  subline?: string;
  sublineStyle?: 'highlight' | 'underline' | 'plain';
  accentColor?: string;
}

export interface ScrapbookEndingSpec {
  theme?: 'warm' | 'dark';
  kicker?: string;
  title: string;
  subtitle?: string;
  accentColor?: string;
  cards: Array<{
    src: string;
    label?: string;
  }>;
}

export interface MechanismDemoSpec {
  kicker?: string;
  title: string;
  subtitle?: string;
  displayLabel?: string;
  initialDisplay: string;
  keypadLabels: string[]; // 12 keys (4 cols x 3 rows)
  steps: Array<{
    at: number;
    keyIndex: number;
    displayValue: string;
    displayAlert?: boolean;
    badgeText?: string;
    stepLabel?: string;
  }>;
  verdict?: string;
  verdictAt?: number;
}

export interface TimelineRouteSpec {
  theme?: 'warm' | 'dark';
  kicker?: string;
  title: string;
  nodes: Array<{
    at: number;
    tag: string;
    title: string;
    detail?: string;
    accentColor?: string;
  }>;
}

export interface StarburstSpec {
  cx?: number;
  cy?: number;
  color?: string;
  opacity?: number;
  rays?: number;
}

export interface VoxShotSpec {
  id: string;
  kind:
    | 'hook_25d'
    | 'full_callout'
    | 'depth_title'
    | 'ruler_measure'
    | 'spotlight_pan'
    | 'formula_breakdown'
    | 'closure_seal'
    | 'bar_compare'
    | 'unit_grid_reveal'
    | 'evidence_desk'
    | 'kinetic_stat_punch'
    | 'scrapbook_ending'
    | 'mechanism_demo'
    | 'timeline_route';
  from: number;
  dur: number;
  headerLabel: string;
  accentColor?: string;
  flash?: boolean;
  tearWipe?: boolean;
  transition?: 'flash' | 'tear' | 'whip_left' | 'whip_up' | 'paper_slide';

  // v4.8 element-level motion primitives (all optional; absent = legacy rendering path)
  layerMotion?: VoxLayerMotionSpec;
  wipe?: VoxWipeSpec;
  props?: VoxPropSpec[];
  matchCut?: VoxMatchCutSpec;

  // v4.9 element-level motion primitives (all optional; absent = legacy rendering path)
  flip?: VoxFlipSpec;
  tilt3d?: VoxTilt3dSpec;
  peel?: VoxPeelSpec;
  rackFocus?: VoxRackFocusSpec;
  stampOverlay?: VoxStampOverlaySpec;

  // Media paths relative to public/active_story/
  src?: string;
  bgSrc?: string;
  fgSrc?: string;

  // Camera motion (supports multi-beat choreography & impact shake!)
  scaleFrom?: number;
  scaleTo?: number;
  panXFrom?: number;
  panXTo?: number;
  panYFrom?: number;
  panYTo?: number;
  cameraMove?: CameraMovePreset;
  cameraBeats?: CameraBeatSpec[];
  shakeAt?: number[];
  popInFg?: boolean;
  starburst?: StarburstSpec;
  topShade?: number;
  bottomShade?: number;
  brightness?: number;

  // hook_25d / depth_title
  bigTop?: string;
  bigMain?: string;
  bigTitle?: string;
  bigTopSize?: number;
  bigMainSize?: number;
  bigTitleSize?: number;
  bigTopColor?: string;
  bigTopPx?: number;
  bigLeftPx?: number;
  bigAlign?: 'left' | 'center';
  behindFadeAt?: number;
  subRibbon?: string;
  metric?: MetricCardSpec;

  // full_callout / badges
  badge?: {
    indexTag?: string;
    label: string;
    subText?: string;
    x: number;
    y: number;
    enterAt?: number;
    accentColor?: string;
    variant?: 'editorial_paper' | 'dark_glass';
  };
  highlighter?: {
    text: string;
    x: number;
    y: number;
    enterAt?: number;
    color?: string;
    textColor?: string;
    size?: number;
    rotate?: number;
  };
  calloutBox?: {
    kind: 'circle' | 'arrow' | 'underline';
    x: number;
    y: number;
    w: number;
    h: number;
    color?: string;
    strokeWidth?: number;
    enterAt?: number;
    drawDur?: number;
    rotate?: number;
    flipX?: boolean;
  };
  extraCallouts?: Array<{
    kind: 'circle' | 'arrow' | 'underline';
    x: number;
    y: number;
    w: number;
    h: number;
    color?: string;
    strokeWidth?: number;
    enterAt?: number;
    drawDur?: number;
    rotate?: number;
    flipX?: boolean;
  }>;
  extraHighlighters?: Array<{
    text: string;
    x: number;
    y: number;
    enterAt?: number;
    color?: string;
    textColor?: string;
    size?: number;
    rotate?: number;
  }>;
  magnifier?: {
    src?: string;
    focusX: number;
    focusY: number;
    cx: number;
    cy: number;
    radius?: number;
    zoom?: number;
    enterAt?: number;
    exitAt?: number;
    label?: string;
    accentColor?: string;
    overlayText?: string;
    overlayColor?: string;
  };

  // ruler_measure
  ruler?: {
    label: string;
    startVal: number;
    endVal: number;
    unit: string;
    lineY: number;
    x0: number;
    x1: number;
    subText?: string;
    enterAt?: number;
  };

  // spotlight_pan
  spotlight?: {
    from: [number, number, number, number];
    to: [number, number, number, number];
    switchAt: number;
    leftLabel: string;
    leftSub?: string;
    leftTagX?: number;
    leftTagY?: number;
    rightLabel: string;
    rightSub?: string;
    rightTagX?: number;
    rightTagY?: number;
    rightColor?: string;
    circleBox?: [number, number, number, number];
    /** 隐藏写死的 ①/② 编号卡，仅保留文字标签 */
    tagless?: boolean;
  };

  // formula_breakdown
  formula?: {
    title: string;
    x?: number;
    y?: number;
    rows: FormulaRowSpec[];
  };

  // closure_seal
  seal?: {
    text: string;
    subText?: string;
    x: number;
    y: number;
    enterAt?: number;
    color?: string;
    rotate?: number;
  };
  points?: Array<[number, number]>;

  // v3.0 pure Vox motion-graphics cutaways
  barCompare?: BarCompareSpec;
  unitGrid?: UnitGridRevealSpec;
  evidenceDesk?: EvidenceDeskSpec;
  kineticPunch?: KineticStatPunchSpec;

  // v4.0 scrapbook collage ending
  scrapbook?: ScrapbookEndingSpec;

  // v4.5 mechanism explainer & timeline route
  mechanism?: MechanismDemoSpec;
  timeline?: TimelineRouteSpec;
}

export interface VoxCaptionSpec {
  from: number;
  dur: number;
  text: string;
  highlights?: string[];
  line2At?: number;
}

export interface VoxSfxSpec {
  src: string;
  at: number;
  volume?: number;
  dur?: number;
}

export interface VoxBgmDropSpec {
  atSec: number;
  durSec?: number;
}

export interface VoxConfettiSpec {
  enabled?: boolean;
  colors?: string[];
  count?: number;
  opacity?: number;
}

export interface VoxStorySpec {
  title: string;
  fps: number;
  totalFrames: number;
  narration: string;
  bgm?: string;
  bgmVolume?: number;
  bgmSidechain?: boolean;
  bgmDrops?: VoxBgmDropSpec[];
  confetti?: VoxConfettiSpec;
  grain?: string;
  /** v4.12 顶层 chrome 开关（页眉 / 页脚 / AI 角标）；缺省 = 旧版页眉 + inline 角标 */
  chrome?: VoxChromeSpec;
  shots: VoxShotSpec[];
  captions: VoxCaptionSpec[];
  sfx: VoxSfxSpec[];
}

const SPEC = activeSpecData as VoxStorySpec;
const pfx = (rel?: string) => (rel ? `active_story/${rel.replace(/^\/+/, '')}` : '');

/** 通用右上实时数据对比卡 */
const GenericMetricCard: React.FC<{spec: MetricCardSpec}> = ({spec}) => {
  const frame = useCurrentFrame();
  const enterAt = spec.enterAt ?? 4;
  if (frame < enterAt) return null;
  const p = easeOutCubic(progress(frame, enterAt, 7));
  const accent = spec.accentColor ?? VOX_COLORS.vermilion;

  return (
    <div
      style={{
        position: 'absolute',
        left: spec.x ?? 658,
        top: spec.y ?? 132,
        width: 368,
        padding: '16px 20px',
        backgroundColor: 'rgba(12,14,18,0.86)',
        border: '1.5px solid rgba(255,228,77,0.40)',
        borderLeft: `6px solid ${accent}`,
        borderRadius: 10,
        backdropFilter: 'blur(8px)',
        boxShadow: '0 14px 32px rgba(0,0,0,0.48)',
        opacity: p,
        transform: `translateY(${(1 - p) * -18}px)`,
        zIndex: 16,
        pointerEvents: 'none',
      }}
    >
      <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6}}>
        <span style={{fontFamily: 'NotoSC, sans-serif', fontSize: 22, fontWeight: 700, color: VOX_COLORS.creamSoft}}>
          {spec.label}
        </span>
        {spec.alertTag && (
          <span
            style={{
              fontFamily: 'NotoSC, sans-serif',
              fontSize: 19,
              fontWeight: 900,
              color: '#FFFFFF',
              backgroundColor: accent,
              padding: '2px 9px',
              borderRadius: 4,
            }}
          >
            ● {spec.alertTag}
          </span>
        )}
      </div>
      <div style={{display: 'flex', alignItems: 'baseline', gap: 6}}>
        <span style={{fontFamily: 'Consolas, monospace', fontSize: 58, fontWeight: 900, color: VOX_COLORS.highlightYellow, lineHeight: 1.0}}>
          {spec.value}
        </span>
        {spec.unit && (
          <span style={{fontFamily: 'NotoSC, sans-serif', fontSize: 26, fontWeight: 800, color: VOX_COLORS.creamText}}>
            {spec.unit}
          </span>
        )}
      </div>
      {spec.subLine && (
        <div
          style={{
            marginTop: 8,
            paddingTop: 7,
            borderTop: '1px dashed rgba(255,255,255,0.28)',
            fontFamily: 'NotoSC, sans-serif',
            fontSize: 22,
            fontWeight: 700,
            color: 'rgba(245,239,226,0.88)',
          }}
        >
          {spec.subLine}
        </div>
      )}
    </div>
  );
};

/** 激光测距尺规动态叠加层 */
const LaserRulerOverlay: React.FC<{spec: NonNullable<VoxShotSpec['ruler']>}> = ({spec}) => {
  const frame = useCurrentFrame();
  const enterAt = spec.enterAt ?? 6;
  if (frame < enterAt) return null;
  const p = easeOutCubic(progress(frame, enterAt, 22));
  const curX = interpolate(p, [0, 1], [spec.x0, spec.x1]);
  const curVal = interpolate(p, [0, 1], [spec.startVal, spec.endVal]).toFixed(1);
  const pulse = 0.72 + 0.28 * Math.sin((frame / 4) * Math.PI);

  return (
    <AbsoluteFill style={{pointerEvents: 'none', zIndex: 15}}>
      <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{display: 'block'}}>
        <line x1={spec.x0} y1={spec.lineY} x2={curX} y2={spec.lineY} stroke="#FF3B30" strokeWidth={6} strokeLinecap="round" />
        <line x1={spec.x0} y1={spec.lineY - 26} x2={spec.x0} y2={spec.lineY + 26} stroke={VOX_COLORS.highlightYellow} strokeWidth={5} />
        <line x1={curX} y1={spec.lineY - 26} x2={curX} y2={spec.lineY + 26} stroke={VOX_COLORS.highlightYellow} strokeWidth={5} />
        <circle cx={curX} cy={spec.lineY} r={18} fill={`rgba(255,59,48,${pulse * 0.45})`} />
        <circle cx={curX} cy={spec.lineY} r={8} fill="#FFFFFF" stroke="#FF3B30" strokeWidth={4} />
      </svg>
      <div
        style={{
          position: 'absolute',
          left: Math.min(Math.max(54, (spec.x0 + curX) / 2 - 190), 640),
          top: spec.lineY - 122,
          backgroundColor: 'rgba(12,14,18,0.88)',
          borderLeft: `6px solid ${VOX_COLORS.vermilion}`,
          borderRadius: '0 8px 8px 0',
          padding: '10px 22px',
          boxShadow: '0 10px 26px rgba(0,0,0,0.45)',
        }}
      >
        <div style={{fontFamily: 'NotoSC, sans-serif', fontSize: 22, fontWeight: 700, color: VOX_COLORS.creamSoft}}>
          {spec.label}
        </div>
        <div style={{fontFamily: 'Consolas, monospace', fontSize: 48, fontWeight: 900, color: VOX_COLORS.highlightYellow, lineHeight: 1.08}}>
          {curVal} <span style={{fontSize: 26, color: '#FFFFFF'}}>{spec.unit}</span>
        </div>
        {spec.subText && (
          <div style={{fontFamily: 'NotoSC, sans-serif', fontSize: 22, fontWeight: 700, color: '#FF7B72', marginTop: 2}}>
            {spec.subText}
          </div>
        )}
      </div>
    </AbsoluteFill>
  );
};

/** 算账拆解动态浮层 */
const FormulaCardOverlay: React.FC<{spec: NonNullable<VoxShotSpec['formula']>}> = ({spec}) => {
  const frame = useCurrentFrame();
  return (
    <div
      style={{
        position: 'absolute',
        left: spec.x ?? 62,
        top: spec.y ?? 210,
        width: 956,
        backgroundColor: 'rgba(12,14,18,0.86)',
        border: '1.5px solid rgba(255,228,77,0.34)',
        borderTop: `6px solid ${VOX_COLORS.vermilion}`,
        borderRadius: 12,
        padding: '20px 28px',
        boxShadow: '0 18px 40px rgba(0,0,0,0.52)',
        backdropFilter: 'blur(8px)',
        zIndex: 16,
        pointerEvents: 'none',
      }}
    >
      <div style={{fontFamily: 'NotoSC, sans-serif', fontSize: 26, fontWeight: 800, letterSpacing: 3, color: VOX_COLORS.highlightYellow, marginBottom: 14}}>
        {spec.title}
      </div>
      <div style={{display: 'flex', flexDirection: 'column', gap: 12}}>
        {spec.rows.map((row, idx) => {
          if (frame < row.at) return null;
          const p = easeOutCubic(progress(frame, row.at, 7));
          const parts = row.highlight ? row.text.split(row.highlight) : [row.text];
          return (
            <div
              key={idx}
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 14,
                opacity: p,
                transform: `translateX(${(1 - p) * -26}px)`,
                borderLeft: `5px solid ${row.accentColor ?? VOX_COLORS.highlightYellow}`,
                paddingLeft: 16,
                paddingTop: 4,
                paddingBottom: 4,
              }}
            >
              <span style={{fontFamily: 'NotoSC, sans-serif', fontSize: idx === spec.rows.length - 1 ? 44 : 34, fontWeight: 900, color: '#FFFFFF', lineHeight: 1.2}}>
                {row.highlight && parts.length > 1 ? (
                  <>
                    {parts[0]}
                    <span style={{color: row.accentColor ?? VOX_COLORS.highlightYellow}}>{row.highlight}</span>
                    {parts.slice(1).join(row.highlight)}
                  </>
                ) : (
                  row.text
                )}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
};

/* ============================================================================
 * v3.0 纯正 Vox 编辑级信息图与纸媒档案桌切出场景
 * ========================================================================== */

const GrainOverlay: React.FC<{grainSrc?: string; opacity?: number; blend?: 'overlay' | 'multiply' | 'screen'}> = ({
  grainSrc,
  opacity = 0.035,
  blend = 'overlay',
}) => {
  if (!grainSrc) return null;
  return (
    <Img
      src={staticFile(grainSrc)}
      style={{
        position: 'absolute',
        left: -20,
        top: -20,
        width: 1120,
        height: 1960,
        opacity: Math.min(opacity, 0.04),
        mixBlendMode: blend,
        pointerEvents: 'none',
        zIndex: 8,
      }}
    />
  );
};

/** 模板 1：深蓝制图网格柱状图对比动效 (bar_compare) */
const BarCompareScene: React.FC<{shot: VoxShotSpec; grain?: string}> = ({shot, grain}) => {
  const frame = useCurrentFrame();
  const cfg = shot.barCompare!;
  const maxVal = cfg.maxValue ?? Math.max(cfg.baseBar.value, cfg.compareBar.value) * 1.14;
  const barAreaW = 860;
  const basePct = clamp01(cfg.baseBar.value / maxVal);
  const compPct = clamp01(cfg.compareBar.value / maxVal);

  const pBase = easeOutCubic(progress(frame, 8, 20));
  const compareAt = cfg.compareAt ?? Math.max(46, Math.round(shot.dur * 0.42));
  const pComp = easeOutCubic(progress(frame, compareAt, 22));
  const pDelta = easeOutCubic(progress(frame, compareAt + 14, 14));
  const verdictAt = cfg.verdictAt ?? compareAt + 24;
  const pVerdict = easeOutCubic(progress(frame, verdictAt, 10));

  const baseW = barAreaW * basePct * pBase;
  const compW = barAreaW * compPct * pComp;
  const baseEndX = 64 + barAreaW * basePct;
  const deltaStartX = 64 + Math.min(compW, barAreaW * basePct);
  const deltaW = Math.max(0, compW - barAreaW * basePct);

  // 数值/刻度口径：不传新字段时与旧版逐像素一致（整数四舍五入 + 行末锚点）
  const labelAnchor = cfg.labelAnchor ?? 'row';
  const tickVals =
    Array.isArray(cfg.ticks) && cfg.ticks.length === 5
      ? cfg.ticks
      : [0, 0.25, 0.5, 0.75, 1].map((f) => maxVal * f);
  const fmtTick = (v: number) => {
    if (cfg.tickDecimals == null) return String(Math.round(v));
    const s = v.toFixed(cfg.tickDecimals);
    return s.indexOf('.') >= 0 ? s.replace(/0+$/, '').replace(/\.$/, '') : s;
  };
  const fmtVal = (raw: number, final: number, decimals?: number, text?: string) => {
    if (text && Math.abs(raw - final) < 1e-9) return text;
    if (decimals == null) return String(Math.round(raw));
    return raw.toFixed(decimals);
  };
  const baseNum = fmtVal(cfg.baseBar.value * pBase, cfg.baseBar.value, cfg.baseBar.valueDecimals, cfg.baseBar.valueText);
  const compNum = fmtVal(cfg.compareBar.value * pComp, cfg.compareBar.value, cfg.compareBar.valueDecimals, cfg.compareBar.valueText);

  const stripeId = `vox-stripe-${shot.id.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const propEnter = easeOutCubic(progress(frame, 4, 12));

  const baseColor = cfg.baseBar.color ?? '#3B82C4';
  const compColor = cfg.compareBar.color ?? '#D9A441';
  const deltaColor = cfg.compareBar.deltaColor ?? VOX_COLORS.vermilion;

  return (
    <AbsoluteFill style={{backgroundColor: '#0D1B2A', overflow: 'hidden'}}>
      {/* 制图蓝网格 */}
      <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{position: 'absolute', inset: 0}}>
        <defs>
          <pattern id={`bpgrid-${stripeId}`} width="48" height="48" patternUnits="userSpaceOnUse">
            <path d="M 48 0 L 0 0 0 48" fill="none" stroke="rgba(130,196,255,0.10)" strokeWidth="1.5" />
          </pattern>
          <pattern id={stripeId} width="18" height="18" patternUnits="userSpaceOnUse" patternTransform="rotate(42)">
            <rect width="18" height="18" fill={deltaColor} />
            <line x1="0" y1="0" x2="0" y2="18" stroke="rgba(255,228,77,0.52)" strokeWidth="6" />
          </pattern>
        </defs>
        <rect width="1080" height="1920" fill={`url(#bpgrid-${stripeId})`} />
        {/* 左侧纵坐标尺规刻线 */}
        <line x1="64" y1="530" x2="64" y2="1120" stroke="rgba(190,224,255,0.45)" strokeWidth="3" />
        {tickVals.map((tv, i) => {
          const x = 64 + barAreaW * (i / 4);
          return (
            <g key={i}>
              <line x1={x} y1="550" x2={x} y2="1110" stroke="rgba(190,224,255,0.12)" strokeWidth="2" strokeDasharray="6 8" />
              <text x={x} y="1148" fill="rgba(190,224,255,0.56)" fontSize="22" fontFamily="Consolas, monospace" textAnchor="middle">
                {fmtTick(tv)}{cfg.baseBar.unit}
              </text>
            </g>
          );
        })}
        {/* 基线垂直虚线（82㎡ 基准） */}
        {frame >= compareAt - 8 && (
          <line
            x1={baseEndX}
            y1="560"
            x2={baseEndX}
            y2={560 + 540 * easeOutCubic(progress(frame, compareAt - 8, 12))}
            stroke={VOX_COLORS.highlightYellow}
            strokeWidth="4"
            strokeDasharray="12 10"
          />
        )}
      </svg>

      {/* 右上角实物道具（贴半透明胶带） */}
      {cfg.propSrc && (
        <div
          style={{
            position: 'absolute',
            right: 46,
            top: 158,
            width: 245,
            transform: `translateY(${Math.sin(frame / 36) * 2}px) rotate(4.5deg) scale(${0.92 + 0.08 * propEnter})`,
            opacity: clamp01(propEnter * 1.4),
            filter: 'drop-shadow(6px 14px 20px rgba(0,0,0,0.5))',
            zIndex: 11,
            pointerEvents: 'none',
          }}
        >
          <Img src={staticFile(pfx(cfg.propSrc))} style={{width: '100%', height: 'auto', display: 'block'}} />
          <WashiTape width={112} height={30} rotate={-14} style={{top: -10, left: 66}} />
        </div>
      )}

      {/* 标题区 */}
      <div style={{position: 'absolute', left: 64, top: 186, width: cfg.propSrc ? 690 : 940, zIndex: 12}}>
        {cfg.kicker && (
          <div style={{fontFamily: 'Consolas, monospace', fontSize: 24, fontWeight: 700, letterSpacing: 4, color: '#7CC4FA', marginBottom: 10}}>
            {cfg.kicker}
          </div>
        )}
        <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 70, color: '#FFFFFF', lineHeight: 1.12, letterSpacing: 1}}>
          {cfg.title}
        </div>
        {cfg.subtitle && (
          <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 600, fontSize: 30, color: 'rgba(220,236,252,0.82)', marginTop: 14}}>
            {cfg.subtitle}
          </div>
        )}
      </div>

      {/* 柱 1：原始蓝图 */}
      <div style={{position: 'absolute', left: 64, top: 586, right: 64, zIndex: 12}}>
        <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 14, width: barAreaW}}>
          <div style={{display: 'flex', alignItems: 'center', gap: 14}}>
            <span style={{fontFamily: 'NotoSC, sans-serif', fontSize: 34, fontWeight: 900, color: '#FFFFFF'}}>
              {cfg.baseBar.label}
            </span>
            {cfg.baseBar.subTag && (
              <span style={{fontFamily: 'NotoSC, sans-serif', fontSize: 22, fontWeight: 700, color: '#7CC4FA', border: '1.5px solid rgba(124,196,250,0.45)', padding: '2px 10px', borderRadius: 4}}>
                {cfg.baseBar.subTag}
              </span>
            )}
          </div>
          {labelAnchor === 'row' && (
            <span style={{fontFamily: 'Consolas, monospace', fontSize: 48, fontWeight: 900, color: '#7CC4FA'}}>
              {baseNum}{cfg.baseBar.unit}
            </span>
          )}
        </div>
        <div style={{position: 'relative', width: barAreaW, height: 104, backgroundColor: 'rgba(255,255,255,0.06)', borderRadius: 6, overflow: 'hidden'}}>
          <div style={{width: baseW, height: '100%', backgroundColor: baseColor, borderRadius: '0 4px 4px 0', boxShadow: '0 0 28px rgba(59,130,196,0.38)'}} />
        </div>
        {labelAnchor === 'bar' && (
          <div
            style={{
              position: 'absolute',
              left: 64 + baseW <= 880 ? baseW + 10 : baseW - 12,
              bottom: 0,
              height: 104,
              display: 'flex',
              alignItems: 'center',
              transform: `translateX(${64 + baseW <= 880 ? '0' : '-100%'})`,
              whiteSpace: 'nowrap',
              fontFamily: 'Consolas, monospace',
              fontSize: 40,
              fontWeight: 900,
              color: '#8FD0FF',
              textShadow: '0 2px 10px rgba(4,10,18,0.95)',
              zIndex: 13,
            }}
          >
            {baseNum}{cfg.baseBar.unit}
          </div>
        )}
      </div>

      {/* 柱 2：物业收费单 + 斜纹超额段 */}
      {frame >= compareAt && (
        <div style={{position: 'absolute', left: 64, top: 830, right: 64, zIndex: 12}}>
          <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 14, width: barAreaW}}>
            <div style={{display: 'flex', alignItems: 'center', gap: 14}}>
              <span style={{fontFamily: 'NotoSC, sans-serif', fontSize: 34, fontWeight: 900, color: '#FFFFFF'}}>
                {cfg.compareBar.label}
              </span>
              {cfg.compareBar.subTag && (
                <span style={{fontFamily: 'NotoSC, sans-serif', fontSize: 22, fontWeight: 700, color: '#FFE44D', border: '1.5px solid rgba(255,228,77,0.45)', padding: '2px 10px', borderRadius: 4}}>
                  {cfg.compareBar.subTag}
                </span>
              )}
            </div>
            {labelAnchor === 'row' && (
              <span style={{fontFamily: 'Consolas, monospace', fontSize: 48, fontWeight: 900, color: VOX_COLORS.highlightYellow}}>
                {compNum}{cfg.compareBar.unit}
              </span>
            )}
          </div>
          <div style={{position: 'relative', width: barAreaW, height: 104, backgroundColor: 'rgba(255,255,255,0.06)', borderRadius: 6, overflow: 'hidden'}}>
            <div style={{width: Math.min(compW, barAreaW * basePct), height: '100%', backgroundColor: compColor}} />
            {deltaW > 1 && (
              <svg
                width={deltaW}
                height={104}
                style={{position: 'absolute', left: deltaStartX - 64, top: 0, filter: 'drop-shadow(0 0 14px rgba(224,52,42,0.65))'}}
              >
                <rect width={deltaW} height={104} fill={`url(#${stripeId})`} />
              </svg>
            )}
          </div>
          {labelAnchor === 'bar' && (
            <div
              style={{
                position: 'absolute',
                left: 64 + compW <= 880 ? compW + 10 : compW - 12,
                bottom: 0,
                height: 104,
                display: 'flex',
                alignItems: 'center',
                transform: `translateX(${64 + compW <= 880 ? '0' : '-100%'})`,
                whiteSpace: 'nowrap',
                fontFamily: 'Consolas, monospace',
                fontSize: 40,
                fontWeight: 900,
                color: VOX_COLORS.highlightYellow,
                textShadow: '0 2px 10px rgba(4,10,18,0.95)',
                zIndex: 13,
              }}
            >
              {compNum}{cfg.compareBar.unit}
            </div>
          )}
        </div>
      )}

      {/* 超额 +6㎡ 突出标注签 */}
      {frame >= compareAt + 14 && (
        <div
          style={{
            position: 'absolute',
            left: Math.min(540, Math.max(260, baseEndX - 180)),
            top: 988,
            opacity: pDelta,
            transform: `translateY(${(1 - pDelta) * 20}px) rotate(-1.5deg)`,
            backgroundColor: deltaColor,
            color: '#FFFFFF',
            padding: '12px 26px',
            borderRadius: 6,
            boxShadow: '4px 6px 0 rgba(0,0,0,0.35), 0 14px 28px rgba(224,52,42,0.42)',
            fontFamily: 'NotoSC, sans-serif',
            fontWeight: 900,
            fontSize: 36,
            letterSpacing: 1.5,
            zIndex: 14,
          }}
        >
          ▲ {cfg.compareBar.deltaLabel}
        </div>
      )}

      {/* 结论纸条 */}
      {cfg.verdict && frame >= verdictAt && (
        <div
          style={{
            position: 'absolute',
            left: 64,
            right: 64,
            top: 1218,
            display: 'flex',
            justifyContent: 'center',
            opacity: pVerdict,
            transform: `translateY(${(1 - pVerdict) * 24}px)`,
            zIndex: 14,
          }}
        >
          <div
            style={{
              backgroundColor: '#F5EFE2',
              color: VOX_COLORS.ink,
              borderLeft: `10px solid ${deltaColor}`,
              padding: '20px 36px',
              borderRadius: '2px 8px 8px 2px',
              boxShadow: '5px 8px 0 rgba(0,0,0,0.28)',
              fontFamily: 'NotoSC, sans-serif',
              fontWeight: 900,
              fontSize: 38,
              letterSpacing: 1.5,
            }}
          >
            {cfg.verdict}
          </div>
        </div>
      )}

      {/* 底部字幕可读渐变 */}
      <div style={{position: 'absolute', left: 0, right: 0, bottom: 0, height: 480, background: 'linear-gradient(180deg, rgba(8,14,22,0) 0%, rgba(8,14,22,0.75) 100%)', pointerEvents: 'none', zIndex: 9}} />
      <GrainOverlay grainSrc={grain} opacity={0.06} blend="screen" />
    </AbsoluteFill>
  );
};

/** 模板 2：Vox 标志性全楼矩阵点亮 + 动态滚动账本 (unit_grid_reveal) */
const UnitGridRevealScene: React.FC<{shot: VoxShotSpec; grain?: string}> = ({shot, grain}) => {
  const frame = useCurrentFrame();
  const cfg = shot.unitGrid!;
  const totalUnits = cfg.rows * cfg.cols;
  const fillStart = cfg.fillStartAt ?? 6;
  const fillDur = cfg.fillDur ?? 34;
  const fillProg = clamp01((frame - fillStart) / Math.max(1, fillDur));
  const litCount = Math.round(totalUnits * fillProg);
  const gridId = `ugrid-${shot.id.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const activeColor = cfg.activeColor ?? VOX_COLORS.highlightYellow;
  const hotColor = cfg.hotColor ?? VOX_COLORS.vermilion;

  const isDense = cfg.cols > 8 || cfg.rows > 8;
  const gapPx = isDense ? 7 : 14;
  const rowGapPx = isDense ? 7 : 12;
  const cellW = Math.min(118, Math.floor((820 - (cfg.cols - 1) * gapPx) / cfg.cols));
  const cellH = Math.min(54, Math.floor((480 - (cfg.rows - 1) * rowGapPx) / cfg.rows));
  const gridW = cfg.cols * cellW + (cfg.cols - 1) * gapPx;
  const gridLeft = Math.round((1080 - gridW) / 2) + (cfg.floorPrefix ? 24 : 0);

  return (
    <AbsoluteFill style={{backgroundColor: '#12151C', overflow: 'hidden'}}>
      {/* 细腻暗格背景 */}
      <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{position: 'absolute', inset: 0}}>
        <defs>
          <pattern id={gridId} width="54" height="54" patternUnits="userSpaceOnUse">
            <path d="M 54 0 L 0 0 0 54" fill="none" stroke="rgba(255,255,255,0.045)" strokeWidth="1.5" />
          </pattern>
        </defs>
        <rect width="1080" height="1920" fill={`url(#${gridId})`} />
      </svg>

      {/* 顶部标题 + 动态户数计数器 */}
      <div style={{position: 'absolute', left: 64, right: 64, top: 170, display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', zIndex: 12}}>
        <div>
          {cfg.kicker && (
            <div style={{fontFamily: 'Consolas, monospace', fontSize: 23, fontWeight: 700, letterSpacing: 4, color: VOX_COLORS.highlightYellow, marginBottom: 8}}>
              {cfg.kicker}
            </div>
          )}
          <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 60, color: '#FFFFFF', lineHeight: 1.08}}>
            {cfg.title}
          </div>
        </div>
        <div style={{textAlign: 'right'}}>
          <div style={{fontFamily: 'Consolas, monospace', fontSize: 78, fontWeight: 900, color: litCount >= totalUnits ? hotColor : activeColor, lineHeight: 0.95}}>
            {litCount}
            <span style={{fontSize: 32, color: VOX_COLORS.creamSoft, marginLeft: 4}}>{cfg.unitLabel ?? '户'}</span>
          </div>
          <div style={{fontFamily: 'NotoSC, sans-serif', fontSize: 22, fontWeight: 700, color: 'rgba(245,239,226,0.68)', marginTop: 4}}>
            {cfg.counterSubLabel ?? '累计数量计数'}
          </div>
        </div>
      </div>

      {/* 建筑矩阵主体（8F..1F） */}
      <div
        style={{
          position: 'absolute',
          left: gridLeft - (cfg.floorPrefix ? 54 : 26),
          top: 344,
          padding: '26px 28px 26px 24px',
          backgroundColor: 'rgba(22,27,36,0.92)',
          border: '2px solid rgba(255,228,77,0.22)',
          borderTop: `8px solid ${hotColor}`,
          borderRadius: 10,
          boxShadow: '0 22px 50px rgba(0,0,0,0.52)',
          zIndex: 12,
        }}
      >
        <div style={{display: 'flex', flexDirection: 'column', gap: rowGapPx}}>
          {Array.from({length: cfg.rows}).map((_, rIdx) => {
            const floorNum = cfg.rows - rIdx;
            return (
              <div key={rIdx} style={{display: 'flex', alignItems: 'center', gap: gapPx}}>
                {cfg.floorPrefix && (
                  <span style={{width: 44, fontFamily: 'Consolas, monospace', fontSize: 20, fontWeight: 800, color: 'rgba(245,239,226,0.56)', textAlign: 'right', marginRight: 6}}>
                    {floorNum}{cfg.floorPrefix}
                  </span>
                )}
                <div style={{display: 'flex', gap: gapPx}}>
                  {Array.from({length: cfg.cols}).map((__, cIdx) => {
                    // 从 1F 往上波浪式点亮
                    const orderIdx = rIdx * cfg.cols + cIdx;
                    const waveIdx = (cfg.rows - 1 - rIdx) * cfg.cols + cIdx;
                    const lit = waveIdx < litCount;
                    const justLit = waveIdx >= litCount - 4 && waveIdx < litCount;
                    const turnHot = frame >= fillStart + fillDur + 12 && lit;
                    return (
                      <div
                        key={orderIdx}
                        style={{
                          width: cellW,
                          height: cellH,
                          borderRadius: isDense ? 4 : 5,
                          backgroundColor: turnHot ? hotColor : lit ? activeColor : '#252C3A',
                          border: lit ? '1.5px solid rgba(255,255,255,0.45)' : '1px solid rgba(255,255,255,0.08)',
                          boxShadow: justLit
                            ? `0 0 18px ${activeColor}`
                            : turnHot
                            ? `0 0 8px rgba(224,52,42,0.48)`
                            : 'none',
                          transform: `scale(${justLit ? 1.12 : 1.0})`,
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'center',
                        }}
                      >
                        {!isDense && (
                          <span style={{fontFamily: 'Consolas, monospace', fontSize: 16, fontWeight: 800, color: lit ? (turnHot ? '#FFFFFF' : '#141210') : 'rgba(255,255,255,0.22)'}}>
                            {floorNum}0{cIdx + 1}
                          </span>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* 3 拍式编辑滚动账本（严守 y < 1440） */}
      <div style={{position: 'absolute', left: 64, right: 64, top: 966, display: 'flex', flexDirection: 'column', gap: 18, zIndex: 14}}>
        {cfg.stages.map((st, idx) => {
          if (frame < st.at) return null;
          const p = easeOutCubic(progress(frame, st.at, 8));
          const isFinal = idx === cfg.stages.length - 1;
          let displayVal = st.value ?? '';
          if (st.odometerTo !== undefined) {
            const oP = easeOutCubic(progress(frame, st.at, st.odometerDur ?? 22));
            const cur = Math.round(interpolate(oP, [0, 1], [st.odometerFrom ?? 0, st.odometerTo]));
            displayVal = `${st.odometerPrefix ?? ''}${cur.toLocaleString('en-US')}${st.odometerSuffix ?? ''}`;
          }
          const accent = st.highlightColor ?? (isFinal ? hotColor : activeColor);
          const slam = 1.0;

          return (
            <div
              key={idx}
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                padding: isFinal ? '22px 30px' : '16px 26px',
                backgroundColor: isFinal ? '#F5EFE2' : 'rgba(255,255,255,0.06)',
                borderLeft: `10px solid ${accent}`,
                borderRadius: isFinal ? '4px 10px 10px 4px' : '0 8px 8px 0',
                boxShadow: isFinal ? '5px 8px 0 rgba(0,0,0,0.34), 0 18px 34px rgba(224,52,42,0.36)' : 'none',
                opacity: p,
                transform: `translateX(${(1 - p) * -32}px) scale(${slam})`,
              }}
            >
              <div>
                <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: isFinal ? 36 : 30, color: isFinal ? VOX_COLORS.ink : '#FFFFFF'}}>
                  {st.label}
                </div>
                {st.subText && (
                  <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 700, fontSize: 22, color: isFinal ? 'rgba(20,18,16,0.72)' : 'rgba(245,239,226,0.72)', marginTop: 2}}>
                    {st.subText}
                  </div>
                )}
              </div>
              <div style={{fontFamily: 'Consolas, monospace', fontWeight: 900, fontSize: isFinal ? 56 : 42, color: isFinal ? hotColor : accent, whiteSpace: 'nowrap'}}>
                {displayVal}
              </div>
            </div>
          );
        })}
      </div>

      <div style={{position: 'absolute', left: 0, right: 0, bottom: 0, height: 420, background: 'linear-gradient(180deg, rgba(12,14,18,0) 0%, rgba(12,14,18,0.72) 100%)', pointerEvents: 'none', zIndex: 9}} />
      <GrainOverlay grainSrc={grain} opacity={0.05} blend="screen" />
    </AbsoluteFill>
  );
};

/** 纸媒单据卡片渲染器（用于 evidence_desk） */
const EvidenceDeskCard: React.FC<{
  card: EvidenceCardSpec;
  x: number;
  y: number;
  w: number;
  slideFromX: number;
  isWarm: boolean;
  seed: string;
}> = ({card, x, y, w, slideFromX, isWarm, seed}) => {
  const frame = useCurrentFrame();
  const enterAt = card.enterAt ?? 4;
  if (frame < enterAt) return null;
  const p = easeOutCubic(progress(frame, enterAt, 10));
  const hlP = easeOutCubic(progress(frame, enterAt + 12, 14));

  return (
    <div
      style={{
        position: 'absolute',
        left: x,
        top: y,
        width: w,
        opacity: clamp01(p * 1.5),
        transform: `translateX(${(1 - p) * slideFromX}px) rotate(${card.rotate ?? -1.5}deg)`,
        zIndex: 12,
        pointerEvents: 'none',
      }}
    >
      {/* 卡片主体 */}
      <div
        style={{
          backgroundColor: isWarm ? '#FCF9F2' : '#F3EDE0',
          border: '2px solid rgba(20,18,16,0.16)',
          borderRadius: 6,
          padding: '22px 24px 26px',
          boxShadow: '6px 10px 0 rgba(0,0,0,0.18), 0 20px 38px rgba(0,0,0,0.28)',
          position: 'relative',
        }}
      >
        <WashiTape width={132} height={32} rotate={(card.rotate ?? 0) > 0 ? 10 : -9} color="rgba(232,216,178,0.82)" enterAt={enterAt + 8} stickDur={8} style={{top: -14, left: '50%', marginLeft: -66}} />
        {card.tag && (
          <div style={{fontFamily: 'Consolas, monospace', fontSize: 21, fontWeight: 900, color: VOX_COLORS.vermilion, letterSpacing: 2, marginBottom: 6}}>
            {card.tag}
          </div>
        )}
        <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 34, color: VOX_COLORS.ink, marginBottom: 14, lineHeight: 1.15}}>
          {card.title}
        </div>

        {/* 真实透明抠像道具 */}
        {card.propSrc && (
          <div style={{display: 'flex', justifyContent: 'center', alignItems: 'center', height: card.propMaxH ?? 310, marginBottom: 16}}>
            <Img
              src={staticFile(pfx(card.propSrc))}
              style={{
                maxWidth: '100%',
                maxHeight: '100%',
                objectFit: 'contain',
                filter: 'drop-shadow(4px 10px 14px rgba(0,0,0,0.28))',
              }}
            />
          </div>
        )}

        {/* 印刷单据内容 + 真实荧光笔刷扫 */}
        {card.doc && (
          <div style={{backgroundColor: '#EFE9D8', border: '1.5px dashed rgba(20,18,16,0.28)', borderRadius: 4, padding: '16px 18px', position: 'relative'}}>
            <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 25, color: '#2B3A55', borderBottom: '2px solid rgba(20,18,16,0.2)', paddingBottom: 8, marginBottom: 12}}>
              {card.doc.header}
            </div>
            <div style={{display: 'flex', flexDirection: 'column', gap: 10}}>
              {card.doc.lines.map((line, i) => {
                const isHl = card.doc!.highlightLineIndex === i;
                return (
                  <div key={i} style={{position: 'relative', display: 'inline-block', padding: '4px 6px'}}>
                    {isHl && (
                      <div
                        style={{
                          position: 'absolute',
                          left: -2,
                          top: 2,
                          bottom: 2,
                          width: `${hlP * 102}%`,
                          backgroundColor: card.doc!.highlightColor ?? VOX_COLORS.highlightYellow,
                          mixBlendMode: 'multiply',
                          borderRadius: 3,
                        }}
                      />
                    )}
                    <span style={{position: 'relative', fontFamily: 'NotoSC, sans-serif', fontWeight: isHl ? 900 : 700, fontSize: isHl ? 29 : 25, color: VOX_COLORS.ink, lineHeight: 1.25}}>
                      {line}
                    </span>
                  </div>
                );
              })}
            </div>
            {card.doc.stampText && frame >= enterAt + 18 && (
              <div
                style={{
                  position: 'absolute',
                  right: 12,
                  bottom: 10,
                  border: `4px solid ${VOX_COLORS.vermilion}`,
                  color: VOX_COLORS.vermilion,
                  padding: '2px 12px',
                  fontFamily: 'NotoSC, sans-serif',
                  fontWeight: 900,
                  fontSize: 24,
                  transform: 'rotate(-10deg)',
                  backgroundColor: 'rgba(252,249,242,0.85)',
                }}
              >
                {card.doc.stampText}
              </div>
            )}
          </div>
        )}

        {/* 底部荧光签 */}
        {card.highlightText && (
          <div style={{position: 'relative', display: 'inline-block', padding: '6px 14px', marginTop: 4}}>
            <div
              style={{
                position: 'absolute',
                inset: 0,
                width: `${hlP * 100}%`,
                backgroundColor: card.highlightColor ?? VOX_COLORS.highlightYellow,
                mixBlendMode: 'multiply',
                transform: 'skewX(-6deg)',
              }}
            />
            <span style={{position: 'relative', fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 28, color: VOX_COLORS.ink}}>
              {card.highlightText}
            </span>
          </div>
        )}
      </div>
    </div>
  );
};

/** 模板 3：Vox 纸媒档案桌双证比对 + 荧光笔实扫拆解 (evidence_desk) */
const EvidenceDeskScene: React.FC<{shot: VoxShotSpec; grain?: string}> = ({shot, grain}) => {
  const frame = useCurrentFrame();
  const cfg = shot.evidenceDesk!;
  const isWarm = (cfg.theme ?? 'warm') === 'warm';
  const bg = isWarm ? '#EDE5D4' : '#18202C';
  const fg = isWarm ? VOX_COLORS.ink : '#FFFFFF';
  const gridColor = isWarm ? 'rgba(20,18,16,0.065)' : 'rgba(255,255,255,0.06)';
  const deskId = `desk-${shot.id.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const arrowAt = cfg.arrowAt ?? 26;
  const verdictAt = cfg.verdictAt ?? Math.max(36, Math.round(shot.dur * 0.56));
  const vp = easeOutCubic(progress(frame, verdictAt, 10));

  return (
    <AbsoluteFill style={{backgroundColor: bg, overflow: 'hidden'}}>
      {/* 报刊/档案桌细格 */}
      <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{position: 'absolute', inset: 0}}>
        <defs>
          <pattern id={deskId} width="44" height="44" patternUnits="userSpaceOnUse">
            <path d="M 44 0 L 0 0 0 44" fill="none" stroke={gridColor} strokeWidth="1.5" />
          </pattern>
        </defs>
        <rect width="1080" height="1920" fill={`url(#${deskId})`} />
      </svg>

      {/* 标题区 */}
      <div style={{position: 'absolute', left: 60, right: 60, top: 158, zIndex: 12}}>
        {cfg.kicker && (
          <div style={{fontFamily: 'Consolas, monospace', fontSize: 24, fontWeight: 900, letterSpacing: 4, color: VOX_COLORS.vermilion, marginBottom: 8}}>
            {cfg.kicker}
          </div>
        )}
        <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 64, color: fg, lineHeight: 1.12}}>
          {cfg.title}
        </div>
      </div>

      {/* 双证卡片（左右错落布局，严守 y < 1420） */}
      <EvidenceDeskCard card={cfg.left} x={52} y={366} w={456} slideFromX={-180} isWarm={isWarm} seed={`dl-${shot.id}`} />
      <EvidenceDeskCard card={cfg.right} x={572} y={474} w={456} slideFromX={180} isWarm={isWarm} seed={`dr-${shot.id}`} />

      {/* 手绘朱红连线箭头 */}
      {frame >= arrowAt && (
        <HandDrawnSvg
          kind="arrow"
          x={448}
          y={530}
          w={190}
          h={150}
          enterAt={arrowAt}
          drawDur={12}
          color={VOX_COLORS.vermilion}
          strokeWidth={11}
          rotate={18}
          zIndex={15}
        />
      )}

      {/* 结论签 */}
      {cfg.verdict && frame >= verdictAt && (
        <div
          style={{
            position: 'absolute',
            left: 60,
            right: 60,
            top: 1180,
            display: 'flex',
            justifyContent: 'center',
            opacity: vp,
            transform: `translateY(${(1 - vp) * 26}px) rotate(-0.8deg)`,
            zIndex: 16,
          }}
        >
          <div
            style={{
              backgroundColor: cfg.verdictColor ?? VOX_COLORS.vermilion,
              color: '#FFFFFF',
              padding: '18px 36px',
              borderRadius: 6,
              boxShadow: '5px 8px 0 rgba(0,0,0,0.28)',
              fontFamily: 'NotoSC, sans-serif',
              fontWeight: 900,
              fontSize: 40,
              letterSpacing: 1.5,
              textAlign: 'center',
            }}
          >
            {cfg.verdict}
          </div>
        </div>
      )}

      {/* 底部深暗护眼渐晕，确保白字字幕高对比 */}
      <div style={{position: 'absolute', left: 0, right: 0, bottom: 0, height: 520, background: 'linear-gradient(180deg, rgba(12,12,14,0) 0%, rgba(12,12,14,0.68) 60%, rgba(12,12,14,0.86) 100%)', pointerEvents: 'none', zIndex: 9}} />
      <GrainOverlay grainSrc={grain} opacity={isWarm ? 0.08 : 0.055} blend={isWarm ? 'multiply' : 'screen'} />
    </AbsoluteFill>
  );
};

/** 模板 4：Vox 高冲击力大字排版定格转场卡 (kinetic_stat_punch) */
const KineticStatPunchScene: React.FC<{shot: VoxShotSpec; grain?: string}> = ({shot, grain}) => {
  const frame = useCurrentFrame();
  const cfg = shot.kineticPunch!;
  const theme = cfg.theme ?? 'ink';
  const bg = theme === 'warm' ? '#F3EDE0' : theme === 'crimson' ? '#B9241D' : '#111318';
  const fg = theme === 'warm' ? VOX_COLORS.ink : '#FFFFFF';
  const accent = cfg.accentColor ?? (theme === 'crimson' ? VOX_COLORS.highlightYellow : VOX_COLORS.vermilion);
  const hlColor = theme === 'crimson' ? '#141210' : VOX_COLORS.highlightYellow;
  const hlText = theme === 'crimson' ? VOX_COLORS.highlightYellow : VOX_COLORS.ink;

  const pEnter = easeOutCubic(progress(frame, 0, 6));
  const slam = interpolate(pEnter, [0, 1], [0.97, 1.0]);
  const pSub = easeOutCubic(progress(frame, 8, 12));
  const drift = interpolate(frame, [0, Math.max(1, shot.dur)], [0, -10]);

  return (
    <AbsoluteFill style={{backgroundColor: bg, overflow: 'hidden'}}>
      {/* 几何装饰斜线与细网格 */}
      <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{position: 'absolute', inset: 0, opacity: theme === 'warm' ? 0.08 : 0.09}}>
        <line x1="0" y1="360" x2="1080" y2="220" stroke={fg} strokeWidth="3" />
        <line x1="0" y1="1380" x2="1080" y2="1240" stroke={fg} strokeWidth="3" />
        <rect x="64" y="340" width="952" height="900" fill="none" stroke={fg} strokeWidth="2" strokeDasharray="10 14" />
      </svg>

      <div
        style={{
          position: 'absolute',
          left: 64,
          right: 64,
          top: 520,
          textAlign: 'center',
          opacity: pEnter,
          transform: `translateY(${drift}px) scale(${slam})`,
          zIndex: 12,
        }}
      >
        {cfg.kicker && (
          <div
            style={{
              display: 'inline-block',
              fontFamily: 'Consolas, monospace',
              fontWeight: 900,
              fontSize: 28,
              letterSpacing: 6,
              color: theme === 'crimson' ? '#FFFFFF' : accent,
              borderTop: `3px solid ${accent}`,
              borderBottom: `3px solid ${accent}`,
              padding: '8px 26px',
              marginBottom: 42,
            }}
          >
            {cfg.kicker}
          </div>
        )}
        <div style={{overflow: 'hidden', paddingBottom: 8}}>
          <div
            style={{
              fontFamily: 'NotoSC, sans-serif',
              fontWeight: 900,
              fontSize: cfg.headlineSize ?? 116,
              lineHeight: 1.14,
              color: cfg.headlineColor ?? fg,
              letterSpacing: 2,
              textShadow: theme === 'warm' ? 'none' : '0 10px 30px rgba(0,0,0,0.45)',
              transform: `translateY(${(1 - easeOutCubic(progress(frame, 0, 12))) * 108}%)`,
            }}
          >
            {cfg.headline}
          </div>
        </div>
        {cfg.subline && (
          <div style={{marginTop: 48, display: 'flex', justifyContent: 'center'}}>
            {(cfg.sublineStyle ?? 'highlight') === 'highlight' ? (
              <div style={{position: 'relative', display: 'inline-block', padding: '14px 36px', transform: 'rotate(-1.2deg)'}}>
                <div
                  style={{
                    position: 'absolute',
                    left: 0,
                    top: 0,
                    bottom: 0,
                    width: `${pSub * 100}%`,
                    backgroundColor: hlColor,
                    transform: 'skewX(-6deg)',
                    boxShadow: '5px 7px 0 rgba(0,0,0,0.28)',
                  }}
                />
                <span style={{position: 'relative', fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 54, color: hlText, letterSpacing: 2}}>
                  {cfg.subline}
                </span>
              </div>
            ) : (cfg.sublineStyle ?? 'highlight') === 'underline' ? (
              <div style={{position: 'relative', display: 'inline-block', paddingBottom: 14}}>
                <span style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 54, color: fg, letterSpacing: 2}}>
                  {cfg.subline}
                </span>
                <div style={{position: 'absolute', left: 0, bottom: 0, height: 10, width: `${pSub * 100}%`, backgroundColor: accent, borderRadius: 4}} />
              </div>
            ) : (
              <span style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 800, fontSize: 44, color: fg, opacity: pSub}}>
                {cfg.subline}
              </span>
            )}
          </div>
        )}
      </div>

      {theme === 'warm' && (
        <div style={{position: 'absolute', left: 0, right: 0, bottom: 0, height: 480, background: 'linear-gradient(180deg, rgba(16,14,12,0) 0%, rgba(16,14,12,0.72) 100%)', pointerEvents: 'none', zIndex: 9}} />
      )}
      <GrainOverlay grainSrc={grain} opacity={theme === 'warm' ? 0.08 : 0.06} blend={theme === 'warm' ? 'multiply' : 'screen'} />
    </AbsoluteFill>
  );
};

/** 模板 5（v4.0）：Vox 剪贴簿多卡总览结尾 (scrapbook_ending) */
const ScrapbookEndingScene: React.FC<{shot: VoxShotSpec; grain?: string}> = ({shot, grain}) => {
  const frame = useCurrentFrame();
  const cfg = shot.scrapbook!;
  const isWarm = (cfg.theme ?? 'warm') === 'warm';
  const bg = isWarm ? '#EFE7D6' : '#14171E';
  const fg = isWarm ? VOX_COLORS.ink : '#FFFFFF';
  const accent = cfg.accentColor ?? VOX_COLORS.vermilion;
  const gridId = `sbgrid-${shot.id.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const cards = cfg.cards.slice(0, 4);
  const slots = [
    {x: 68, y: 386, w: 438, h: 416, rot: -4.8, enterAt: 2},
    {x: 564, y: 406, w: 448, h: 416, rot: 4.2, enterAt: 9},
    {x: 84, y: 846, w: 432, h: 404, rot: 3.4, enterAt: 16},
    {x: 568, y: 862, w: 434, h: 404, rot: -4.0, enterAt: 23},
  ];
  const titleP = easeOutCubic(progress(frame, 18, 12));
  const headEnterP = easeOutCubic(progress(frame, 0, 12));

  return (
    <AbsoluteFill style={{backgroundColor: bg, overflow: 'hidden'}}>
      <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{position: 'absolute', inset: 0}}>
        <defs>
          <pattern id={gridId} width="46" height="46" patternUnits="userSpaceOnUse">
            <path d="M 46 0 L 0 0 0 46" fill="none" stroke={isWarm ? 'rgba(20,18,16,0.07)' : 'rgba(255,255,255,0.06)'} strokeWidth="1.5" />
          </pattern>
        </defs>
        <rect width="1080" height="1920" fill={`url(#${gridId})`} />
      </svg>
      <StarburstRays cx={540} cy={810} radius={1300} rays={24} color={isWarm ? '#D99E2B' : '#FFE44D'} opacity={isWarm ? 0.10 : 0.11} speedDegPerSec={2.5} zIndex={2} />

      {/* 顶部标题区（Masked Rise-In 遮罩上升入场） */}
      <div style={{position: 'absolute', left: 56, right: 56, top: 158, textAlign: 'center', zIndex: 12}}>
        {cfg.kicker && (
          <div style={{display: 'inline-block', fontFamily: 'Consolas, monospace', fontWeight: 900, fontSize: 22, letterSpacing: 5, color: accent, borderBottom: `3px solid ${accent}`, paddingBottom: 6, marginBottom: 14, opacity: headEnterP, transform: `translateY(${(1 - headEnterP) * 14}px)`}}>
            {cfg.kicker}
          </div>
        )}
        <div style={{overflow: 'hidden'}}>
          <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 72, color: fg, lineHeight: 1.12, letterSpacing: 2, transform: `translateY(${(1 - headEnterP) * 105}%)`}}>
            {cfg.title}
          </div>
        </div>
      </div>

      {/* 4 张倾斜剪贴簿卡片从中央平滑扇出落位 + 胶带粘贴动画 */}
      {cards.map((card, i) => {
        const slot = slots[i];
        if (!slot || frame < slot.enterAt) return null;
        const p = easeOutCubic(progress(frame, slot.enterAt, 14));
        const originX = 540 - slot.w / 2;
        const originY = 760 - slot.h / 2;
        const curX = interpolate(p, [0, 1], [originX, slot.x]);
        const curY = interpolate(p, [0, 1], [originY, slot.y]);
        const curRot = interpolate(p, [0, 1], [i % 2 === 0 ? -1.5 : 1.5, slot.rot]);
        const sc = interpolate(p, [0, 1], [0.72, 1.0]);
        return (
          <div
            key={i}
            style={{
              position: 'absolute',
              left: curX,
              top: curY,
              width: slot.w,
              height: slot.h,
              padding: '12px 12px 40px',
              backgroundColor: '#FCF9F2',
              borderRadius: 4,
              boxShadow: '6px 10px 0 rgba(0,0,0,0.20), 0 18px 34px rgba(0,0,0,0.32)',
              opacity: clamp01(p * 1.5),
              transform: `rotate(${curRot}deg) scale(${sc})`,
              zIndex: 10 + i,
            }}
          >
            <WashiTape width={116} height={28} rotate={i % 2 === 0 ? -12 : 11} color="rgba(232,216,178,0.86)" enterAt={slot.enterAt + 11} stickDur={8} style={{top: -12, left: '50%', marginLeft: -58}} />
            <div style={{width: '100%', height: '100%', overflow: 'hidden', borderRadius: 2, backgroundColor: '#1E2025'}}>
              <Img src={staticFile(pfx(card.src))} style={{width: '100%', height: '100%', objectFit: 'cover'}} />
            </div>
            {card.label && (
              <div style={{position: 'absolute', left: 12, right: 12, bottom: 7, textAlign: 'center', fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 22, color: VOX_COLORS.ink, letterSpacing: 1}}>
                {card.label}
              </div>
            )}
          </div>
        );
      })}

      {/* 居中结语横幅（严守 y < 1450 不撞字幕） */}
      {cfg.subtitle && frame >= 18 && (
        <div
          style={{
            position: 'absolute',
            left: 56,
            right: 56,
            top: 1296,
            display: 'flex',
            justifyContent: 'center',
            opacity: titleP,
            transform: `translateY(${(1 - titleP) * 20}px) rotate(-0.8deg)`,
            zIndex: 18,
          }}
        >
          <div style={{backgroundColor: accent, color: '#FFFFFF', padding: '14px 36px', borderRadius: 6, boxShadow: '5px 8px 0 rgba(0,0,0,0.32)', fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 38, letterSpacing: 2}}>
            {cfg.subtitle}
          </div>
        </div>
      )}

      <div style={{position: 'absolute', left: 0, right: 0, bottom: 0, height: 480, background: 'linear-gradient(180deg, rgba(14,12,10,0) 0%, rgba(14,12,10,0.78) 100%)', pointerEvents: 'none', zIndex: 9}} />
      <GrainOverlay grainSrc={grain} opacity={isWarm ? 0.08 : 0.06} blend={isWarm ? 'multiply' : 'screen'} />
    </AbsoluteFill>
  );
};

/** 模板 6（v4.5）：机制原理 3 秒演示动画 (mechanism_demo) */
const MechanismDemoScene: React.FC<{shot: VoxShotSpec; grain?: string}> = ({shot, grain}) => {
  const frame = useCurrentFrame();
  const cfg = shot.mechanism!;
  const gridId = `mechgrid-${shot.id.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  let activeStepIdx = -1;
  for (let i = 0; i < cfg.steps.length; i++) {
    if (frame >= cfg.steps[i].at) activeStepIdx = i;
  }
  const activeStep = activeStepIdx >= 0 ? cfg.steps[activeStepIdx] : null;
  const displayValue = activeStep ? activeStep.displayValue : cfg.initialDisplay;
  const isAlert = Boolean(activeStep?.displayAlert);
  const verdictAt = cfg.verdictAt ?? (cfg.steps.length ? cfg.steps[cfg.steps.length - 1].at + 12 : 45);
  const vp = easeOutCubic(progress(frame, verdictAt, 10));

  return (
    <AbsoluteFill style={{backgroundColor: '#101824', overflow: 'hidden'}}>
      <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{position: 'absolute', inset: 0}}>
        <defs>
          <pattern id={gridId} width="48" height="48" patternUnits="userSpaceOnUse">
            <path d="M 48 0 L 0 0 0 48" fill="none" stroke="rgba(124,196,250,0.09)" strokeWidth="1.5" />
          </pattern>
        </defs>
        <rect width="1080" height="1920" fill={`url(#${gridId})`} />
      </svg>

      {/* 顶部标题 */}
      <div style={{position: 'absolute', left: 64, right: 64, top: 162, zIndex: 12}}>
        {cfg.kicker && (
          <div style={{fontFamily: 'Consolas, monospace', fontSize: 23, fontWeight: 900, letterSpacing: 4, color: '#FFE44D', marginBottom: 8}}>
            {cfg.kicker}
          </div>
        )}
        <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 64, color: '#FFFFFF', lineHeight: 1.1}}>
          {cfg.title}
        </div>
        {cfg.subtitle && (
          <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 600, fontSize: 28, color: 'rgba(220,236,252,0.8)', marginTop: 10}}>
            {cfg.subtitle}
          </div>
        )}
      </div>

      {/* 按键步骤进度条 */}
      <div style={{position: 'absolute', left: 64, right: 64, top: 382, display: 'flex', gap: 16, zIndex: 12}}>
        {cfg.steps.map((st, idx) => {
          const hit = frame >= st.at;
          const p = hit ? easeOutBack(progress(frame, st.at, 8)) : 0;
          return (
            <div
              key={idx}
              style={{
                flex: 1,
                padding: '14px 16px',
                borderRadius: 8,
                backgroundColor: hit ? (st.displayAlert ? '#E0342A' : '#FFE44D') : 'rgba(255,255,255,0.08)',
                border: hit ? '2px solid rgba(255,255,255,0.65)' : '1.5px solid rgba(255,255,255,0.14)',
                color: hit ? (st.displayAlert ? '#FFFFFF' : '#141210') : 'rgba(255,255,255,0.45)',
                textAlign: 'center',
                transform: `scale(${hit ? interpolate(p, [0, 1], [1.14, 1.0]) : 1})`,
              }}
            >
              <div style={{fontFamily: 'Consolas, monospace', fontWeight: 900, fontSize: 26}}>
                {idx + 1}. {cfg.keypadLabels[st.keyIndex] ?? ''}
              </div>
              {st.stepLabel && (
                <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 800, fontSize: 20, marginTop: 4}}>
                  {st.stepLabel}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {/* 电子秤操作面板主体 */}
      <div
        style={{
          position: 'absolute',
          left: 88,
          right: 88,
          top: 506,
          padding: '34px 36px 40px',
          backgroundColor: '#E8E3D5',
          border: '6px solid #234B7A',
          borderRadius: 22,
          boxShadow: '0 26px 56px rgba(0,0,0,0.52), inset 0 3px 0 rgba(255,255,255,0.7)',
          zIndex: 12,
        }}
      >
        {/* 顶部 LED 屏幕 */}
        <div
          style={{
            backgroundColor: '#1B0707',
            border: '6px solid #2A2E35',
            borderRadius: 12,
            padding: '24px 30px',
            marginBottom: 32,
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            boxShadow: isAlert ? '0 0 34px rgba(224,52,42,0.58)' : 'inset 0 4px 12px rgba(0,0,0,0.7)',
          }}
        >
          <div>
            <div style={{fontFamily: 'NotoSC, sans-serif', fontSize: 22, fontWeight: 700, color: 'rgba(255,190,180,0.75)'}}>
              {cfg.displayLabel ?? '电子秤实时显示'}
            </div>
            {activeStep?.badgeText && (
              <div
                style={{
                  marginTop: 8,
                  display: 'inline-block',
                  padding: '4px 14px',
                  borderRadius: 4,
                  backgroundColor: isAlert ? '#E0342A' : '#FFE44D',
                  color: isAlert ? '#FFFFFF' : '#141210',
                  fontFamily: 'NotoSC, sans-serif',
                  fontWeight: 900,
                  fontSize: 22,
                }}
              >
                {activeStep.badgeText}
              </div>
            )}
          </div>
          <div
            style={{
              fontFamily: 'Consolas, "Courier New", monospace',
              fontSize: 96,
              fontWeight: 900,
              color: isAlert ? '#FF453A' : '#FF8A65',
              lineHeight: 1.0,
              letterSpacing: 2,
              textShadow: isAlert ? '0 0 24px rgba(255,59,48,0.85)' : '0 0 12px rgba(255,138,101,0.45)',
            }}
          >
            {displayValue}
          </div>
        </div>

        {/* 4x3 电子秤按键矩阵 */}
        <div style={{display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 16}}>
          {cfg.keypadLabels.slice(0, 12).map((lbl, idx) => {
            const matchStep = cfg.steps.find((st) => st.keyIndex === idx);
            const pressedNow = activeStep && activeStep.keyIndex === idx && frame - activeStep.at < 14;
            const wasPressed = matchStep && frame >= matchStep.at;
            const pulseR = pressedNow ? interpolate(frame - activeStep!.at, [0, 14], [1.0, 1.38]) : 1.0;
            const isAction = idx === 3 || idx === 7 || idx === 11;
            return (
              <div key={idx} style={{position: 'relative'}}>
                {pressedNow && (
                  <div
                    style={{
                      position: 'absolute',
                      inset: -6,
                      borderRadius: 14,
                      border: '5px solid #FFE44D',
                      transform: `scale(${pulseR})`,
                      opacity: interpolate(frame - activeStep!.at, [0, 14], [0.95, 0]),
                      pointerEvents: 'none',
                    }}
                  />
                )}
                <div
                  style={{
                    height: 86,
                    borderRadius: 12,
                    backgroundColor: pressedNow
                      ? '#E0342A'
                      : wasPressed
                      ? '#FFE44D'
                      : isAction
                      ? '#234B7A'
                      : '#FFFFFF',
                    border: pressedNow ? '3px solid #FFFFFF' : '2px solid rgba(20,18,16,0.18)',
                    boxShadow: pressedNow ? '0 2px 0 rgba(0,0,0,0.35)' : '0 7px 0 rgba(20,18,16,0.22)',
                    transform: pressedNow ? 'translateY(5px)' : 'translateY(0)',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    fontFamily: 'NotoSC, Consolas, sans-serif',
                    fontWeight: 900,
                    fontSize: lbl.length > 2 ? 26 : 34,
                    color: pressedNow ? '#FFFFFF' : wasPressed ? '#141210' : isAction ? '#FFFFFF' : '#1E2430',
                  }}
                >
                  {lbl}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* 底部警示结论条（严守 y < 1440） */}
      {cfg.verdict && frame >= verdictAt && (
        <div
          style={{
            position: 'absolute',
            left: 64,
            right: 64,
            top: 1218,
            display: 'flex',
            justifyContent: 'center',
            opacity: vp,
            transform: `translateY(${(1 - vp) * 24}px) rotate(-0.8deg)`,
            zIndex: 15,
          }}
        >
          <div
            style={{
              backgroundColor: '#E0342A',
              color: '#FFFFFF',
              padding: '18px 36px',
              borderRadius: 6,
              boxShadow: '5px 8px 0 rgba(0,0,0,0.34)',
              fontFamily: 'NotoSC, sans-serif',
              fontWeight: 900,
              fontSize: 38,
              letterSpacing: 1.5,
            }}
          >
            {cfg.verdict}
          </div>
        </div>
      )}

      <div style={{position: 'absolute', left: 0, right: 0, bottom: 0, height: 420, background: 'linear-gradient(180deg, rgba(10,14,22,0) 0%, rgba(10,14,22,0.72) 100%)', pointerEvents: 'none', zIndex: 9}} />
      <GrainOverlay grainSrc={grain} opacity={0.055} blend="screen" />
    </AbsoluteFill>
  );
};

/** 模板 7（v4.5）：Vox 招牌时间轴/追踪路线连线图 (timeline_route) */
const TimelineRouteScene: React.FC<{shot: VoxShotSpec; grain?: string}> = ({shot, grain}) => {
  const frame = useCurrentFrame();
  const cfg = shot.timeline!;
  const isWarm = (cfg.theme ?? 'warm') === 'warm';
  const bg = isWarm ? '#EFE7D6' : '#131720';
  const fg = isWarm ? VOX_COLORS.ink : '#FFFFFF';
  const lineProg = easeOutCubic(progress(frame, 4, Math.max(24, shot.dur * 0.65)));
  const count = cfg.nodes.length;
  const startY = 390;
  const stepY = count > 1 ? Math.min(220, Math.floor(760 / (count - 1))) : 0;

  return (
    <AbsoluteFill style={{backgroundColor: bg, overflow: 'hidden'}}>
      <div style={{position: 'absolute', left: 64, right: 64, top: 158, zIndex: 12}}>
        {cfg.kicker && (
          <div style={{fontFamily: 'Consolas, monospace', fontSize: 23, fontWeight: 900, letterSpacing: 4, color: VOX_COLORS.vermilion, marginBottom: 8}}>
            {cfg.kicker}
          </div>
        )}
        <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 64, color: fg, lineHeight: 1.1}}>
          {cfg.title}
        </div>
      </div>

      <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{position: 'absolute', inset: 0, zIndex: 11}}>
        <line
          x1={126}
          y1={startY}
          x2={126}
          y2={startY + stepY * Math.max(0, count - 1) * lineProg}
          stroke={VOX_COLORS.vermilion}
          strokeWidth={8}
          strokeLinecap="round"
        />
      </svg>

      {cfg.nodes.map((node, idx) => {
        if (frame < node.at) return null;
        const p = easeOutCubic(progress(frame, node.at, 10));
        const y = startY + idx * stepY;
        const ac = node.accentColor ?? VOX_COLORS.vermilion;
        return (
          <div key={idx} style={{position: 'absolute', left: 106, right: 64, top: y - 34, display: 'flex', alignItems: 'center', gap: 36, zIndex: 13}}>
            <div
              style={{
                width: 40,
                height: 40,
                borderRadius: 20,
                backgroundColor: ac,
                border: '6px solid #FCF9F2',
                boxShadow: '0 4px 12px rgba(0,0,0,0.3)',
                transform: `scale(${interpolate(easeOutBack(p), [0, 1], [0.4, 1])})`,
                flexShrink: 0,
              }}
            />
            <div
              style={{
                flex: 1,
                backgroundColor: '#FCF9F2',
                borderLeft: `10px solid ${ac}`,
                padding: '16px 26px',
                borderRadius: '2px 8px 8px 2px',
                boxShadow: '5px 8px 0 rgba(0,0,0,0.18)',
                opacity: p,
                transform: `translateX(${(1 - p) * 32}px)`,
              }}
            >
              <div style={{fontFamily: 'Consolas, monospace', fontWeight: 900, fontSize: 22, color: ac, letterSpacing: 2}}>
                {node.tag}
              </div>
              <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: 34, color: VOX_COLORS.ink, marginTop: 2}}>
                {node.title}
              </div>
              {node.detail && (
                <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 600, fontSize: 24, color: 'rgba(20,18,16,0.72)', marginTop: 4}}>
                  {node.detail}
                </div>
              )}
            </div>
          </div>
        );
      })}

      <div style={{position: 'absolute', left: 0, right: 0, bottom: 0, height: 480, background: 'linear-gradient(180deg, rgba(14,12,10,0) 0%, rgba(14,12,10,0.78) 100%)', pointerEvents: 'none', zIndex: 9}} />
      <GrainOverlay grainSrc={grain} opacity={isWarm ? 0.08 : 0.055} blend={isWarm ? 'multiply' : 'screen'} />
    </AbsoluteFill>
  );
};

const renderTransition = (shot: VoxShotSpec) => {
  if (shot.transition === 'whip_left') return <WhipTransition direction="left" durationInFrames={6} />;
  if (shot.transition === 'whip_up') return <WhipTransition direction="up" durationInFrames={6} />;
  if (shot.transition === 'paper_slide') return <PaperSlideTransition durationInFrames={8} />;
  if (shot.transition === 'tear' || shot.tearWipe) return <TearWipeTransition color="#111216" durationInFrames={8} />;
  if (shot.transition === 'flash' || shot.flash) return <FlashCut durationFrames={2} opacity={0.2} />;
  return null;
};

const warnedMatchCuts = new Set<string>();
const warnedLayerMotion = new Set<string>();
const warnedTilt3d = new Set<string>();
const warnedRackFocus = new Set<string>();
const RACK_FOCUS_UNSUPPORTED_KINDS = [
  'bar_compare',
  'unit_grid_reveal',
  'evidence_desk',
  'kinetic_stat_punch',
  'scrapbook_ending',
  'mechanism_demo',
  'timeline_route',
];

const ShotRenderer: React.FC<{
  shot: VoxShotSpec;
  index: number;
  total: number;
  spec: VoxStorySpec;
  chrome: ResolvedVoxChrome;
}> = ({shot, index, total, spec, chrome}) => {
  const frame = useCurrentFrame();
  const grain = spec.grain ? pfx(spec.grain) : undefined;
  const accent = shot.accentColor ?? VOX_COLORS.highlightYellow;
  const mc = shot.matchCut;
  if (mc) {
    const prev = spec.shots
      .filter((s) => s.matchCut && s.matchCut.matchId === mc.matchId && s.from < shot.from)
      .sort((a, b) => b.from - a.from)[0];
    if (prev && prev.matchCut) {
      const a = prev.matchCut.rect.join(',');
      const b = mc.rect.join(',');
      const key = `${shot.id}:${prev.id}`;
      if (a !== b && !warnedMatchCuts.has(key)) {
        warnedMatchCuts.add(key);
        console.warn(`[vox] matchCut "${mc.matchId}": ${prev.id} rect=[${a}] vs ${shot.id} rect=[${b}] — rects should match for a continuous cut`);
      }
    }
  }
  if (
    shot.layerMotion &&
    shot.kind !== 'hook_25d' &&
    shot.kind !== 'depth_title' &&
    !warnedLayerMotion.has(shot.id)
  ) {
    warnedLayerMotion.add(shot.id);
    console.warn(`[vox] layerMotion on shot "${shot.id}" (kind=${shot.kind}) is ignored — only hook_25d / depth_title support layer motion`);
  }
  if (
    shot.tilt3d &&
    shot.kind !== 'hook_25d' &&
    shot.kind !== 'depth_title' &&
    !warnedTilt3d.has(shot.id)
  ) {
    warnedTilt3d.add(shot.id);
    console.warn(`[vox] tilt3d on shot "${shot.id}" (kind=${shot.kind}) is ignored — only hook_25d / depth_title support layer tilt`);
  }
  if (
    shot.rackFocus &&
    RACK_FOCUS_UNSUPPORTED_KINDS.includes(shot.kind) &&
    !warnedRackFocus.has(shot.id)
  ) {
    warnedRackFocus.add(shot.id);
    console.warn(`[vox] rackFocus on shot "${shot.id}" (kind=${shot.kind}) is ignored — dedicated scene kinds render their own stack; use full_callout / spotlight_pan / ruler_measure / formula_breakdown / closure_seal / hook_25d / depth_title`);
  }
  const isWarmDesk =
    (shot.kind === 'evidence_desk' && (shot.evidenceDesk?.theme ?? 'warm') === 'warm') ||
    (shot.kind === 'kinetic_stat_punch' && shot.kineticPunch?.theme === 'warm') ||
    (shot.kind === 'scrapbook_ending' && (shot.scrapbook?.theme ?? 'warm') === 'warm') ||
    (shot.kind === 'timeline_route' && (shot.timeline?.theme ?? 'warm') === 'warm');

  const commonFront = (
    <>
      {renderTransition(shot)}
      {shot.wipe && <PaperMaskWipe {...shot.wipe} />}
      {shot.peel && (
        <VoxPeelReveal {...shot.peel} underSrc={shot.peel.underSrc ? pfx(shot.peel.underSrc) : undefined} />
      )}
      {mc && <MatchCutObject spec={{...mc, src: pfx(mc.src) as string}} />}
      {shot.props && <VoxPropLayer items={shot.props.map((it) => ({...it, src: pfx(it.src) as string}))} />}
      {shot.flip && (
        <VoxFlipCard {...shot.flip} frontSrc={pfx(shot.flip.frontSrc) as string} backSrc={pfx(shot.flip.backSrc) as string} />
      )}
      {chrome.header && (
        <EditorialHeader
          label={shot.headerLabel}
          index={index + 1}
          total={total}
          theme={isWarmDesk ? 'warm' : 'dark'}
          accentColor={accent}
          showBadge={chrome.badge === 'inline'}
          shotProgress={frame / Math.max(1, shot.dur)}
        />
      )}
      {shot.calloutBox && (
        <HandDrawnSvg
          kind={shot.calloutBox.kind}
          x={shot.calloutBox.x}
          y={shot.calloutBox.y}
          w={shot.calloutBox.w}
          h={shot.calloutBox.h}
          enterAt={shot.calloutBox.enterAt ?? 8}
          drawDur={shot.calloutBox.drawDur ?? 14}
          color={shot.calloutBox.color ?? VOX_COLORS.vermilion}
          strokeWidth={shot.calloutBox.strokeWidth ?? 10}
          rotate={shot.calloutBox.rotate ?? 0}
          flipX={shot.calloutBox.flipX ?? false}
        />
      )}
      {shot.extraCallouts?.map((co, ci) => (
        <HandDrawnSvg
          key={`eco-${ci}`}
          kind={co.kind}
          x={co.x}
          y={co.y}
          w={co.w}
          h={co.h}
          enterAt={co.enterAt ?? 18 + ci * 12}
          drawDur={co.drawDur ?? 14}
          color={co.color ?? VOX_COLORS.highlightYellow}
          strokeWidth={co.strokeWidth ?? 9}
          rotate={co.rotate ?? 0}
          flipX={co.flipX ?? false}
        />
      ))}
      {shot.badge && (
        <EvidenceCalloutBadge
          indexTag={shot.badge.indexTag}
          label={shot.badge.label}
          subText={shot.badge.subText}
          x={shot.badge.x}
          y={shot.badge.y}
          enterAt={shot.badge.enterAt ?? 6}
          accentColor={shot.badge.accentColor ?? accent}
          variant={shot.badge.variant ?? 'dark_glass'}
        />
      )}
      {shot.highlighter && (
        <HighlighterSwipe
          text={shot.highlighter.text}
          x={shot.highlighter.x}
          y={shot.highlighter.y}
          enterAt={shot.highlighter.enterAt ?? 12}
          color={shot.highlighter.color ?? VOX_COLORS.highlightYellow}
          textColor={shot.highlighter.textColor ?? VOX_COLORS.ink}
          size={shot.highlighter.size ?? 38}
          rotate={shot.highlighter.rotate ?? -1.2}
        />
      )}
      {shot.extraHighlighters?.map((hl, hi) => (
        <HighlighterSwipe
          key={`ehl-${hi}`}
          text={hl.text}
          x={hl.x}
          y={hl.y}
          enterAt={hl.enterAt ?? 24 + hi * 14}
          color={hl.color ?? VOX_COLORS.highlightYellow}
          textColor={hl.textColor ?? VOX_COLORS.ink}
          size={hl.size ?? 38}
          rotate={hl.rotate ?? -1.2}
        />
      ))}
      {shot.stampOverlay && (
        <VoxStampOverlay
          {...shot.stampOverlay}
          sfx={shot.stampOverlay.sfx === false ? false : pfx(shot.stampOverlay.sfx ?? 'sfx/stamp_thud.wav')}
        />
      )}
    </>
  );

  // 为放大镜计算当前帧背景图的精确变换，保证锚点环像素级跟随镜头运镜
  const renderShotMagnifier = () => {
    if (!shot.magnifier) return null;
    const m = shot.magnifier;
    const magSrc = pfx(m.src ?? shot.src ?? shot.bgSrc);
    if (!magSrc) return null;
    let targetTransform: {scale: number; tx: number; ty: number} | undefined;
    if (shot.kind !== 'hook_25d' && shot.kind !== 'depth_title' && shot.src) {
      const mv = resolveCameraMove(
        shot.cameraMove,
        shot.scaleFrom ?? 1.03,
        shot.scaleTo ?? 1.09,
        shot.panXFrom ?? 0,
        shot.panXTo ?? 0,
        shot.panYFrom ?? 0,
        shot.panYTo ?? 0,
      );
      targetTransform = evalCameraBeats(
        frame,
        shot.dur,
        mv.scaleFrom,
        mv.scaleTo,
        mv.panXFrom,
        mv.panXTo,
        mv.panYFrom,
        mv.panYTo,
        shot.cameraBeats,
      );
    }
    return (
      <MagnifierLoupe
        src={magSrc}
        focusX={m.focusX}
        focusY={m.focusY}
        cx={m.cx}
        cy={m.cy}
        radius={m.radius ?? 152}
        zoom={m.zoom ?? 1.75}
        enterAt={m.enterAt ?? 16}
        exitAt={m.exitAt}
        label={m.label}
        accentColor={m.accentColor ?? accent}
        overlayText={m.overlayText}
        overlayColor={m.overlayColor}
        targetTransform={targetTransform}
      />
    );
  };

  if (shot.kind === 'bar_compare' && shot.barCompare) {
    return (
      <AbsoluteFill>
        <BarCompareScene shot={shot} grain={grain} />
        {commonFront}
      </AbsoluteFill>
    );
  }
  if (shot.kind === 'unit_grid_reveal' && shot.unitGrid) {
    return (
      <AbsoluteFill>
        <UnitGridRevealScene shot={shot} grain={grain} />
        {commonFront}
      </AbsoluteFill>
    );
  }
  if (shot.kind === 'evidence_desk' && shot.evidenceDesk) {
    return (
      <AbsoluteFill>
        <EvidenceDeskScene shot={shot} grain={grain} />
        {commonFront}
      </AbsoluteFill>
    );
  }
  if (shot.kind === 'kinetic_stat_punch' && shot.kineticPunch) {
    return (
      <AbsoluteFill>
        <KineticStatPunchScene shot={shot} grain={grain} />
        {commonFront}
      </AbsoluteFill>
    );
  }

  if (shot.kind === 'scrapbook_ending' && shot.scrapbook) {
    return (
      <AbsoluteFill>
        <ScrapbookEndingScene shot={shot} grain={grain} />
        {commonFront}
      </AbsoluteFill>
    );
  }
  if (shot.kind === 'mechanism_demo' && shot.mechanism) {
    return (
      <AbsoluteFill>
        <MechanismDemoScene shot={shot} grain={grain} />
        {commonFront}
      </AbsoluteFill>
    );
  }
  if (shot.kind === 'timeline_route' && shot.timeline) {
    return (
      <AbsoluteFill>
        <TimelineRouteScene shot={shot} grain={grain} />
        {commonFront}
      </AbsoluteFill>
    );
  }
  if (shot.kind === 'hook_25d' || shot.kind === 'depth_title') {
    const riseP = easeOutCubic(progress(frame, 0, 14));
    const riseP2 = easeOutCubic(progress(frame, 5, 14));
    const pEnter = easeOutCubic(progress(frame, 0, 8));
    const drift = interpolate(frame, [0, Math.max(1, shot.dur)], [0, -14]);
    const behindOp =
      shot.behindFadeAt !== undefined
        ? pEnter * (1 - easeOutCubic(progress(frame, shot.behindFadeAt, 10)))
        : pEnter;
    return (
      <DepthParallaxStage
        bgSrc={pfx(shot.bgSrc) as string}
        midSrc={shot.layerMotion?.mid?.src ? pfx(shot.layerMotion.mid.src) : undefined}
        fgSrc={pfx(shot.fgSrc) as string}
        durationFrames={shot.dur}
        layerMotion={shot.layerMotion}
        tilt3d={shot.tilt3d}
        rackFocus={shot.rackFocus}
        bgScaleFrom={shot.scaleFrom ?? 1.0}
        bgScaleTo={shot.scaleTo ?? 1.055}
        bgPanX={shot.panXTo ?? -18}
        fgScaleFrom={1.02}
        fgScaleTo={1.115}
        fgPanX={-(shot.panXTo ?? -18)}
        cameraMove={shot.cameraMove}
        cameraBeats={shot.cameraBeats}
        shakeAt={shot.shakeAt}
        popInFg={shot.popInFg}
        starburst={
          shot.starburst ? (
            <StarburstRays
              cx={shot.starburst.cx ?? 540}
              cy={shot.starburst.cy ?? 720}
              color={shot.starburst.color ?? '#FFE44D'}
              opacity={shot.starburst.opacity ?? 0.13}
              rays={shot.starburst.rays ?? 22}
              zIndex={2}
            />
          ) : undefined
        }
        topShade={shot.topShade ?? 0.46}
        bottomShade={shot.bottomShade ?? 0.72}
        grainSrc={grain}
        behindContent={
          <div
            style={{
              position: 'absolute',
              left: shot.bigLeftPx ?? 44,
              right: shot.bigAlign === 'center' ? 44 : undefined,
              top: shot.bigTopPx ?? 144,
              textAlign: shot.bigAlign ?? (shot.kind === 'hook_25d' ? 'left' : 'center'),
              opacity: behindOp,
              transform: `translateY(${drift}px)`,
              transformOrigin: shot.bigAlign === 'center' ? 'center center' : 'left center',
            }}
          >
            {shot.bigTop && (
              <div style={{overflow: 'hidden', paddingBottom: 4}}>
                <div style={{fontFamily: 'Consolas, "Courier New", monospace', fontWeight: 900, fontSize: shot.bigTopSize ?? 172, lineHeight: 0.94, letterSpacing: -5, color: shot.bigTopColor ?? VOX_COLORS.highlightYellow, textShadow: '0 10px 36px rgba(0,0,0,0.68)', transform: `translateY(${(1 - riseP) * 108}%)`}}>
                  {shot.bigTop}
                </div>
              </div>
            )}
            {(shot.bigMain || shot.bigTitle) && (
              <div style={{overflow: 'hidden', paddingBottom: 6}}>
                <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: shot.bigMainSize ?? shot.bigTitleSize ?? 138, lineHeight: 1.08, letterSpacing: 10, color: '#FFFFFF', opacity: 0.96, textShadow: '0 10px 38px rgba(0,0,0,0.78)', transform: `translateY(${(1 - (shot.bigTop ? riseP2 : riseP)) * 108}%)`}}>
                  {shot.bigMain ?? shot.bigTitle}
                </div>
              </div>
            )}
            {shot.subRibbon && (
              <div style={{marginTop: 14, display: 'inline-block', backgroundColor: 'rgba(12,14,18,0.76)', color: VOX_COLORS.highlightYellow, padding: '8px 24px', borderRadius: 4, fontFamily: 'NotoSC, sans-serif', fontWeight: 800, fontSize: 30, letterSpacing: 4, opacity: riseP2, transform: `translateY(${(1 - riseP2) * 16}px)`}}>
                {shot.subRibbon}
              </div>
            )}
          </div>
        }
        frontContent={
          <>
            {commonFront}
            {renderShotMagnifier()}
            {shot.metric && <GenericMetricCard spec={shot.metric} />}
          </>
        }
      />
    );
  }

  if (shot.kind === 'spotlight_pan' && shot.spotlight) {
    const sp = shot.spotlight;
    const p = easeInOutCubic(progress(frame, Math.max(0, sp.switchAt - 10), 18));
    const cx = interpolate(p, [0, 1], [sp.from[0], sp.to[0]]);
    const cy = interpolate(p, [0, 1], [sp.from[1], sp.to[1]]);
    const rx = interpolate(p, [0, 1], [sp.from[2], sp.to[2]]);
    const ry = interpolate(p, [0, 1], [sp.from[3], sp.to[3]]);
    const isRight = frame >= sp.switchAt;
    return (
      <FullBleedShot
        src={pfx(shot.src)}
        durationFrames={shot.dur}
        scaleFrom={shot.scaleFrom ?? 1.06}
        scaleTo={shot.scaleTo ?? 1.12}
        panXFrom={shot.panXFrom ?? 18}
        panXTo={shot.panXTo ?? -18}
        cameraBeats={shot.cameraBeats}
        topShade={shot.topShade ?? 0.44}
        bottomShade={shot.bottomShade ?? 0.72}
        rackFocus={shot.rackFocus}
        grainSrc={grain}
      >
        <SpotlightFocus cx={cx} cy={cy} rx={rx} ry={ry} dimOpacity={0.54} borderColor={isRight ? (sp.rightColor ?? VOX_COLORS.vermilion) : VOX_COLORS.highlightYellow} />
        {commonFront}
        {!isRight ? (
          <EvidenceCalloutBadge
            indexTag={sp.tagless ? undefined : '①'}
            label={sp.leftLabel}
            subText={sp.leftSub}
            x={sp.leftTagX ?? 58}
            y={sp.leftTagY ?? 200}
            enterAt={6}
            accentColor={VOX_COLORS.highlightYellow}
            variant="editorial_paper"
          />
        ) : (
          <>
            <EvidenceCalloutBadge
              indexTag={sp.tagless ? undefined : '②'}
              label={sp.rightLabel}
              subText={sp.rightSub}
              x={sp.rightTagX ?? 420}
              y={sp.rightTagY ?? 200}
              enterAt={sp.switchAt}
              accentColor={sp.rightColor ?? VOX_COLORS.vermilion}
              variant="editorial_paper"
            />
            {sp.circleBox && (
              <HandDrawnSvg
                kind="circle"
                x={sp.circleBox[0]}
                y={sp.circleBox[1]}
                w={sp.circleBox[2]}
                h={sp.circleBox[3]}
                enterAt={sp.switchAt + 4}
                drawDur={10}
                color={sp.rightColor ?? VOX_COLORS.vermilion}
                strokeWidth={10}
              />
            )}
          </>
        )}
      </FullBleedShot>
    );
  }

  return (
    <FullBleedShot
      src={pfx(shot.src)}
      durationFrames={shot.dur}
      scaleFrom={shot.scaleFrom ?? 1.03}
      scaleTo={shot.scaleTo ?? 1.09}
      panXFrom={shot.panXFrom ?? 0}
      panXTo={shot.panXTo ?? 0}
      panYFrom={shot.panYFrom ?? 0}
      panYTo={shot.panYTo ?? 0}
      cameraMove={shot.cameraMove}
      cameraBeats={shot.cameraBeats}
      shakeAt={shot.shakeAt}
      topShade={shot.topShade ?? 0.42}
      bottomShade={shot.bottomShade ?? 0.72}
      brightness={shot.brightness ?? 1.0}
      rackFocus={shot.rackFocus}
      grainSrc={grain}
    >
      {commonFront}
      {renderShotMagnifier()}
      {shot.ruler && <LaserRulerOverlay spec={shot.ruler} />}
      {shot.formula && <FormulaCardOverlay spec={shot.formula} />}
      {shot.metric && <GenericMetricCard spec={shot.metric} />}
      {shot.points && shot.points.length >= 2 && (
        <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{position: 'absolute', inset: 0, pointerEvents: 'none', zIndex: 12}}>
          <path
            d={`M ${shot.points.map((pt) => `${pt[0]} ${pt[1]}`).join(' L ')} Z`}
            fill="rgba(255,228,77,0.12)"
            stroke={VOX_COLORS.highlightYellow}
            strokeWidth={7}
            pathLength={1000}
            strokeDasharray="1000"
            strokeDashoffset={1000 * (1 - easeOutCubic(progress(frame, 6, 14)))}
            strokeLinejoin="round"
          />
          {shot.points.map(([cx, cy], idx) => (
            <circle key={idx} cx={cx} cy={cy} r={15} fill={VOX_COLORS.vermilion} stroke={VOX_COLORS.highlightYellow} strokeWidth={5} />
          ))}
        </svg>
      )}
      {shot.seal && (
        <StampSeal
          text={shot.seal.text}
          subText={shot.seal.subText}
          x={shot.seal.x}
          y={shot.seal.y}
          enterAt={shot.seal.enterAt ?? 12}
          color={shot.seal.color ?? VOX_COLORS.vermilion}
          rotate={shot.seal.rotate ?? -6}
        />
      )}
    </FullBleedShot>
  );
};

export const VoxStoryEngine: React.FC<{spec?: VoxStorySpec}> = ({spec}) => {
  const activeSpec = spec ?? SPEC;
  const chrome = resolveVoxChrome(activeSpec.chrome);
  const [handle] = useState(() => delayRender());
  const [ready, setReady] = useState(false);

  useEffect(() => {
    const face = new FontFace('NotoSC', `url(${staticFile('fonts/NotoSansSC.ttf')})`, {weight: '100 900'});
    face.load().then((loaded) => {
      document.fonts.add(loaded);
      setReady(true);
      continueRender(handle);
    }).catch(() => {
      setReady(true);
      continueRender(handle);
    });
  }, [handle]);

  if (!ready) return null;

  return (
    <AbsoluteFill style={{backgroundColor: '#0E0F12'}}>
      {activeSpec.shots.map((shot, i) => (
        <Sequence key={shot.id} from={shot.from} durationInFrames={shot.dur}>
          <ShotRenderer shot={shot} index={i} total={activeSpec.shots.length} spec={activeSpec} chrome={chrome} />
        </Sequence>
      ))}
      {chrome.badge === 'corner' && (
        <div
          style={{
            position: 'absolute',
            right: 26,
            bottom: 24,
            zIndex: 30,
            pointerEvents: 'none',
            fontFamily: 'NotoSC, sans-serif',
            fontWeight: 600,
            fontSize: 19,
            letterSpacing: 1.5,
            color: '#F5EFE2',
            opacity: 0.34,
            textShadow: '0 2px 6px rgba(0,0,0,0.55)',
          }}
        >
          {VOX_AI_BADGE_TEXT}
        </div>
      )}
      {activeSpec.confetti?.enabled && (
        <PaperConfettiLayer
          colors={activeSpec.confetti.colors}
          count={activeSpec.confetti.count ?? 22}
          opacity={activeSpec.confetti.opacity ?? 0.46}
        />
      )}
      {(activeSpec.captions || []).map((c, i) => (
        <Sequence key={`cap-${i}`} from={c.from} durationInFrames={c.dur}>
          <KineticStoryCaption text={c.text} highlights={c.highlights ?? []} bottom={295} fontSize={56} line2At={c.line2At} />
        </Sequence>
      ))}
      {activeSpec.narration && <Audio src={staticFile(pfx(activeSpec.narration))} volume={1.0} />}
      {activeSpec.bgm && !activeSpec.bgmSidechain && <Audio src={staticFile(pfx(activeSpec.bgm))} volume={activeSpec.bgmVolume ?? 0.22} />}
      {(activeSpec.sfx || []).map((s, i) => (
        <SfxCue
          key={`sfx-${i}`}
          src={pfx(s.src)}
          at={s.at}
          volume={s.volume ?? 0.30}
          durationInFrames={s.dur ?? 10}
          totalFrames={activeSpec.totalFrames}
        />
      ))}
    </AbsoluteFill>
  );
};
