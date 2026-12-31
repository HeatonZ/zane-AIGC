import React from 'react';
import {
  AbsoluteFill,
  Audio,
  Img,
  Sequence,
  interpolate,
  random,
  staticFile,
  useCurrentFrame,
} from 'remotion';

/**
 * VoxKit v4.7 — 中老年全题材 · 全画幅 2.5D 电影感 25fps 丝滑护眼 Vox 组件库
 *
 * v4.7 升级重点：保持 v4.6 零抖动/零频闪护眼底线，全面恢复丝滑 25fps 叙事动效：
 * - MagnifierLoupe：圆形光学放大镜局部特写（锚点环 + 虚线牵引 + 平滑放大微推 + 暖纸标签）
 * - HandDrawnSvg：25fps 丝滑钢笔手绘勾勒（移除 12fps 抽帧跳格）
 * - WashiTape：可选 enterAt 触发 8 帧从左到右粘贴动画
 * - EditorialHeader：平滑入场 + 镜头进度条（shotProgress）
 * - DepthParallaxStage：柔和加大前后景反向视差位移，零抖动更有纵深感
 */

export const VOX_COLORS = {
  warmPaper: '#F3EDE0',
  darkPaper: '#171614',
  ink: '#141210',
  inkSoft: 'rgba(20,18,16,0.68)',
  creamText: '#F5EFE2',
  creamSoft: 'rgba(245,239,226,0.76)',
  vermilion: '#E0342A',
  indigo: '#234B7A',
  teal: '#1F6E66',
  highlightYellow: '#FFE44D',
  mutedRuleWarm: 'rgba(20,18,16,0.22)',
  mutedRuleDark: 'rgba(245,239,226,0.24)',
  tape: 'rgba(232,220,192,0.72)',
  paperEdge: '#F6F2E7',
} as const;

export const stepOf = (frame: number, stride = 2) => Math.floor(Math.max(0, frame) / stride) * stride;

export const clamp01 = (v: number) => Math.max(0, Math.min(1, v));

export const easeOutCubic = (t: number) => {
  const x = clamp01(t);
  return 1 - Math.pow(1 - x, 3);
};

export const easeInOutCubic = (t: number) => {
  const x = clamp01(t);
  return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
};

export const easeOutBack = (t: number) => {
  const x = clamp01(t);
  const c1 = 1.70158;
  const c3 = c1 + 1;
  return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2);
};

export const progress = (frame: number, start: number, duration: number) =>
  interpolate(frame, [start, start + Math.max(1, duration)], [0, 1], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });

export const seededMicroJitter = (
  seed: string,
  step: number,
  ampPx = 1.5,
  ampDeg = 0.65,
) => ({
  x: (random(`${seed}-${step}-x`) - 0.5) * 2 * ampPx,
  y: (random(`${seed}-${step}-y`) - 0.5) * 2 * ampPx,
  r: (random(`${seed}-${step}-r`) - 0.5) * 2 * ampDeg,
});

export const DUAL_SHADOW_PHOTO =
  'drop-shadow(3px 5px 4px rgba(0,0,0,0.28)) drop-shadow(14px 24px 28px rgba(0,0,0,0.22))';

export const DUAL_SHADOW_STICKER =
  'drop-shadow(2px 4px 3px rgba(0,0,0,0.32)) drop-shadow(10px 18px 20px rgba(0,0,0,0.24))';

/* ============================================================================
 * v2.0 全画幅 2.5D 电影感叙事与实景证据拆解组件
 * ========================================================================== */

export interface CameraBeatSpec {
  at: number;
  scale: number;
  panX?: number;
  panY?: number;
  transitionFrames?: number;
}

export type CameraMovePreset =
  | 'static'
  | 'push_in'
  | 'pull_out'
  | 'pan_left'
  | 'pan_right'
  | 'tilt_up'
  | 'parallax';

/** 撞击衰减相机震动（v4.6 中老年护眼稳态版：禁用高频地震式抖动，恒定返回 0） */
export const evalImpactShake = (_frame: number, _shakeAt?: number[]) => {
  return {sx: 0, sy: 0};
};

/** 快捷反单调运镜映射 */
export const resolveCameraMove = (
  move: CameraMovePreset | undefined,
  scaleFrom: number,
  scaleTo: number,
  panXFrom: number,
  panXTo: number,
  panYFrom: number,
  panYTo: number,
) => {
  if (!move) return {scaleFrom, scaleTo, panXFrom, panXTo, panYFrom, panYTo};
  switch (move) {
    case 'static':
      return {scaleFrom: 1.0, scaleTo: 1.015, panXFrom: 0, panXTo: 0, panYFrom: 0, panYTo: 0};
    case 'push_in':
      return {scaleFrom: 1.0, scaleTo: 1.09, panXFrom: 0, panXTo: 0, panYFrom: 0, panYTo: -6};
    case 'pull_out':
      return {scaleFrom: 1.11, scaleTo: 1.01, panXFrom: 0, panXTo: 0, panYFrom: -8, panYTo: 0};
    case 'pan_left':
      return {scaleFrom: 1.08, scaleTo: 1.09, panXFrom: 28, panXTo: -28, panYFrom: 0, panYTo: 0};
    case 'pan_right':
      return {scaleFrom: 1.08, scaleTo: 1.09, panXFrom: -28, panXTo: 28, panYFrom: 0, panYTo: 0};
    case 'tilt_up':
      return {scaleFrom: 1.09, scaleTo: 1.10, panXFrom: 0, panXTo: 0, panYFrom: 26, panYTo: -26};
    case 'parallax':
    default:
      return {scaleFrom, scaleTo, panXFrom, panXTo, panYFrom, panYTo};
  }
};

/** 复古缓慢旋转半调放射线（vox-director 招牌高潮背景张力） */
export const StarburstRays: React.FC<{
  cx?: number;
  cy?: number;
  radius?: number;
  rays?: number;
  color?: string;
  opacity?: number;
  speedDegPerSec?: number;
  zIndex?: number;
}> = ({
  cx = 540,
  cy = 760,
  radius = 1280,
  rays = 24,
  color = '#FFE44D',
  opacity = 0.13,
  speedDegPerSec = 2.5,
  zIndex = 1,
}) => {
  const frame = useCurrentFrame();
  const rot = (frame / 25) * speedDegPerSec;
  return (
    <AbsoluteFill style={{pointerEvents: 'none', zIndex, overflow: 'hidden'}}>
      <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{display: 'block'}}>
        <g transform={`rotate(${rot.toFixed(2)} ${cx} ${cy})`} opacity={opacity}>
          {Array.from({length: rays}).map((_, i) => {
            const a0 = (i * 360 * Math.PI) / (rays * 180);
            const a1 = ((i + 0.5) * 360 * Math.PI) / (rays * 180);
            const x1 = cx + radius * Math.cos(a0);
            const y1 = cy + radius * Math.sin(a0);
            const x2 = cx + radius * Math.cos(a1);
            const y2 = cy + radius * Math.sin(a1);
            return <polygon key={i} points={`${cx},${cy} ${x1.toFixed(1)},${y1.toFixed(1)} ${x2.toFixed(1)},${y2.toFixed(1)}`} fill={color} />;
          })}
        </g>
      </svg>
    </AbsoluteFill>
  );
};

/** 轻柔缓慢碎纸屑（v4.6 默认不启用；显式开启时采用 25fps 顺滑微飘并避开画面中央人脸区） */
export const PaperConfettiLayer: React.FC<{
  colors?: string[];
  count?: number;
  opacity?: number;
  seed?: string;
  zIndex?: number;
}> = ({
  colors = ['#E0342A', '#FFE44D', '#F3EDE0', '#234B7A'],
  count = 14,
  opacity = 0.28,
  seed = 'voxcf',
  zIndex = 19,
}) => {
  const frame = useCurrentFrame();
  const t = frame / 25;

  return (
    <AbsoluteFill style={{pointerEvents: 'none', zIndex, overflow: 'hidden', opacity}}>
      {Array.from({length: count}).map((_, i) => {
        const bx = random(`${seed}-x-${i}`) * 1080;
        const by0 = random(`${seed}-y-${i}`) * 2040 - 120;
        const vy = 24 + random(`${seed}-vy-${i}`) * 28;
        const vx = (random(`${seed}-vx-${i}`) - 0.5) * 14;
        const w = 8 + Math.round(random(`${seed}-w-${i}`) * 10);
        const h = 10 + Math.round(random(`${seed}-h-${i}`) * 12);
        const r0 = random(`${seed}-r-${i}`) * 360;
        const vr = (random(`${seed}-vr-${i}`) - 0.5) * 40;
        const color = colors[i % colors.length];
        const y = ((by0 + vy * t + 2040 * 4) % 2040) - 80;
        const x = bx + vx * t + Math.sin(t * 0.8 + i) * 8;
        const rot = r0 + vr * t;
        // 避开画面中央人物区与底部字幕区
        if (x > 160 && x < 920) return null;
        return (
          <div
            key={i}
            style={{
              position: 'absolute',
              left: x,
              top: y,
              width: w,
              height: h,
              backgroundColor: color,
              borderRadius: 1.5,
              transform: `rotate(${rot.toFixed(1)}deg)`,
              boxShadow: '1px 2px 3px rgba(0,0,0,0.16)',
            }}
          />
        );
      })}
    </AbsoluteFill>
  );
};

export const evalCameraBeats = (
  frame: number,
  durationFrames: number,
  scaleFrom: number,
  scaleTo: number,
  panXFrom: number,
  panXTo: number,
  panYFrom: number,
  panYTo: number,
  cameraBeats?: CameraBeatSpec[],
) => {
  if (!cameraBeats || cameraBeats.length === 0) {
    const t = easeInOutCubic(frame / Math.max(1, durationFrames));
    return {
      scale: interpolate(t, [0, 1], [scaleFrom, scaleTo]),
      tx: interpolate(t, [0, 1], [panXFrom, panXTo]),
      ty: interpolate(t, [0, 1], [panYFrom, panYTo]),
    };
  }
  const sorted = [...cameraBeats].sort((a, b) => a.at - b.at);
  let curS = scaleFrom;
  let curX = panXFrom;
  let curY = panYFrom;
  let prevAt = 0;

  for (let i = 0; i < sorted.length; i++) {
    const beat = sorted[i];
    const nextAt = i + 1 < sorted.length ? sorted[i + 1].at : durationFrames;
    const tFrames = Math.max(1, beat.transitionFrames ?? 10);
    if (frame < beat.at) {
      // 到达下一拍前的微呼吸推进（绝不死停）
      const segP = clamp01((frame - prevAt) / Math.max(1, beat.at - prevAt));
      return {
        scale: curS + segP * 0.015,
        tx: curX,
        ty: curY,
      };
    }
    if (frame < beat.at + tFrames) {
      const p = easeInOutCubic((frame - beat.at) / tFrames);
      const baseS = curS + 0.015;
      return {
        scale: interpolate(p, [0, 1], [baseS, beat.scale]),
        tx: interpolate(p, [0, 1], [curX, beat.panX ?? curX]),
        ty: interpolate(p, [0, 1], [curY, beat.panY ?? curY]),
      };
    }
    curS = beat.scale;
    curX = beat.panX ?? curX;
    curY = beat.panY ?? curY;
    prevAt = beat.at + tFrames;
    if (frame < nextAt) {
      const holdP = clamp01((frame - prevAt) / Math.max(1, nextAt - prevAt));
      return {
        scale: curS + holdP * 0.018,
        tx: curX,
        ty: curY,
      };
    }
  }
  return {scale: curS + 0.018, tx: curX, ty: curY};
};

/** 满画幅无缝电影镜头（第 0 帧即满屏，支持多拍运镜 cameraBeats / cameraMove / shakeAt） */
export const FullBleedShot: React.FC<{
  src: string;
  durationFrames: number;
  scaleFrom?: number;
  scaleTo?: number;
  panXFrom?: number;
  panXTo?: number;
  panYFrom?: number;
  panYTo?: number;
  cameraMove?: CameraMovePreset;
  cameraBeats?: CameraBeatSpec[];
  shakeAt?: number[];
  topShade?: number;
  bottomShade?: number;
  brightness?: number;
  /** v4.9：局部焦点转移（不传 = 旧渲染路径） */
  rackFocus?: VoxRackFocusSpec;
  grainSrc?: string;
  children?: React.ReactNode;
}> = ({
  src,
  durationFrames,
  scaleFrom = 1.0,
  scaleTo = 1.07,
  panXFrom = 0,
  panXTo = 0,
  panYFrom = 0,
  panYTo = 0,
  cameraMove,
  cameraBeats,
  shakeAt,
  topShade = 0.36,
  bottomShade = 0.64,
  brightness = 1.0,
  rackFocus,
  grainSrc,
  children,
}) => {
  const frame = useCurrentFrame();
  const mv = resolveCameraMove(cameraMove, scaleFrom, scaleTo, panXFrom, panXTo, panYFrom, panYTo);
  const {scale, tx, ty} = evalCameraBeats(
    frame,
    durationFrames,
    mv.scaleFrom,
    mv.scaleTo,
    mv.panXFrom,
    mv.panXTo,
    mv.panYFrom,
    mv.panYTo,
    cameraBeats,
  );
  const {sx, sy} = evalImpactShake(frame, shakeAt);

  return (
    <AbsoluteFill style={{backgroundColor: '#0E0F12', overflow: 'hidden'}}>
      <Img
        src={staticFile(src)}
        style={{
          position: 'absolute',
          inset: 0,
          width: '100%',
          height: '100%',
          objectFit: 'cover',
          transform: `translate(${tx + sx}px, ${ty + sy}px) scale(${scale})`,
          transformOrigin: 'center center',
          filter: brightness !== 1 ? `brightness(${brightness})` : undefined,
        }}
      />
      {/* v4.9 rackFocus：同一张图复制一份做失焦副本，挖孔遮罩露出原图（未声明时不渲染） */}
      {(() => {
        const rf = evalRackFocus(frame, rackFocus);
        if (!rf) return null;
        return (
          <div style={{position: 'absolute', inset: 0, ...rf.maskStyle}}>
            <Img
              src={staticFile(src)}
              style={{
                position: 'absolute',
                inset: 0,
                width: '100%',
                height: '100%',
                objectFit: 'cover',
                transform: `translate(${tx + sx}px, ${ty + sy}px) scale(${scale})`,
                transformOrigin: 'center center',
                filter: brightness !== 1 ? `brightness(${brightness}) ${rf.filter}` : rf.filter,
              }}
            />
          </div>
        );
      })()}
      {/* 上下护眼柔暗渐晕 */}
      <div
        style={{
          position: 'absolute',
          inset: 0,
          background: `linear-gradient(180deg, rgba(10,12,16,${topShade}) 0%, rgba(10,12,16,0) 28%, rgba(10,12,16,0) 56%, rgba(10,12,16,${bottomShade}) 100%)`,
          pointerEvents: 'none',
        }}
      />
      {grainSrc && (
        <Img
          src={staticFile(grainSrc)}
          style={{
            position: 'absolute',
            left: -20,
            top: -20,
            width: 1120,
            height: 1960,
            opacity: 0.035,
            mixBlendMode: 'overlay',
            pointerEvents: 'none',
          }}
        />
      )}
      {children}
    </AbsoluteFill>
  );
};

/** 2.5D 景深三层舞台（v4.8：可选 layerMotion 让 bg/mid/fg 各走自己的关键帧轨迹；不传则完全沿用旧相机路径） */
export const DepthParallaxStage: React.FC<{
  bgSrc: string;
  midSrc?: string;
  fgSrc: string;
  durationFrames: number;
  bgScaleFrom?: number;
  bgScaleTo?: number;
  bgPanX?: number;
  fgScaleFrom?: number;
  fgScaleTo?: number;
  fgPanX?: number;
  fgPanY?: number;
  cameraMove?: CameraMovePreset;
  cameraBeats?: CameraBeatSpec[];
  shakeAt?: number[];
  popInFg?: boolean;
  layerMotion?: VoxLayerMotionSpec;
  /** v4.9：图层 3D 倾斜抬升（不传 = 旧渲染路径） */
  tilt3d?: VoxTilt3dSpec;
  /** v4.9：局部焦点转移（复制各层做失焦副本 + 挖孔遮罩；不传 = 旧渲染路径） */
  rackFocus?: VoxRackFocusSpec;
  starburst?: React.ReactNode;
  behindContent?: React.ReactNode;
  frontContent?: React.ReactNode;
  topShade?: number;
  bottomShade?: number;
  grainSrc?: string;
}> = ({
  bgSrc,
  midSrc,
  fgSrc,
  durationFrames,
  bgScaleFrom = 1.0,
  bgScaleTo = 1.055,
  bgPanX = -18,
  fgScaleFrom = 1.02,
  fgScaleTo = 1.115,
  fgPanX = 24,
  fgPanY = -10,
  cameraMove,
  cameraBeats,
  shakeAt,
  popInFg = false,
  layerMotion,
  tilt3d,
  rackFocus,
  starburst,
  behindContent,
  frontContent,
  topShade = 0.42,
  bottomShade = 0.68,
  grainSrc,
}) => {
  const frame = useCurrentFrame();
  const mv = resolveCameraMove(cameraMove, bgScaleFrom, bgScaleTo, 0, bgPanX, 0, 0);
  const t = easeInOutCubic(frame / Math.max(1, durationFrames));
  let bgScale = interpolate(t, [0, 1], [mv.scaleFrom, mv.scaleTo]);
  let bgTx = interpolate(t, [0, 1], [mv.panXFrom, mv.panXTo]);
  let bgTy = interpolate(t, [0, 1], [mv.panYFrom, mv.panYTo]);
  let fgScale = interpolate(t, [0, 1], [fgScaleFrom, fgScaleTo]);
  let fgTx = interpolate(t, [0, 1], [0, fgPanX]);
  let fgTy = interpolate(t, [0, 1], [0, fgPanY]);
  if (cameraBeats && cameraBeats.length > 0) {
    const cam = evalCameraBeats(frame, durationFrames, bgScaleFrom, bgScaleTo, 0, bgPanX, 0, 0, cameraBeats);
    const dS = cam.scale - bgScaleFrom;
    bgScale = cam.scale;
    bgTx = cam.tx;
    bgTy = cam.ty;
    fgScale = fgScaleFrom + dS * 1.35;
    fgTx = cam.tx * 1.35;
    fgTy = cam.ty * 1.35;
  }
  const {sx, sy} = evalImpactShake(frame, shakeAt);
  const layerTransform = (m?: LayerKeyframes) => {
    if (!layerMotion || !m) return null;
    const k = evalLayerKeyframes(frame, durationFrames, m);
    return `translate(${k.x}px, ${k.y}px) scale(${k.scale}) rotate(${k.rotate}deg)`;
  };
  // v4.9 tilt3d：声明后才给对应层套一层 3D 抬升（未声明时 DOM 与旧版完全一致）
  const tiltTransform = (layer: 'bg' | 'mid' | 'fg'): string | null => {
    if (!tilt3d || (tilt3d.target ?? 'fg') !== layer) return null;
    const start = Math.max(0, tilt3d.enterAt ?? 0);
    const d = Math.max(1, tilt3d.dur ?? 14);
    const raw = clamp01((frame - start) / d);
    const p = tilt3d.ease === 'linear' ? raw : tilt3d.ease === 'inOut' ? easeInOutCubic(raw) : easeOutCubic(raw);
    const rx = (tilt3d.rotateX ?? 8) * p;
    const ry = (tilt3d.rotateY ?? 0) * p;
    const lift = (tilt3d.lift ?? 18) * p;
    const sc = interpolate(p, [0, 1], [1, tilt3d.scale ?? 1]);
    return `translateY(${(-lift).toFixed(2)}px) rotateX(${rx.toFixed(3)}deg) rotateY(${ry.toFixed(3)}deg) scale(${sc.toFixed(4)})`;
  };
  const tilted = (layer: 'bg' | 'mid' | 'fg', node: React.ReactNode, zIndex: number): React.ReactNode => {
    const t = tiltTransform(layer);
    if (!t) return node;
    return (
      <div style={{position: 'absolute', inset: 0, zIndex, perspective: `${tilt3d?.perspective ?? 1400}px`}}>
        <div
          style={{
            position: 'absolute',
            inset: 0,
            transform: t,
            transformOrigin: tilt3d?.origin ?? 'center 78%',
            transformStyle: 'preserve-3d',
          }}
        >
          {node}
        </div>
      </div>
    );
  };
  // v4.9 rackFocus：声明后复制各层做失焦副本，用挖孔遮罩露出原图（未声明时无副本、DOM 不变）
  const rackFocusDup = evalRackFocus(frame, rackFocus);
  const popP = popInFg ? easeOutCubic(progress(frame, 0, 10)) : 1;
  const popDy = popInFg ? (1 - popP) * 24 : 0;
  const popSc = popInFg ? interpolate(popP, [0, 1], [0.985, 1.0]) : 1;
  const bgLayer = (focusFilter?: string) => (
    <Img
      src={staticFile(bgSrc)}
      style={{
        position: 'absolute',
        inset: 0,
        width: '100%',
        height: '100%',
        objectFit: 'cover',
        transform: layerTransform(layerMotion?.bg) ?? `translate(${bgTx + sx * 0.7}px, ${bgTy + sy * 0.7}px) scale(${bgScale})`,
        transformOrigin: 'center center',
        filter: focusFilter,
      }}
    />
  );
  const midLayer = (focusFilter?: string) => (
    <Img
      src={staticFile(midSrc as string)}
      style={{
        position: 'absolute',
        inset: 0,
        width: '100%',
        height: '100%',
        objectFit: 'cover',
        transform: layerTransform(layerMotion?.mid) ?? 'none',
        transformOrigin: 'center center',
        filter: focusFilter
          ? `${focusFilter} drop-shadow(0px 8px 22px rgba(0,0,0,0.32))`
          : 'drop-shadow(0px 8px 22px rgba(0,0,0,0.32))',
        zIndex: 4,
      }}
    />
  );
  const fgLayer = (focusFilter?: string) => (
    <Img
      src={staticFile(fgSrc)}
      style={{
        position: 'absolute',
        inset: 0,
        width: '100%',
        height: '100%',
        objectFit: 'cover',
        transform:
          layerTransform(layerMotion?.fg) ??
          `translate(${fgTx + sx}px, ${fgTy + sy + popDy}px) scale(${fgScale * popSc})`,
        transformOrigin: 'center 75%',
        filter: focusFilter
          ? `${focusFilter} drop-shadow(0px 10px 26px rgba(0,0,0,0.45))`
          : 'drop-shadow(0px 10px 26px rgba(0,0,0,0.45))',
        zIndex: 5,
      }}
    />
  );

  return (
    <AbsoluteFill style={{backgroundColor: '#0E0F12', overflow: 'hidden'}}>
      {/* Layer 1: 无缝背景层 */}
      {tilted('bg', bgLayer(), 0)}
      {rackFocusDup && (
        <div style={{position: 'absolute', inset: 0, zIndex: 0, ...rackFocusDup.maskStyle}}>
          {tilted('bg', bgLayer(rackFocusDup.filter), 0)}
        </div>
      )}
      {starburst}
      {/* 极淡氛围暗幕提升背后大字对比度 */}
      <div
        style={{
          position: 'absolute',
          inset: 0,
          background: `linear-gradient(180deg, rgba(8,10,14,${topShade}) 0%, rgba(8,10,14,0.16) 40%, rgba(8,10,14,0.22) 64%, rgba(8,10,14,${bottomShade}) 100%)`,
          pointerEvents: 'none',
        }}
      />
      {/* Layer 2: 人物背后冲击大字（Depth Typography） */}
      {behindContent && (
        <AbsoluteFill style={{pointerEvents: 'none', zIndex: 3}}>
          {behindContent}
        </AbsoluteFill>
      )}
      {/* Layer 2.5: 独立中景层（v4.8，仅显式给定 midSrc 时存在） */}
      {midSrc && tilted('mid', midLayer(), 4)}
      {midSrc && rackFocusDup && (
        <div style={{position: 'absolute', inset: 0, zIndex: 4, ...rackFocusDup.maskStyle}}>
          {tilted('mid', midLayer(rackFocusDup.filter), 4)}
        </div>
      )}
      {/* Layer 3: 透明前景人物层（v4.6 护眼稳态版：柔和上浮入场，零 12fps 旋转抖动） */}
      {tilted('fg', fgLayer(), 5)}
      {rackFocusDup && (
        <div style={{position: 'absolute', inset: 0, zIndex: 5, ...rackFocusDup.maskStyle}}>
          {tilted('fg', fgLayer(rackFocusDup.filter), 5)}
        </div>
      )}
      {/* 底部字幕可读渐变 */}
      <div
        style={{
          position: 'absolute',
          left: 0,
          right: 0,
          bottom: 0,
          height: 620,
          background: 'linear-gradient(180deg, rgba(10,12,16,0) 0%, rgba(10,12,16,0.52) 55%, rgba(10,12,16,0.78) 100%)',
          pointerEvents: 'none',
          zIndex: 7,
        }}
      />
      {grainSrc && (
        <Img
          src={staticFile(grainSrc)}
          style={{
            position: 'absolute',
            left: -20,
            top: -20,
            width: 1120,
            height: 1960,
            opacity: 0.032,
            mixBlendMode: 'overlay',
            pointerEvents: 'none',
            zIndex: 8,
          }}
        />
      )}
      {frontContent && (
        <AbsoluteFill style={{pointerEvents: 'none', zIndex: 10}}>
          {frontContent}
        </AbsoluteFill>
      )}
    </AbsoluteFill>
  );
};

/** 实景证据图上的动态聚光灯遮罩（焦点随帧平滑摇移） */
export const SpotlightFocus: React.FC<{
  cx: number; // px (0-1080)
  cy: number; // px (0-1920)
  rx: number;
  ry: number;
  dimOpacity?: number;
  borderColor?: string;
  zIndex?: number;
}> = ({
  cx,
  cy,
  rx,
  ry,
  dimOpacity = 0.56,
  borderColor,
  zIndex = 6,
}) => {
  return (
    <AbsoluteFill style={{pointerEvents: 'none', zIndex}}>
      <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{display: 'block'}}>
        <defs>
          <mask id={`spot-mask-${Math.round(cx)}-${Math.round(cy)}`}>
            <rect width="1080" height="1920" fill="white" />
            <ellipse cx={cx} cy={cy} rx={rx} ry={ry} fill="black" />
          </mask>
        </defs>
        <rect
          width="1080"
          height="1920"
          fill={`rgba(8,10,14,${dimOpacity})`}
          mask={`url(#spot-mask-${Math.round(cx)}-${Math.round(cy)})`}
        />
        {borderColor && (
          <ellipse
            cx={cx}
            cy={cy}
            rx={rx}
            ry={ry}
            fill="none"
            stroke={borderColor}
            strokeWidth={5}
            strokeDasharray="16 10"
            opacity={0.9}
          />
        )}
      </svg>
    </AbsoluteFill>
  );
};

/** Vox 实录级分贝监测表组件（剧情内生数据图解） */
export const DecibelMeterWidget: React.FC<{
  x: number;
  y: number;
  timeLabel?: string;
  baseDb?: number;
  limitDb?: number;
  enterAt?: number;
  compact?: boolean;
  zIndex?: number;
}> = ({
  x,
  y,
  timeLabel = '02:00',
  baseDb = 82.4,
  limitDb = 55,
  enterAt = 0,
  compact = false,
  zIndex = 14,
}) => {
  const frame = useCurrentFrame();
  if (frame < enterAt) return null;
  const s = stepOf(frame, 2);
  const enterP = easeOutCubic(progress(frame, enterAt, 7));
  const jitterDb = (random(`db-${s}`) - 0.35) * 4.2;
  const dbVal = (baseDb + jitterDb).toFixed(1);
  const blink = Math.floor(frame / 6) % 2 === 0;
  const barCount = compact ? 9 : 12;
  const w = compact ? 330 : 380;

  return (
    <div
      style={{
        position: 'absolute',
        left: x,
        top: y,
        width: w,
        padding: compact ? '14px 18px' : '18px 22px',
        backgroundColor: 'rgba(12,14,18,0.84)',
        border: '1.5px solid rgba(255,228,77,0.38)',
        borderLeft: `6px solid ${VOX_COLORS.vermilion}`,
        borderRadius: 10,
        backdropFilter: 'blur(8px)',
        boxShadow: '0 14px 30px rgba(0,0,0,0.48)',
        opacity: enterP,
        transform: `translateY(${(1 - enterP) * -18}px)`,
        zIndex,
        pointerEvents: 'none',
      }}
    >
      <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6}}>
        <span style={{fontFamily: 'Consolas, monospace', fontSize: compact ? 22 : 24, fontWeight: 700, color: VOX_COLORS.creamSoft, letterSpacing: 1.5}}>
          {timeLabel} 实测
        </span>
        <span
          style={{
            fontFamily: 'NotoSC, sans-serif',
            fontSize: 20,
            fontWeight: 900,
            color: '#FFFFFF',
            backgroundColor: blink ? VOX_COLORS.vermilion : '#8F1E17',
            padding: '2px 10px',
            borderRadius: 4,
            letterSpacing: 1,
          }}
        >
          ● 超标
        </span>
      </div>
      <div style={{display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 10}}>
        <span style={{fontFamily: 'Consolas, monospace', fontSize: compact ? 52 : 62, fontWeight: 900, color: VOX_COLORS.highlightYellow, lineHeight: 1}}>
          {dbVal}
        </span>
        <span style={{fontFamily: 'Consolas, monospace', fontSize: 26, fontWeight: 700, color: VOX_COLORS.creamSoft}}>
          dB
        </span>
      </div>
      <div style={{position: 'relative', height: compact ? 42 : 54, display: 'flex', alignItems: 'flex-end', gap: 6}}>
        {Array.from({length: barCount}).map((_, i) => {
          const hPct = 42 + random(`bar-${s}-${i}`) * 56;
          const over = hPct > 62;
          return (
            <div
              key={i}
              style={{
                flex: 1,
                height: `${hPct}%`,
                backgroundColor: over ? VOX_COLORS.vermilion : VOX_COLORS.highlightYellow,
                borderRadius: 2,
              }}
            />
          );
        })}
        {/* 夜间限值虚线 */}
        <div
          style={{
            position: 'absolute',
            left: 0,
            right: 0,
            bottom: '56%',
            borderTop: '2px dashed rgba(255,255,255,0.85)',
          }}
        />
      </div>
      <div style={{marginTop: 6, fontFamily: 'NotoSC, sans-serif', fontSize: 20, fontWeight: 600, color: 'rgba(245,239,226,0.72)'}}>
        虚线：夜间上限 {limitDb} dB
      </div>
    </div>
  );
};

/** 编辑纸卡 / 深色毛玻璃档案证据角标 */
export const EvidenceCalloutBadge: React.FC<{
  indexTag?: string;
  label: string;
  x: number;
  y: number;
  enterAt?: number;
  accentColor?: string;
  subText?: string;
  variant?: 'editorial_paper' | 'dark_glass';
  zIndex?: number;
}> = ({
  indexTag,
  label,
  x,
  y,
  enterAt = 0,
  accentColor = VOX_COLORS.highlightYellow,
  subText,
  variant = 'dark_glass',
  zIndex = 14,
}) => {
  const frame = useCurrentFrame();
  if (frame < enterAt) return null;
  const p = easeOutCubic(progress(frame, enterAt, 7));
  const isPaper = variant === 'editorial_paper';

  return (
    <div
      style={{
        position: 'absolute',
        left: x,
        top: y,
        display: 'flex',
        flexDirection: 'column',
        gap: 4,
        backgroundColor: isPaper ? '#F5EFE2' : 'rgba(12,14,18,0.82)',
        borderLeft: `${isPaper ? 10 : 7}px solid ${accentColor}`,
        border: isPaper ? '1.5px solid rgba(20,18,16,0.16)' : undefined,
        padding: isPaper ? '14px 26px' : '12px 22px',
        borderRadius: isPaper ? '2px 6px 6px 2px' : '0 8px 8px 0',
        boxShadow: isPaper
          ? '4px 6px 0 rgba(0,0,0,0.22), 0 14px 30px rgba(0,0,0,0.34)'
          : '0 10px 26px rgba(0,0,0,0.42)',
        opacity: p,
        transform: `translateX(${(1 - p) * -28}px)${isPaper ? ' rotate(-0.8deg)' : ''}`,
        zIndex,
        pointerEvents: 'none',
      }}
    >
      <div style={{display: 'flex', alignItems: 'center', gap: 12}}>
        {indexTag && (
          <span
            style={{
              fontFamily: 'Consolas, monospace',
              fontSize: 26,
              fontWeight: 900,
              color: isPaper ? VOX_COLORS.vermilion : accentColor,
            }}
          >
            {indexTag}
          </span>
        )}
        <span
          style={{
            fontFamily: 'NotoSC, sans-serif',
            fontSize: 34,
            fontWeight: 900,
            color: isPaper ? VOX_COLORS.ink : '#FFFFFF',
            letterSpacing: 1,
            whiteSpace: 'nowrap',
          }}
        >
          {label}
        </span>
      </div>
      {subText && (
        <span
          style={{
            fontFamily: 'NotoSC, sans-serif',
            fontSize: 24,
            fontWeight: 700,
            color: isPaper ? 'rgba(20,18,16,0.74)' : 'rgba(245,239,226,0.78)',
            letterSpacing: 0.5,
          }}
        >
          {subText}
        </span>
      )}
    </div>
  );
};

/** 证据闭合 / 定论砸章 */
export const StampSeal: React.FC<{
  text: string;
  subText?: string;
  x: number;
  y: number;
  enterAt?: number;
  color?: string;
  rotate?: number;
  zIndex?: number;
}> = ({
  text,
  subText,
  x,
  y,
  enterAt = 0,
  color = VOX_COLORS.vermilion,
  rotate = -7,
  zIndex = 18,
}) => {
  const frame = useCurrentFrame();
  if (frame < enterAt) return null;
  const p = easeOutCubic(progress(frame, enterAt, 6));
  const scale = interpolate(p, [0, 1], [1.16, 1.0]);

  return (
    <div
      style={{
        position: 'absolute',
        left: x,
        top: y,
        opacity: p,
        transform: `rotate(${rotate}deg) scale(${scale})`,
        transformOrigin: 'center center',
        border: `7px solid ${color}`,
        outline: `3px solid ${color}`,
        outlineOffset: 6,
        backgroundColor: 'rgba(14,14,16,0.72)',
        padding: '16px 36px',
        borderRadius: 10,
        boxShadow: '0 14px 36px rgba(0,0,0,0.55)',
        textAlign: 'center',
        zIndex,
        pointerEvents: 'none',
      }}
    >
      <div
        style={{
          fontFamily: 'NotoSC, sans-serif',
          fontWeight: 900,
          fontSize: 64,
          color: VOX_COLORS.highlightYellow,
          letterSpacing: 4,
          lineHeight: 1.08,
          whiteSpace: 'nowrap',
        }}
      >
        {text}
      </div>
      {subText && (
        <div
          style={{
            marginTop: 6,
            fontFamily: 'NotoSC, sans-serif',
            fontWeight: 800,
            fontSize: 28,
            color: '#FFFFFF',
            letterSpacing: 5,
          }}
        >
          {subText}
        </div>
      )}
    </div>
  );
};

/** 电影级无黑框大字幕 + 关键词高亮 + 可选逐行推进（严守 bottom >= 285px 安全区） */
export const KineticStoryCaption: React.FC<{
  text: string;
  highlights?: string[];
  highlightColor?: string;
  bottom?: number;
  fontSize?: number;
  line2At?: number;
}> = ({
  text,
  highlights = [],
  highlightColor = VOX_COLORS.highlightYellow,
  bottom = 295,
  fontSize = 56,
  line2At,
}) => {
  const frame = useCurrentFrame();
  const safeBottom = Math.max(285, bottom);
  const pop = interpolate(frame, [0, 3], [0.95, 1.0], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const op = interpolate(frame, [0, 3], [0.4, 1.0], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });

  const renderHighlighted = (line: string) => {
    if (!highlights.length) return line;
    const escaped = highlights.map((h) => h.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    const re = new RegExp(`(${escaped.join('|')})`, 'g');
    return line.split(re).map((part, idx) =>
      highlights.includes(part) ? (
        <span key={idx} style={{color: highlightColor}}>
          {part}
        </span>
      ) : (
        <React.Fragment key={idx}>{part}</React.Fragment>
      ),
    );
  };

  return (
    <div
      style={{
        position: 'absolute',
        left: 52,
        right: 52,
        bottom: safeBottom,
        textAlign: 'center',
        opacity: op,
        transform: `scale(${pop})`,
        transformOrigin: 'center bottom',
        zIndex: 30,
        pointerEvents: 'none',
      }}
    >
      {text.split('\n').map((line, i) => {
        const isDelayedLine2 = i === 1 && line2At !== undefined && line2At > 0;
        const l2p = isDelayedLine2 ? easeOutCubic(progress(frame, line2At, 5)) : 1;
        const l2Op = isDelayedLine2 ? (frame < line2At ? 0 : interpolate(l2p, [0, 1], [0.25, 1.0])) : 1;
        const l2Dy = isDelayedLine2 ? (1 - l2p) * 14 : 0;
        return (
          <div
            key={i}
            style={{
              fontFamily: 'NotoSC, "Microsoft YaHei", sans-serif',
              fontWeight: 900,
              fontSize,
              lineHeight: 1.32,
              letterSpacing: 1.5,
              color: '#FFFFFF',
              opacity: l2Op,
              transform: isDelayedLine2 ? `translateY(${l2Dy}px)` : undefined,
              WebkitTextStroke: '3px rgba(0,0,0,0.92)',
              paintOrder: 'stroke fill',
              textShadow: '0 4px 14px rgba(0,0,0,0.88), 0 0 24px rgba(0,0,0,0.55)',
            }}
          >
            {renderHighlighted(line)}
          </div>
        );
      })}
    </div>
  );
};

/** 柔和暗过渡（v4.6 护眼稳态版：禁用刺眼白光闪烁） */
export const FlashCut: React.FC<{durationFrames?: number; opacity?: number}> = ({
  durationFrames = 4,
  opacity = 0.16,
}) => {
  const frame = useCurrentFrame();
  if (frame >= durationFrames) return null;
  const op = interpolate(frame, [0, durationFrames], [opacity, 0], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  return (
    <AbsoluteFill
      style={{
        backgroundColor: `rgba(14,15,18,${op})`,
        pointerEvents: 'none',
        zIndex: 45,
      }}
    />
  );
};

/* ============================================================================
 * 通用与 v1 纸拼贴兼容组件（VoxPro.tsx 继续可用）
 * ========================================================================== */

export const PaperBackdrop: React.FC<{
  theme: 'warm' | 'dark';
  children?: React.ReactNode;
}> = ({theme, children}) => {
  const frame = useCurrentFrame();
  const s = stepOf(frame, 2);
  const ox = Math.round((random(`gx-${s}`) - 0.5) * 24);
  const oy = Math.round((random(`gy-${s}`) - 0.5) * 24);
  return (
    <AbsoluteFill
      style={{
        backgroundColor: theme === 'warm' ? VOX_COLORS.warmPaper : VOX_COLORS.darkPaper,
        overflow: 'hidden',
      }}
    >
      <Img
        src={staticFile(theme === 'warm' ? 'vox_pro/paper_warm.png' : 'vox_pro/paper_dark.png')}
        style={{position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'cover'}}
      />
      <Img
        src={staticFile('vox_pro/grain_tile.png')}
        style={{
          position: 'absolute',
          left: -24,
          top: -24,
          width: 1128,
          height: 1968,
          transform: `translate(${ox}px, ${oy}px)`,
          opacity: theme === 'warm' ? 0.08 : 0.065,
          mixBlendMode: theme === 'warm' ? 'multiply' : 'screen',
          pointerEvents: 'none',
        }}
      />
      {children}
    </AbsoluteFill>
  );
};

/** 圆形光学放大镜局部特写（v4.7 25fps 丝滑护眼版：锚点环 → 虚线牵引 → 放大镜展开微推 → 暖纸标签，零抖动） */
export const MagnifierLoupe: React.FC<{
  src: string;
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
  targetTransform?: {scale: number; tx: number; ty: number};
  zIndex?: number;
}> = ({
  src,
  focusX,
  focusY,
  cx,
  cy,
  radius = 152,
  zoom = 1.75,
  enterAt = 16,
  exitAt,
  label,
  accentColor = VOX_COLORS.vermilion,
  overlayText,
  overlayColor = '#FFE44D',
  targetTransform,
  zIndex = 17,
}) => {
  const frame = useCurrentFrame();
  if (frame < enterAt) return null;
  const exitFade =
    exitAt !== undefined && frame >= exitAt
      ? 1 - easeOutCubic(progress(frame, exitAt, 10))
      : 1;
  if (exitFade <= 0.01) return null;

  const ringP = easeOutCubic(progress(frame, enterAt, 10));
  const lineP = easeOutCubic(progress(frame, enterAt + 4, 12));
  const loupeP = easeOutCubic(progress(frame, enterAt + 8, 12));
  const labelP = easeOutCubic(progress(frame, enterAt + 14, 10));

  // 放大镜内缓慢丝滑呼吸微推（无抖动、无闪烁）
  const driftP = clamp01((frame - (enterAt + 8)) / 75);
  const curZoom = zoom + easeInOutCubic(driftP) * 0.16;

  // 若传入镜头变换矩阵，锚点环精确追踪画面上实际移动的目标像素
  const s = targetTransform?.scale ?? 1;
  const tx = targetTransform?.tx ?? 0;
  const ty = targetTransform?.ty ?? 0;
  const screenFx = 540 + (focusX - 540) * s + tx;
  const screenFy = 960 + (focusY - 960) * s + ty;

  const ringR = 52;
  const dx = cx - screenFx;
  const dy = cy - screenFy;
  const dist = Math.max(1, Math.hypot(dx, dy));
  const ux = dx / dist;
  const uy = dy / dist;
  const lx1 = screenFx + ux * (ringR + 4);
  const ly1 = screenFy + uy * (ringR + 4);
  const lx2 = cx - ux * (radius + 10);
  const ly2 = cy - uy * (radius + 10);
  const curLx2 = interpolate(lineP, [0, 1], [lx1, lx2]);
  const curLy2 = interpolate(lineP, [0, 1], [ly1, ly2]);

  const imgW = 1080 * curZoom;
  const imgH = 1920 * curZoom;
  const imgLeft = radius - focusX * curZoom;
  const imgTop = radius - focusY * curZoom;
  const loupeScale = interpolate(loupeP, [0, 1], [0.68, 1.0]);

  return (
    <AbsoluteFill style={{pointerEvents: 'none', zIndex, opacity: exitFade}}>
      {/* SVG 锚点环 + 虚线牵引线 */}
      <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{position: 'absolute', inset: 0, overflow: 'visible'}}>
        {/* 目标锚点外环柔和展开 */}
        <circle
          cx={screenFx}
          cy={screenFy}
          r={ringR * interpolate(ringP, [0, 1], [1.45, 1.0])}
          fill="rgba(255,228,77,0.12)"
          stroke={VOX_COLORS.highlightYellow}
          strokeWidth={5}
          opacity={ringP}
          style={{filter: 'drop-shadow(0 2px 6px rgba(0,0,0,0.6))'}}
        />
        <circle
          cx={screenFx}
          cy={screenFy}
          r={10}
          fill={accentColor}
          stroke="#FFFFFF"
          strokeWidth={3.5}
          opacity={ringP}
        />
        {/* 虚线牵引线平滑延伸至放大镜边缘 */}
        {lineP > 0.01 && dist > ringR + radius + 16 && (
          <line
            x1={lx1}
            y1={ly1}
            x2={curLx2}
            y2={curLy2}
            stroke={VOX_COLORS.highlightYellow}
            strokeWidth={5}
            strokeDasharray="12 9"
            strokeLinecap="round"
            style={{filter: 'drop-shadow(0 2px 5px rgba(0,0,0,0.65))'}}
          />
        )}
      </svg>

      {/* 圆形光学放大镜镜片 */}
      {loupeP > 0.01 && (
        <div
          style={{
            position: 'absolute',
            left: cx - radius,
            top: cy - radius,
            width: radius * 2,
            height: radius * 2,
            borderRadius: '50%',
            overflow: 'hidden',
            border: '8px solid #F6F2E7',
            outline: `4px solid ${accentColor}`,
            outlineOffset: -1,
            boxShadow: '0 14px 36px rgba(0,0,0,0.52), 0 4px 10px rgba(0,0,0,0.34)',
            backgroundColor: '#141518',
            opacity: clamp01(loupeP * 1.4),
            transform: `scale(${loupeScale})`,
            transformOrigin: 'center center',
          }}
        >
          <Img
            src={staticFile(src)}
            style={{
              position: 'absolute',
              left: imgLeft,
              top: imgTop,
              width: imgW,
              height: imgH,
              maxWidth: 'none',
              maxHeight: 'none',
            }}
          />
          {/* 柔和光学玻璃反光弧 */}
          <div
            style={{
              position: 'absolute',
              inset: 0,
              borderRadius: '50%',
              background:
                'radial-gradient(circle at 28% 24%, rgba(255,255,255,0.22) 0%, rgba(255,255,255,0.04) 36%, rgba(0,0,0,0.18) 100%)',
              pointerEvents: 'none',
            }}
          />
          {/* 镜内十字准星细线（有 overlayText 时让位给中心读数） */}
          {!overlayText && (
            <svg
              width={radius * 2}
              height={radius * 2}
              viewBox={`0 0 ${radius * 2} ${radius * 2}`}
              style={{position: 'absolute', inset: 0, opacity: 0.45}}
            >
              <line x1={radius - 16} y1={radius} x2={radius + 16} y2={radius} stroke="#FFE44D" strokeWidth={2.5} />
              <line x1={radius} y1={radius - 16} x2={radius} y2={radius + 16} stroke="#FFE44D" strokeWidth={2.5} />
            </svg>
          )}
          {/* 可选镜内 LED / 关键数字清晰叠显（用于实拍空白仪表盘/屏幕） */}
          {overlayText && (
            <div
              style={{
                position: 'absolute',
                inset: 0,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                backgroundColor: 'rgba(18,4,4,0.22)',
                pointerEvents: 'none',
              }}
            >
              <span
                style={{
                  fontFamily: 'Consolas, "Courier New", monospace',
                  fontWeight: 900,
                  fontSize: Math.round(radius * 0.56),
                  letterSpacing: 1,
                  color: overlayColor,
                  textShadow: `0 0 22px ${overlayColor}, 0 2px 10px rgba(0,0,0,0.85)`,
                  opacity: easeOutCubic(progress(frame, enterAt + 12, 10)),
                }}
              >
                {overlayText}
              </span>
            </div>
          )}
        </div>
      )}

      {/* 放大镜下方暖纸档案标签 */}
      {label && labelP > 0.01 && (
        <div
          style={{
            position: 'absolute',
            left: Math.min(Math.max(36, cx - 178), 690),
            top: cy + radius + 16,
            width: 356,
            display: 'flex',
            justifyContent: 'center',
            opacity: labelP,
            transform: `translateY(${(1 - labelP) * 12}px)`,
          }}
        >
          <div
            style={{
              backgroundColor: '#F6F2E7',
              color: VOX_COLORS.ink,
              borderLeft: `7px solid ${accentColor}`,
              border: '1.5px solid rgba(20,18,16,0.16)',
              borderLeftWidth: 7,
              borderLeftColor: accentColor,
              padding: '8px 18px',
              borderRadius: '2px 6px 6px 2px',
              boxShadow: '3px 5px 0 rgba(0,0,0,0.22), 0 10px 22px rgba(0,0,0,0.34)',
              fontFamily: 'NotoSC, sans-serif',
              fontWeight: 900,
              fontSize: 26,
              letterSpacing: 0.8,
              whiteSpace: 'nowrap',
            }}
          >
            {label}
          </div>
        </div>
      )}
    </AbsoluteFill>
  );
};

export const EditorialHeader: React.FC<{
  label: string;
  index: number;
  total: number;
  theme: 'warm' | 'dark';
  accentColor?: string;
  badgeText?: string;
  shotProgress?: number;
  showChrome?: boolean;
  aiBadge?: boolean;
}> = ({
  label,
  index,
  total,
  theme,
  accentColor = VOX_COLORS.vermilion,
  badgeText = 'AI 生成 · 故事虚构',
  shotProgress,
  showChrome = true,
  aiBadge = true,
}) => {
  const frame = useCurrentFrame();
  const enterP = easeOutCubic(progress(frame, 0, 8));
  const fg = theme === 'warm' ? VOX_COLORS.ink : VOX_COLORS.creamText;
  const fgSoft = theme === 'warm' ? VOX_COLORS.inkSoft : VOX_COLORS.creamSoft;
  const rule = theme === 'warm' ? VOX_COLORS.mutedRuleWarm : VOX_COLORS.mutedRuleDark;
  const progPct = shotProgress !== undefined ? clamp01(shotProgress) * 100 : 0;
  const badgeStyle: React.CSSProperties = {
    fontFamily: 'NotoSC, sans-serif',
    fontWeight: 600,
    fontSize: 21,
    letterSpacing: 1,
    color: fgSoft,
    opacity: 0.78,
    textShadow: theme === 'dark' ? '0 2px 6px rgba(0,0,0,0.75)' : undefined,
  };
  if (!showChrome) {
    if (!aiBadge) return null;
    return (
      <div style={{position: 'absolute', left: 54, right: 54, top: 62, display: 'flex', justifyContent: 'flex-end', pointerEvents: 'none', zIndex: 20, opacity: enterP, transform: `translateY(${(1 - enterP) * -10}px)`}}>
        <span style={badgeStyle}>{badgeText}</span>
      </div>
    );
  }
  return (
    <div style={{position: 'absolute', left: 54, right: 54, top: 62, display: 'flex', flexDirection: 'column', gap: 10, pointerEvents: 'none', zIndex: 20, opacity: enterP, transform: `translateY(${(1 - enterP) * -10}px)`}}>
      <div style={{display: 'flex', alignItems: 'center', justifyContent: 'space-between'}}>
        <div style={{display: 'flex', alignItems: 'center', gap: 12}}>
          <div style={{width: 9, height: 22, backgroundColor: accentColor, borderRadius: 2}} />
          <span style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 800, fontSize: 26, letterSpacing: 3, color: fg, textShadow: theme === 'dark' ? '0 2px 8px rgba(0,0,0,0.75)' : undefined}}>
            {label}
          </span>
        </div>
        <div style={{display: 'flex', alignItems: 'center', gap: 18}}>
          {aiBadge && <span style={badgeStyle}>{badgeText}</span>}
          <span style={{fontFamily: 'Consolas, monospace', fontWeight: 700, fontSize: 24, color: fgSoft, paddingLeft: 14, borderLeft: `2px solid ${rule}`}}>
            {`${String(index).padStart(2, '0')} / ${String(total).padStart(2, '0')}`}
          </span>
        </div>
      </div>
      <div style={{position: 'relative', height: 3, width: '100%', backgroundColor: rule, borderRadius: 2, overflow: 'hidden'}}>
        {shotProgress !== undefined && (
          <div
            style={{
              position: 'absolute',
              left: 0,
              top: 0,
              bottom: 0,
              width: `${progPct}%`,
              backgroundColor: accentColor,
              borderRadius: 2,
            }}
          />
        )}
      </div>
    </div>
  );
};

export const WashiTape: React.FC<{
  width?: number;
  height?: number;
  rotate?: number;
  color?: string;
  enterAt?: number;
  stickDur?: number;
  style?: React.CSSProperties;
}> = ({width = 148, height = 38, rotate = -8, color = 'rgba(232,218,186,0.78)', enterAt, stickDur = 8, style}) => {
  const frame = useCurrentFrame();
  if (enterAt !== undefined && frame < enterAt) return null;
  const p = enterAt !== undefined ? easeOutCubic(progress(frame, enterAt, stickDur)) : 1;
  return (
    <div
      style={{
        position: 'absolute',
        width,
        height,
        backgroundColor: color,
        transform: `rotate(${rotate}deg)`,
        clipPath: enterAt !== undefined ? `inset(0 ${(1 - p) * 100}% 0 0)` : undefined,
        opacity: enterAt !== undefined ? clamp01(0.4 + p * 0.6) : 1,
        boxShadow: '0 2px 5px rgba(0,0,0,0.16)',
        borderLeft: '2px dashed rgba(255,255,255,0.4)',
        borderRight: '2px dashed rgba(255,255,255,0.4)',
        pointerEvents: 'none',
        ...style,
      }}
    />
  );
};

export const TornPhotoCard: React.FC<{
  src: string;
  x: number;
  y: number;
  w: number;
  enterFrom?: number;
  enterDur?: number;
  slideFromX?: number;
  slideFromY?: number;
  rotate?: number;
  zoomFrom?: number;
  zoomTo?: number;
  zoomDur?: number;
  tape?: 'top-left' | 'top-right' | 'top-center' | 'both' | 'none';
  tapeColor?: string;
  jitterSeed?: string;
  zIndex?: number;
  style?: React.CSSProperties;
}> = ({
  src, x, y, w, enterFrom = 0, enterDur = 9, slideFromX = 0, slideFromY = 58,
  rotate = -0.8, zoomFrom = 1.0, zoomTo = 1.045, zoomDur = 60, tape = 'top-center',
  tapeColor, jitterSeed, zIndex = 2, style,
}) => {
  const frame = useCurrentFrame();
  const s = stepOf(frame, 2);
  const p = easeOutCubic(progress(frame, enterFrom, enterDur));
  const z = interpolate(frame, [enterFrom, enterFrom + Math.max(10, zoomDur)], [zoomFrom, zoomTo], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const j = jitterSeed ? seededMicroJitter(jitterSeed, s, 0.9, 0.25) : {x: 0, y: 0, r: 0};
  return (
    <div style={{position: 'absolute', left: x, top: y, width: w, opacity: clamp01(p * 1.6), transform: `translate(${(1 - p) * slideFromX + j.x}px, ${(1 - p) * slideFromY + j.y}px) rotate(${rotate + (1 - p) * (slideFromX >= 0 ? 2.4 : -2.4) + j.r}deg) scale(${z})`, filter: DUAL_SHADOW_PHOTO, zIndex, ...style}}>
      <Img src={staticFile(src)} style={{width: '100%', height: 'auto', display: 'block'}} />
      {tape === 'top-center' && <WashiTape color={tapeColor} rotate={-2} style={{top: -10, left: '50%', marginLeft: -74}} />}
      {(tape === 'top-left' || tape === 'both') && <WashiTape width={126} height={34} color={tapeColor} rotate={-26} style={{top: 4, left: -18}} />}
      {(tape === 'top-right' || tape === 'both') && <WashiTape width={126} height={34} color={tapeColor} rotate={24} style={{top: 6, right: -18}} />}
    </div>
  );
};

export const PropSticker: React.FC<{
  src: string; x: number; y: number; w?: number; h?: number; enterAt?: number;
  rotate?: number; popScale?: number; jitterSeed?: string; bounceFreq?: number;
  bounceAmp?: number; zIndex?: number; grayscale?: number; style?: React.CSSProperties;
}> = ({src, x, y, w, h, enterAt = 0, rotate = 0, popScale = 1.24, jitterSeed, bounceFreq = 0, bounceAmp = 0, zIndex = 6, grayscale = 0, style}) => {
  const frame = useCurrentFrame();
  if (frame < enterAt) return null;
  const s = stepOf(frame, 2);
  const local = s - stepOf(enterAt, 2);
  const scale = local <= 0 ? popScale : interpolate(easeOutBack(clamp01((frame - enterAt) / 6)), [0, 1], [popScale, 1.0]);
  const j = jitterSeed ? seededMicroJitter(jitterSeed, s, 1.1, 0.55) : {x: 0, y: 0, r: 0};
  const pulse = bounceFreq > 0 && bounceAmp > 0 ? 1 + Math.abs(Math.sin((local / 25) * Math.PI * bounceFreq)) * bounceAmp : 1;
  return (
    <div style={{position: 'absolute', left: x, top: y, width: w, height: h, transform: `translate(${j.x}px, ${j.y}px) rotate(${rotate + j.r}deg) scale(${scale * pulse})`, filter: `${grayscale > 0 ? `grayscale(${grayscale}) ` : ''}${DUAL_SHADOW_STICKER}`, zIndex, pointerEvents: 'none', ...style}}>
      <Img src={staticFile(src)} style={{width: w ? '100%' : 'auto', height: h ? '100%' : 'auto', display: 'block', objectFit: 'contain'}} />
    </div>
  );
};

export const StampTitle: React.FC<{
  text: string; subTag?: string; x?: number; y?: number; enterAt?: number; size?: number;
  theme?: 'warm' | 'dark'; accentColor?: string; align?: 'left' | 'center' | 'right'; maxWidth?: number; zIndex?: number;
}> = ({text, subTag, x = 60, y = 148, enterAt = 2, size = 128, theme = 'warm', accentColor = VOX_COLORS.vermilion, align = 'left', maxWidth = 960, zIndex = 12}) => {
  const frame = useCurrentFrame();
  if (frame < enterAt) return null;
  const elapsed = frame - enterAt;
  const scale = elapsed === 0 ? 1.26 : elapsed === 1 ? 1.08 : 1.0;
  const shakeX = elapsed === 0 ? -7 : elapsed === 1 ? 5 : elapsed === 2 ? -2 : 0;
  const barProg = easeOutCubic(progress(frame, enterAt + 2, 8));
  const fg = theme === 'warm' ? VOX_COLORS.ink : VOX_COLORS.creamText;
  return (
    <div style={{position: 'absolute', left: x, top: y, width: maxWidth, textAlign: align, transform: `translateX(${shakeX}px) scale(${scale})`, zIndex, pointerEvents: 'none'}}>
      <div style={{display: 'inline-block', position: 'relative', padding: '0 8px'}}>
        <div style={{position: 'absolute', left: 0, bottom: 8, height: Math.max(18, Math.round(size * 0.16)), width: `${barProg * 100}%`, backgroundColor: accentColor, opacity: 0.9, transform: 'skewX(-10deg)', zIndex: -1}} />
        <span style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: size, lineHeight: 1.06, letterSpacing: -2, color: fg}}>{text}</span>
      </div>
      {subTag && (
        <div style={{marginTop: 12, display: 'flex', justifyContent: align === 'center' ? 'center' : align === 'right' ? 'flex-end' : 'flex-start'}}>
          <span style={{display: 'inline-block', fontFamily: 'NotoSC, sans-serif', fontWeight: 700, fontSize: 30, letterSpacing: 3, color: theme === 'warm' ? VOX_COLORS.creamText : VOX_COLORS.ink, backgroundColor: theme === 'warm' ? VOX_COLORS.ink : VOX_COLORS.highlightYellow, padding: '6px 20px', borderRadius: 3}}>{subTag}</span>
        </div>
      )}
    </div>
  );
};

export const HighlighterSwipe: React.FC<{
  text: string; x?: number; y?: number; enterAt?: number; color?: string;
  textColor?: string; size?: number; rotate?: number; zIndex?: number; style?: React.CSSProperties;
}> = ({text, x, y, enterAt = 0, color = VOX_COLORS.highlightYellow, textColor = VOX_COLORS.ink, size = 40, rotate = -1.2, zIndex = 14, style}) => {
  const frame = useCurrentFrame();
  if (frame < enterAt) return null;
  const p = easeOutCubic(progress(frame, enterAt, 8));
  return (
    <div style={{position: x !== undefined || y !== undefined ? 'absolute' : 'relative', left: x, top: y, display: 'inline-block', transform: `rotate(${rotate}deg)`, zIndex, ...style}}>
      <div style={{position: 'relative', display: 'inline-block', padding: '8px 22px', overflow: 'hidden'}}>
        <div style={{position: 'absolute', left: 0, top: 0, bottom: 0, width: `${p * 100}%`, backgroundColor: color, transform: 'skewX(-6deg)', boxShadow: '3px 4px 12px rgba(0,0,0,0.28)'}} />
        <span style={{position: 'relative', fontFamily: 'NotoSC, sans-serif', fontWeight: 900, fontSize: size, letterSpacing: 1.5, color: textColor, opacity: clamp01(p * 1.9), whiteSpace: 'nowrap'}}>{text}</span>
      </div>
    </div>
  );
};

export const HandDrawnSvg: React.FC<{
  kind: 'circle' | 'arrow' | 'underline' | 'cross' | 'check';
  x: number; y: number; w: number; h: number; enterAt?: number; drawDur?: number;
  color?: string; strokeWidth?: number; rotate?: number; flipX?: boolean; zIndex?: number;
}> = ({kind, x, y, w, h, enterAt = 0, drawDur = 12, color = VOX_COLORS.vermilion, strokeWidth = 8, rotate = 0, flipX = false, zIndex = 13}) => {
  const frame = useCurrentFrame();
  if (frame < enterAt) return null;
  const p = easeOutCubic(progress(frame, enterAt, Math.max(6, drawDur)));
  const len = 1000;
  const dashOffset = len * (1 - p);
  return (
    <svg width={w} height={h} viewBox="0 0 200 200" preserveAspectRatio="none" style={{position: 'absolute', left: x, top: y, transform: `rotate(${rotate}deg) scaleX(${flipX ? -1 : 1})`, overflow: 'visible', pointerEvents: 'none', zIndex, filter: 'drop-shadow(1px 3px 4px rgba(0,0,0,0.45))'}}>
      {kind === 'circle' && <path d="M 106 16 C 162 12, 190 54, 186 104 C 182 158, 144 188, 92 184 C 36 180, 12 142, 16 90 C 20 38, 62 18, 118 22" fill="none" stroke={color} strokeWidth={strokeWidth} strokeLinecap="round" pathLength={len} strokeDasharray={len} strokeDashoffset={dashOffset} />}
      {kind === 'arrow' && (<><path d="M 18 164 C 46 92, 98 54, 174 44" fill="none" stroke={color} strokeWidth={strokeWidth} strokeLinecap="round" pathLength={len} strokeDasharray={len} strokeDashoffset={dashOffset} />{p > 0.65 && <path d="M 142 20 L 178 44 L 146 76" fill="none" stroke={color} strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round" pathLength={len} strokeDasharray={len} strokeDashoffset={len * (1 - clamp01((p - 0.65) / 0.35))} />}</>)}
      {kind === 'underline' && (<><path d="M 8 88 C 66 74, 136 82, 192 72" fill="none" stroke={color} strokeWidth={strokeWidth} strokeLinecap="round" pathLength={len} strokeDasharray={len} strokeDashoffset={dashOffset} /><path d="M 18 128 C 76 116, 128 124, 182 114" fill="none" stroke={color} strokeWidth={strokeWidth * 0.72} strokeLinecap="round" pathLength={len} strokeDasharray={len} strokeDashoffset={len * (1 - clamp01((p - 0.25) / 0.75))} /></>)}
      {kind === 'cross' && (<><path d="M 28 30 L 174 172" fill="none" stroke={color} strokeWidth={strokeWidth} strokeLinecap="round" pathLength={len} strokeDasharray={len} strokeDashoffset={len * (1 - clamp01(p / 0.55))} /><path d="M 172 28 L 28 172" fill="none" stroke={color} strokeWidth={strokeWidth} strokeLinecap="round" pathLength={len} strokeDasharray={len} strokeDashoffset={len * (1 - clamp01((p - 0.4) / 0.6))} /></>)}
      {kind === 'check' && <path d="M 24 106 L 78 162 L 178 36" fill="none" stroke={color} strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round" pathLength={len} strokeDasharray={len} strokeDashoffset={dashOffset} />}
    </svg>
  );
};

export const SafeEditorialCaption: React.FC<{text: string; theme: 'warm' | 'dark'; bottom?: number}> = ({text, theme, bottom = 295}) => (
  <div style={{position: 'absolute', left: 64, right: 64, bottom: Math.max(285, bottom), display: 'flex', justifyContent: 'center', pointerEvents: 'none', zIndex: 25}}>
    <div style={{backgroundColor: theme === 'warm' ? 'rgba(20,18,16,0.90)' : 'rgba(245,213,71,0.96)', color: theme === 'warm' ? VOX_COLORS.creamText : VOX_COLORS.ink, padding: '18px 34px', borderRadius: 6, transform: 'rotate(-0.45deg)', boxShadow: '3px 6px 0 rgba(0,0,0,0.22), 0 12px 26px rgba(0,0,0,0.28)', maxWidth: 940, textAlign: 'center'}}>
      <div style={{fontFamily: 'NotoSC, sans-serif', fontWeight: 800, fontSize: 44, lineHeight: 1.38, letterSpacing: 1.2, whiteSpace: 'pre-line'}}>{text}</div>
    </div>
  </div>
);

export const TearWipeTransition: React.FC<{color?: string; durationInFrames?: number}> = ({color = '#141518', durationInFrames = 8}) => {
  const frame = useCurrentFrame();
  if (frame >= durationInFrames) return null;
  const tx = interpolate(easeOutCubic(frame / durationInFrames), [0, 0.45, 1], [-1200, 0, 1200]);
  return (
    <AbsoluteFill style={{pointerEvents: 'none', zIndex: 42, overflow: 'hidden'}}>
      <div style={{position: 'absolute', top: -80, bottom: -80, left: -100, width: 1280, backgroundColor: color, transform: `translateX(${tx}px) skewX(-8deg)`, boxShadow: '0 0 36px rgba(0,0,0,0.5)'}}>
        <div style={{position: 'absolute', left: 0, top: 0, bottom: 0, width: 16, backgroundColor: VOX_COLORS.highlightYellow}} />
        <div style={{position: 'absolute', right: 0, top: 0, bottom: 0, width: 16, backgroundColor: VOX_COLORS.highlightYellow}} />
      </div>
    </AbsoluteFill>
  );
};

/** 柔和滑入过渡（v4.6 护眼稳态版：移除高频白色速度线与生硬强闪） */
export const WhipTransition: React.FC<{direction?: 'left' | 'up'; durationInFrames?: number}> = ({
  direction = 'left',
  durationInFrames = 6,
}) => {
  const frame = useCurrentFrame();
  if (frame >= durationInFrames) return null;
  const p = easeOutCubic(frame / durationInFrames);
  const fade = (1 - p) * 0.34;
  return (
    <AbsoluteFill style={{pointerEvents: 'none', zIndex: 44, overflow: 'hidden'}}>
      <div
        style={{
          position: 'absolute',
          inset: 0,
          background:
            direction === 'up'
              ? `linear-gradient(180deg, rgba(14,15,18,${fade * 0.6}) 0%, rgba(14,15,18,${fade}) 100%)`
              : `linear-gradient(90deg, rgba(14,15,18,${fade}) 0%, rgba(14,15,18,${fade * 0.4}) 100%)`,
        }}
      />
    </AbsoluteFill>
  );
};

/** 柔和纸媒卡片滑入遮罩转场 */
export const PaperSlideTransition: React.FC<{color?: string; durationInFrames?: number}> = ({
  color = '#F3EDE0',
  durationInFrames = 10,
}) => {
  const frame = useCurrentFrame();
  if (frame >= durationInFrames) return null;
  const p = easeInOutCubic(frame / durationInFrames);
  const tx = interpolate(p, [0, 0.45, 1], [1160, 0, -1240]);
  return (
    <AbsoluteFill style={{pointerEvents: 'none', zIndex: 43, overflow: 'hidden'}}>
      <div
        style={{
          position: 'absolute',
          top: -40,
          bottom: -40,
          left: -80,
          width: 1240,
          backgroundColor: color,
          transform: `translateX(${tx}px)`,
          boxShadow: '-8px 0 24px rgba(0,0,0,0.28), 8px 0 24px rgba(0,0,0,0.28)',
          borderLeft: `10px solid ${VOX_COLORS.vermilion}`,
          borderRight: `10px solid ${VOX_COLORS.ink}`,
        }}
      />
    </AbsoluteFill>
  );
};

export const SfxCue: React.FC<{src: string; at: number; volume?: number; durationInFrames?: number; totalFrames?: number}> = ({
  src, at, volume = 0.34, durationInFrames = 14, totalFrames = 900,
}) => {
  const start = Math.max(0, Math.floor(at));
  const safeDur = Math.max(1, Math.min(durationInFrames, totalFrames - start));
  if (start >= totalFrames) return null;
  return (
    <Sequence from={start} durationInFrames={safeDur} layout="none">
      <Audio src={staticFile(src)} volume={volume} />
    </Sequence>
  );
};

/* ============================================================================
 * v4.8 元素级动效原语（全部为可选字段，未声明时旧渲染路径逐像素不变）
 *
 * - DepthParallaxStage.layerMotion：bg / mid / fg 三层各自独立关键帧（位移+缩放+旋转）
 * - PaperMaskWipe：纸片遮罩撕裂揭示转场（方向 / 时长 / 边缘粗糙度）
 * - VoxPropLayer：透明道具沿路径滑入定点（缓动 + 投影变化，落位误差 0px）
 * - MatchCutObject：相邻两镜同一物体同位置同尺寸的匹配剪辑
 * ========================================================================== */

export interface LayerKeyframes {
  from?: {x?: number; y?: number; scale?: number; rotate?: number};
  to?: {x?: number; y?: number; scale?: number; rotate?: number};
  ease?: 'linear' | 'out' | 'inOut';
  startAt?: number;
  dur?: number;
}

export interface VoxLayerMotionSpec {
  bg?: LayerKeyframes;
  mid?: LayerKeyframes & {src?: string};
  fg?: LayerKeyframes;
}

export interface VoxPropSpec {
  src: string;
  /** 落位中心点（画布坐标，1080x1920） */
  x: number;
  y: number;
  /** 落位宽度；height 省略时按图片原比例 */
  w: number;
  h?: number;
  enterAt?: number;
  /** 滑入帧数，默认 8（6–10 为推荐区间） */
  dur?: number;
  /** 直线滑入的起点偏移（相对落位点）与初始旋转/缩放 */
  from?: {x?: number; y?: number; rotate?: number; scale?: number};
  /** 折线路径（绝对中心点坐标）；末点强制等于 (x, y)，保证落位无误差 */
  path?: Array<[number, number]>;
  rotate?: number;
  ease?: 'linear' | 'out' | 'inOut';
  /** 投影变化：模糊半径 from→to（px），默认 3→12 */
  shadow?: {from?: number; to?: number};
  zIndex?: number;
  opacity?: number;
}

export interface VoxWipeSpec {
  direction?: 'left' | 'right' | 'up' | 'down';
  shape?: 'torn' | 'rect';
  durationFrames?: number;
  color?: string;
  /** 撕裂边缘粗糙度（px），默认 14；shape='rect' 时忽略 */
  edgeRoughness?: number;
  seed?: string;
}

export interface VoxMatchCutSpec {
  matchId: string;
  src: string;
  /** 两镜必须使用同一 rect：[x, y, w, h]（左上角原点） */
  rect: [number, number, number, number];
  enterAt?: number;
  rotate?: number;
  shadow?: boolean;
  zIndex?: number;
}

const evalLayerKeyframes = (frame: number, durationFrames: number, m: LayerKeyframes) => {
  const start = Math.max(0, m.startAt ?? 0);
  const dur = Math.max(1, m.dur ?? Math.max(1, durationFrames - start));
  const raw = clamp01((frame - start) / dur);
  const p = m.ease === 'linear' ? raw : m.ease === 'inOut' ? easeInOutCubic(raw) : easeOutCubic(raw);
  const f = m.from ?? {};
  const t = m.to ?? {};
  return {
    x: interpolate(p, [0, 1], [f.x ?? 0, t.x ?? 0]),
    y: interpolate(p, [0, 1], [f.y ?? 0, t.y ?? 0]),
    scale: interpolate(p, [0, 1], [f.scale ?? 1, t.scale ?? 1]),
    rotate: interpolate(p, [0, 1], [f.rotate ?? 0, t.rotate ?? 0]),
  };
};

/** 稳定字符串哈希（SVG filter/clip id 用） */
const stableHash = (s: string): number => {
  let h = 5381;
  for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0;
  return Math.abs(h);
};

/**
 * 纸片遮罩撕裂揭示转场：第 0 帧满覆盖（无黑帧），沿 direction 撕开退去。
 * v4.10：多尺度撕口（粗梳齿 + 中齿 + 纸纤维）、纸边投影 + 亮纤维边 + 细纸纹；
 * 运动改近线性（原 easeInOutCubic 前 1/3 行程几乎不动，观感是纯色闪）。
 * v4.11：修 right/down 方向反转（原第 0 帧无覆盖、随后反向扑入）与 down 多边形闭合边写错
 * （底边闭到 W+PAD，底部一条永不退去）。left/up 路径与像素输出不变。
 */
export const PaperMaskWipe: React.FC<VoxWipeSpec> = ({
  direction = 'left',
  shape = 'torn',
  durationFrames = 10,
  color = '#F3EDE0',
  edgeRoughness = 14,
  seed = 'paper-mask-wipe',
}) => {
  const frame = useCurrentFrame();
  if (frame >= durationFrames) return null;
  const t = clamp01(frame / Math.max(1, durationFrames - 1));
  // pow(0.85)：帧 1 就能看到撕口移动，末帧退净，不留残条
  const p = Math.pow(t, 0.85);
  const W = 1080;
  const H = 1920;
  const PAD = 260;
  const rough = shape === 'rect' ? 0 : Math.max(0, edgeRoughness);
  const tail = Math.max(8, rough);
  const horizontal = direction === 'left' || direction === 'right';
  const span = horizontal ? W : H; // 撕口推进方向上的跨度
  const travel = span + 2 * tail;
  // p=0 → 满覆盖；p=1 → 完全退去。left/up 的纸面留在左/上侧（覆盖区 x≤edge / y≤edge），
  // right/down 留在右/下侧（覆盖区 x≥edge / y≥edge），两种覆盖方向相反，edge 行程也必须相反。
  const edge = direction === 'right' || direction === 'down'
    ? -tail + travel * p
    : -tail + travel * (1 - p);
  const samples = rough === 0 ? 2 : 96;
  const lobes = 2 + Math.floor(random(`${seed}-lobes`) * 3); // 2..4 个大撕口
  const phase = random(`${seed}-phase`) * Math.PI * 2;
  // 2–3 处更深的三角撕口，让边界不是一条均匀波浪
  const notchCount = rough === 0 ? 0 : 2 + Math.floor(random(`${seed}-notch-n`) * 2);
  const notches = Array.from({length: notchCount}, (_, k) => ({
    at: 0.08 + random(`${seed}-notch-at-${k}`) * 0.84,
    w: 0.012 + random(`${seed}-notch-w-${k}`) * 0.018,
    d: 0.55 + random(`${seed}-notch-d-${k}`) * 0.55,
  }));
  const jitterAt = (i: number): number => {
    if (rough === 0) return 0;
    const u = i / Math.max(1, samples - 1);
    const coarse =
      Math.sin(u * Math.PI * 2 * lobes + phase) * 0.62 +
      Math.sin(u * Math.PI * 2 * (lobes * 2 + 1) + phase * 1.7) * 0.26;
    const mid = (random(`${seed}-mid-${Math.floor(i / 3)}`) - 0.5) * 0.55;
    const fine = (random(`${seed}-fine-${i}`) - 0.5) * 0.42;
    let notch = 0;
    for (const n of notches) {
      const dx = Math.abs(u - n.at) / n.w;
      if (dx < 1) notch -= n.d * (1 - dx);
    }
    return (coarse + mid + fine + notch) * rough;
  };
  const pts: Array<[number, number]> = [];
  for (let i = 0; i < samples; i++) {
    const u = samples === 1 ? 0 : i / (samples - 1);
    if (horizontal) pts.push([edge + jitterAt(i), -PAD + (H + 2 * PAD) * u]);
    else pts.push([W + PAD - (W + 2 * PAD) * u, edge + jitterAt(i)]);
  }
  const first = pts[0];
  const last = pts[pts.length - 1];
  let d: string;
  if (direction === 'left') {
    d = `M ${-PAD} ${-PAD} L ${first[0].toFixed(1)} ${first[1].toFixed(1)} ` +
      pts.slice(1).map((q) => `L ${q[0].toFixed(1)} ${q[1].toFixed(1)}`).join(' ') +
      ` L ${-PAD} ${H + PAD} Z`;
  } else if (direction === 'right') {
    d = `M ${W + PAD} ${-PAD} L ${first[0].toFixed(1)} ${first[1].toFixed(1)} ` +
      pts.slice(1).map((q) => `L ${q[0].toFixed(1)} ${q[1].toFixed(1)}`).join(' ') +
      ` L ${W + PAD} ${H + PAD} Z`;
  } else if (direction === 'up') {
    d = `M ${-PAD} ${-PAD} L ${W + PAD} ${-PAD} L ${first[0].toFixed(1)} ${first[1].toFixed(1)} ` +
      pts.slice(1).map((q) => `L ${q[0].toFixed(1)} ${q[1].toFixed(1)}`).join(' ') +
      ` L ${-PAD} ${last[1].toFixed(1)} Z`;
  } else {
    d = `M ${-PAD} ${H + PAD} L ${W + PAD} ${H + PAD} L ${first[0].toFixed(1)} ${first[1].toFixed(1)} ` +
      pts.slice(1).map((q) => `L ${q[0].toFixed(1)} ${q[1].toFixed(1)}`).join(' ') +
      ` L ${-PAD} ${last[1].toFixed(1)} Z`;
  }
  const rim = `M ${pts.map((q) => `${q[0].toFixed(1)} ${q[1].toFixed(1)}`).join(' L ')}`;
  const shadowDx = direction === 'left' ? 9 : direction === 'right' ? -9 : 0;
  const shadowDy = direction === 'up' ? 9 : direction === 'down' ? -9 : 0;
  const uid = `wipe${stableHash(seed)}x${Math.round(rough)}`;
  return (
    <AbsoluteFill style={{pointerEvents: 'none', zIndex: 46, overflow: 'hidden'}}>
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} style={{position: 'absolute', inset: 0, display: 'block'}}>
        <defs>
          <filter id={`${uid}-shadow`} x="-20%" y="-20%" width="140%" height="140%">
            <feGaussianBlur stdDeviation="7" />
          </filter>
          <filter id={`${uid}-grain`} x="0" y="0" width="100%" height="100%">
            <feTurbulence type="fractalNoise" baseFrequency="0.85" numOctaves="2" seed={stableHash(seed) % 997} result="n" />
            <feColorMatrix
              in="n"
              type="matrix"
              values="0 0 0 0 0.10  0 0 0 0 0.09  0 0 0 0 0.08  0.55 0.55 0.55 0 0"
            />
          </filter>
          <clipPath id={`${uid}-clip`}>
            <path d={d} />
          </clipPath>
        </defs>
        {/* 撕口投在下一层画面上的软影 */}
        <g transform={`translate(${shadowDx} ${shadowDy})`} filter={`url(#${uid}-shadow)`} opacity={0.42}>
          <path d={rim} fill="none" stroke="rgba(14,12,10,0.55)" strokeWidth={22} strokeLinecap="round" />
        </g>
        <path d={d} fill={color} />
        {/* 细纸纹（只在纸面内，浅到不改变纸色观感） */}
        <rect x={0} y={0} width={W} height={H} filter={`url(#${uid}-grain)`} clipPath={`url(#${uid}-clip)`} opacity={0.13} />
        {/* 撕口内侧的压痕暗面 */}
        <path d={rim} fill="none" stroke="rgba(20,16,12,0.10)" strokeWidth={34} />
        {/* 亮纤维边 */}
        <path d={rim} fill="none" stroke="rgba(255,251,242,0.85)" strokeWidth={2.2} />
      </svg>
    </AbsoluteFill>
  );
};

const polylineAt = (points: Array<[number, number]>, p: number): [number, number] => {
  if (points.length === 0) return [0, 0];
  if (points.length === 1) return points[0];
  const lens: number[] = [];
  let total = 0;
  for (let i = 1; i < points.length; i++) {
    const l = Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);
    lens.push(l);
    total += l;
  }
  if (total <= 0) return points[points.length - 1];
  let target = clamp01(p) * total;
  for (let i = 0; i < lens.length; i++) {
    if (target <= lens[i] || i === lens.length - 1) {
      const local = lens[i] <= 0 ? 1 : clamp01(target / lens[i]);
      return [
        points[i][0] + (points[i + 1][0] - points[i][0]) * local,
        points[i][1] + (points[i + 1][1] - points[i][1]) * local,
      ];
    }
    target -= lens[i];
  }
  return points[points.length - 1];
};

/** 透明道具层：沿路径滑入并精确落位（末点强制等于目标中心） */
export const VoxPropLayer: React.FC<{items?: VoxPropSpec[]}> = ({items}) => {
  const frame = useCurrentFrame();
  if (!items || items.length === 0) return null;
  return (
    <>
      {items.map((it, i) => {
        const enterAt = Math.max(0, it.enterAt ?? 0);
        if (frame < enterAt) return null;
        const dur = Math.max(1, it.dur ?? 8);
        const raw = clamp01((frame - enterAt) / dur);
        const p = it.ease === 'linear' ? raw : it.ease === 'inOut' ? easeInOutCubic(raw) : easeOutCubic(raw);
        const atRest = frame >= enterAt + dur;
        let waypoints: Array<[number, number]>;
        if (it.path && it.path.length >= 2) {
          waypoints = it.path.map(([px, py]) => [px, py] as [number, number]);
          waypoints[waypoints.length - 1] = [it.x, it.y];
        } else {
          waypoints = [
            [it.x + (it.from?.x ?? 0), it.y + (it.from?.y ?? 0)],
            [it.x, it.y],
          ];
        }
        const [cx, cy] = atRest ? [it.x, it.y] : polylineAt(waypoints, p);
        const fromRot = it.from?.rotate ?? it.rotate ?? 0;
        const toRot = it.rotate ?? 0;
        const rot = atRest ? toRot : interpolate(p, [0, 1], [fromRot, toRot]);
        const sc = atRest ? 1 : interpolate(p, [0, 1], [it.from?.scale ?? 1, 1]);
        const shadowFrom = it.shadow?.from ?? 3;
        const shadowTo = it.shadow?.to ?? 12;
        const blur = atRest ? shadowTo : interpolate(p, [0, 1], [shadowFrom, shadowTo]);
        const shadowY = Math.round(blur * 0.55) + 2;
        return (
          <Img
            key={`prop-${i}`}
            src={staticFile(it.src)}
            style={{
              position: 'absolute',
              left: it.x,
              top: it.y,
              width: it.w,
              height: it.h,
              opacity: it.opacity ?? 1,
              transform: `translate(-50%, -50%) translate(${(cx - it.x).toFixed(2)}px, ${(cy - it.y).toFixed(2)}px) rotate(${rot.toFixed(3)}deg) scale(${sc.toFixed(4)})`,
              transformOrigin: 'center center',
              filter: `drop-shadow(2px ${shadowY}px ${blur.toFixed(1)}px rgba(0,0,0,0.32))`,
              zIndex: it.zIndex ?? 11,
              pointerEvents: 'none',
            }}
          />
        );
      })}
    </>
  );
};

/** 匹配剪辑物体：两镜在完全相同 rect 上渲染同一物体，构图在剪切点连续 */
export const MatchCutObject: React.FC<{spec: VoxMatchCutSpec}> = ({spec}) => {
  const frame = useCurrentFrame();
  if (frame < (spec.enterAt ?? 0)) return null;
  const [x, y, w, h] = spec.rect;
  return (
    <Img
      src={staticFile(spec.src)}
      style={{
        position: 'absolute',
        left: x,
        top: y,
        width: w,
        height: h,
        objectFit: 'contain',
        transform: spec.rotate ? `rotate(${spec.rotate}deg)` : undefined,
        transformOrigin: 'center center',
        filter: spec.shadow === false ? undefined : 'drop-shadow(4px 8px 14px rgba(0,0,0,0.32))',
        zIndex: spec.zIndex ?? 12,
        pointerEvents: 'none',
      }}
    />
  );
};

/* ============================================================================
 * v4.9 元素级动效原语 · 第二批（全部可选，未声明 = 旧渲染路径逐像素不变）
 *
 * - VoxFlipCard：纸片绕轴翻面（正/反两张图，翻转中投影厚度随角度变化）
 * - VoxTilt3dSpec：图层 3D 倾斜抬升（DepthParallaxStage 的 tilt3d prop）
 * - VoxPeelReveal：局部撕角揭纸（露出下层；与 wipe 转场并存）
 * - VoxRackFocus：局部焦点转移（bbox 外模糊+降饱和，bbox 内保持清晰）
 * - VoxStampOverlay：通用砸章叠加（任意 kind，纸面压痕 + 可选 stamp_thud 拟音）
 * ========================================================================== */

export const VOX_TEMPLATE_VERSION = '4.11.0';

export interface VoxFlipSpec {
  frontSrc: string;
  backSrc: string;
  /** 卡片中心（画布坐标 1080×1920） */
  x: number;
  y: number;
  /** 卡片宽度（px） */
  w: number;
  /** 卡片高度；省略 = 与 w 相同（正方形），图标类素材建议直接给 h */
  h?: number;
  enterAt?: number;
  /** 翻转时长（帧），默认 16 */
  dur?: number;
  /** 翻转轴：y = 绕竖轴左右翻（默认）；x = 绕横轴上下翻 */
  axis?: 'y' | 'x';
  /** 视觉朝向：cw 顺时针 / ccw 逆时针，默认 cw */
  direction?: 'cw' | 'ccw';
  /** 目标角度，默认 180（正好翻到背面） */
  angle?: number;
  /** 翻面中向观众抬起的位移（px），默认 18 */
  lift?: number;
  /** 透视距离（px），默认 1400（越小透视越夸张） */
  perspective?: number;
  /** 卡片基础旋转角（deg），默认 0 */
  rotate?: number;
  /** 投影强度基数（px），默认 24；0 = 无投影。翻转中投影随 sin 角变化 */
  shadow?: number;
  ease?: 'linear' | 'out' | 'inOut';
  zIndex?: number;
}

/** 纸片绕轴翻面：第 0 帧只看得见 front，翻满后只看得见 back，中途投影厚度随角度变化 */
export const VoxFlipCard: React.FC<VoxFlipSpec> = ({
  frontSrc,
  backSrc,
  x,
  y,
  w,
  h,
  enterAt = 0,
  dur = 16,
  axis = 'y',
  direction = 'cw',
  angle = 180,
  lift = 18,
  perspective = 1400,
  rotate = 0,
  shadow = 24,
  ease = 'inOut',
  zIndex = 13,
}) => {
  const frame = useCurrentFrame();
  const start = Math.max(0, enterAt);
  if (frame < start) return null;
  const d = Math.max(1, dur);
  const raw = clamp01((frame - start) / d);
  const p = ease === 'linear' ? raw : ease === 'out' ? easeOutCubic(raw) : easeInOutCubic(raw);
  const rot = p * angle * (direction === 'ccw' ? -1 : 1);
  const bell = Math.sin(raw * Math.PI);
  const cardH = h ?? w;
  const dy = 8 + bell * shadow * 0.6;
  const blur = shadow * 0.25 + bell * shadow;
  const shadowOp = 0.28 + bell * 0.2;
  const spin = axis === 'y' ? `rotateY(${rot.toFixed(3)}deg)` : `rotateX(${rot.toFixed(3)}deg)`;
  const face: React.CSSProperties = {
    position: 'absolute',
    inset: 0,
    width: '100%',
    height: '100%',
    objectFit: 'cover',
    backfaceVisibility: 'hidden',
    WebkitBackfaceVisibility: 'hidden',
  };
  const backFace: React.CSSProperties = {
    ...face,
    transform: axis === 'y' ? 'rotateY(180deg)' : 'rotateX(180deg)',
  };
  return (
    <div
      style={{
        position: 'absolute',
        left: x,
        top: y,
        width: w,
        height: cardH,
        transform: `translate(-50%, -50%) rotate(${rotate}deg)`,
        zIndex,
        pointerEvents: 'none',
      }}
    >
      {shadow > 0 && (
        <div
          style={{
            position: 'absolute',
            left: '4%',
            width: '92%',
            top: dy,
            height: cardH * 0.94,
            borderRadius: 12,
            backgroundColor: `rgba(6,8,12,${shadowOp.toFixed(3)})`,
            filter: `blur(${blur.toFixed(1)}px)`,
          }}
        />
      )}
      <div style={{position: 'absolute', inset: 0, perspective: `${perspective}px`}}>
        <div
          style={{
            position: 'absolute',
            inset: 0,
            transformStyle: 'preserve-3d',
            transform: `translateZ(${(bell * lift).toFixed(2)}px) ${spin}`,
          }}
        >
          <Img src={staticFile(frontSrc)} style={face} />
          <Img src={staticFile(backSrc)} style={backFace} />
        </div>
      </div>
    </div>
  );
};

export interface VoxTilt3dSpec {
  /** 作用层：默认 fg（前景纸片）；mid / bg 也可以单独抬升 */
  target?: 'fg' | 'mid' | 'bg';
  /** 目标 rotateX（deg），默认 8；正值=顶边后仰「从桌面抬起」 */
  rotateX?: number;
  /** 目标 rotateY（deg），默认 0 */
  rotateY?: number;
  /** 抬升位移（px，向上为正），默认 18 */
  lift?: number;
  /** 附加缩放，默认 1 */
  scale?: number;
  /** 起始帧，默认 0 */
  enterAt?: number;
  /** 抬升时长（帧），默认 14 */
  dur?: number;
  ease?: 'linear' | 'out' | 'inOut';
  /** 透视距离（px），默认 1400 */
  perspective?: number;
  /** 变换原点，默认 'center 78%'（以纸面下缘为支点抬起） */
  origin?: string;
}

export interface VoxPeelSpec {
  /** 撕开的角：默认 'br'（右下） */
  corner?: 'br' | 'bl' | 'tr' | 'tl';
  /** 最大撕开尺寸（px），默认 340 */
  size?: number;
  enterAt?: number;
  /** 撕开时长（帧），默认 18 */
  dur?: number;
  ease?: 'linear' | 'out' | 'inOut';
  /** 卷曲度 0..1，默认 1（越小翻片越平） */
  curl?: number;
  /** 纸背颜色，默认 '#F3EDE0' */
  color?: string;
  /** 露出的下层整帧图片（相对 active_story/）；省略则用 underColor 纯色 */
  underSrc?: string;
  /** 无 underSrc 时露出的底色，默认 '#0E0F12' */
  underColor?: string;
  /** 翻片投影模糊（px），默认 16；0 = 关闭 */
  shadow?: number;
  /** 折边粗糙度（px），默认 6；0 = 直线折边 */
  edgeRoughness?: number;
  /** 随机种子（同镜多实例请区分，避免折边纹理互相覆盖） */
  seed?: string;
  zIndex?: number;
}

/** 局部撕角揭纸：某一角从画面剥开露出下层，翻片带投影；与 wipe 转场并存 */
export const VoxPeelReveal: React.FC<VoxPeelSpec> = ({
  corner = 'br',
  size = 340,
  enterAt = 0,
  dur = 18,
  ease = 'inOut',
  curl = 1,
  color = '#F3EDE0',
  underSrc,
  underColor = '#0E0F12',
  shadow = 16,
  edgeRoughness = 6,
  seed = 'peel',
  zIndex = 13,
}) => {
  const frame = useCurrentFrame();
  const start = Math.max(0, enterAt);
  if (frame < start) return null;
  const d = Math.max(1, dur);
  const raw = clamp01((frame - start) / d);
  const p = ease === 'linear' ? raw : ease === 'out' ? easeOutCubic(raw) : easeInOutCubic(raw);
  const s = size * p;
  if (s < 1) return null;
  const W = 1080;
  const H = 1920;
  // 以右下角为基准坐标系计算几何，其它角靠 transform 镜像（下方素材不做镜像）
  const A: [number, number] = [W - s, H];
  const B: [number, number] = [W, H - s];
  const C: [number, number] = [W, H];
  const T: [number, number] = [W - s, H - s];
  const dx = B[0] - A[0];
  const dy = B[1] - A[1];
  const len = Math.hypot(dx, dy) || 1;
  const nx = -dy / len;
  const ny = dx / len;
  const rough = Math.max(0, edgeRoughness);
  const segs = rough > 0 ? 7 : 1;
  const jitter = (i: number) => (rough === 0 ? 0 : (random(`${seed}-fold-${i}`) - 0.5) * 2 * rough);
  let fold = '';
  for (let i = 0; i <= segs; i++) {
    const t = i / segs;
    const edgeEnd = i === 0 || i === segs;
    const bx = A[0] + dx * t + (edgeEnd ? 0 : nx * jitter(i));
    const by = A[1] + dy * t + (edgeEnd ? 0 : ny * jitter(i));
    fold += i === 0 ? `M ${bx.toFixed(1)} ${by.toFixed(1)}` : ` L ${bx.toFixed(1)} ${by.toFixed(1)}`;
  }
  const hole = `${fold} L ${C[0]} ${C[1]} Z`;
  const midX = (A[0] + B[0]) / 2;
  const midY = (A[1] + B[1]) / 2;
  const ox = midX - T[0];
  const oy = midY - T[1];
  const ol = Math.hypot(ox, oy) || 1;
  const bulge = s * 0.1 * Math.max(0.2, Math.min(1.5, curl));
  const bulgeX = (ox / ol) * bulge;
  const bulgeY = (oy / ol) * bulge;
  const flap = `M ${A[0].toFixed(1)} ${A[1].toFixed(1)} Q ${((A[0] + T[0]) / 2 + bulgeX).toFixed(1)} ${((A[1] + T[1]) / 2 + bulgeY).toFixed(1)} ${T[0].toFixed(1)} ${T[1].toFixed(1)} Q ${((B[0] + T[0]) / 2 + bulgeX).toFixed(1)} ${((B[1] + T[1]) / 2 + bulgeY).toFixed(1)} ${B[0].toFixed(1)} ${B[1].toFixed(1)} Z`;
  const mirror =
    corner === 'bl'
      ? 'translate(1080, 0) scale(-1, 1)'
      : corner === 'tr'
        ? 'translate(0, 1920) scale(1, -1)'
        : corner === 'tl'
          ? 'translate(1080, 1920) scale(-1, -1)'
          : undefined;
  const holeId = `vox-peel-hole-${seed}`;
  const gradId = `vox-peel-grad-${seed}`;
  const filtId = `vox-peel-filt-${seed}`;
  return (
    <AbsoluteFill style={{pointerEvents: 'none', zIndex, overflow: 'hidden'}}>
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} style={{position: 'absolute', inset: 0, display: 'block'}}>
        <defs>
          <clipPath id={holeId}>
            <path d={hole} transform={mirror} />
          </clipPath>
          <linearGradient id={gradId} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#FFFFFF" stopOpacity={0.94} />
            <stop offset="58%" stopColor={color} />
            <stop offset="100%" stopColor="#CFC4AE" />
          </linearGradient>
          <filter id={filtId} x="-40%" y="-40%" width="180%" height="180%">
            <feDropShadow dx={-3} dy={-3} stdDeviation={Math.max(0, shadow * 0.35)} floodColor="#000000" floodOpacity={0.42} />
          </filter>
        </defs>
        {underSrc ? (
          <g clipPath={`url(#${holeId})`}>
            <image href={staticFile(underSrc)} x={0} y={0} width={W} height={H} preserveAspectRatio="xMidYMid slice" />
          </g>
        ) : (
          <path d={hole} transform={mirror} fill={underColor} />
        )}
        <path
          d={flap}
          transform={mirror}
          fill={`url(#${gradId})`}
          stroke="rgba(20,18,16,0.22)"
          strokeWidth={2.5}
          filter={shadow > 0 ? `url(#${filtId})` : undefined}
        />
        <path d={fold} transform={mirror} fill="none" stroke="rgba(255,255,255,0.55)" strokeWidth={2} />
      </svg>
    </AbsoluteFill>
  );
};

export interface VoxRackFocusSpec {
  /** 焦点 bbox 起点 [x, y, w, h]（画布坐标） */
  from: [number, number, number, number];
  /** 焦点 bbox 终点；省略 = 焦点不移动 */
  to?: [number, number, number, number];
  /** 开始转移帧（相对本镜），默认 0 */
  switchAt?: number;
  /** 转移时长（帧），默认 12 */
  dur?: number;
  /** 生效起始帧（此前完全不渲染），默认 0 */
  enterAt?: number;
  /** bbox 外模糊半径（px），默认 6 */
  blur?: number;
  /** bbox 外降饱和 0..1，默认 0.35 */
  desaturate?: number;
  /** bbox 外压暗 0..0.4，默认 0.08 */
  dim?: number;
  /** 遮罩羽化（px），默认 64 */
  feather?: number;
  /** 转移缓动，默认 inOut */
  ease?: 'linear' | 'out' | 'inOut';
}

export interface VoxRackFocusMask {
  maskStyle: React.CSSProperties;
  filter: string;
}

/**
 * v4.9 rackFocus 求值：返回「失焦副本」的 CSS 滤镜与挖孔遮罩样式；未生效返回 null。
 * 实现说明：headless Chrome 不支持 backdrop-filter，所以焦点转移靠复制图层 +
 * blur/saturate 滤镜 + 内嵌 SVG 亮度遮罩挖孔实现（挖孔内看原图，孔外看失焦副本）。
 */
export const evalRackFocus = (frame: number, spec?: VoxRackFocusSpec): VoxRackFocusMask | null => {
  if (!spec) return null;
  if (frame < Math.max(0, spec.enterAt ?? 0)) return null;
  const raw = clamp01((frame - Math.max(0, spec.switchAt ?? 0)) / Math.max(1, spec.dur ?? 12));
  const p = spec.ease === 'linear' ? raw : spec.ease === 'out' ? easeOutCubic(raw) : easeInOutCubic(raw);
  const target = spec.to ?? spec.from;
  const cx = interpolate(p, [0, 1], [spec.from[0] + spec.from[2] / 2, target[0] + target[2] / 2]);
  const cy = interpolate(p, [0, 1], [spec.from[1] + spec.from[3] / 2, target[1] + target[3] / 2]);
  const bw = interpolate(p, [0, 1], [spec.from[2], target[2]]);
  const bh = interpolate(p, [0, 1], [spec.from[3], target[3]]);
  const feather = Math.max(0, spec.feather ?? 64);
  const maskSvg =
    `<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1920" viewBox="0 0 1080 1920">` +
    `<defs>` +
    `<filter id="fb" x="-40%" y="-40%" width="180%" height="180%"><feGaussianBlur stdDeviation="${(feather / 2).toFixed(2)}"/></filter>` +
    `<mask id="hm" maskUnits="userSpaceOnUse" x="0" y="0" width="1080" height="1920">` +
    `<rect width="1080" height="1920" fill="white"/>` +
    `<rect x="${(cx - bw / 2).toFixed(1)}" y="${(cy - bh / 2).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="24" fill="black" filter="url(#fb)"/>` +
    `</mask>` +
    `</defs>` +
    `<rect width="1080" height="1920" fill="white" mask="url(#hm)"/>` +
    `</svg>`;
  const maskUrl = `url("data:image/svg+xml;charset=utf-8,${encodeURIComponent(maskSvg)}")`;
  return {
    maskStyle: {
      WebkitMaskImage: maskUrl,
      maskImage: maskUrl,
      WebkitMaskSize: '1080px 1920px',
      maskSize: '1080px 1920px',
      WebkitMaskRepeat: 'no-repeat',
      maskRepeat: 'no-repeat',
    },
    filter:
      `blur(${Math.max(0, spec.blur ?? 6)}px) ` +
      `saturate(${Math.max(0, 1 - (spec.desaturate ?? 0.35)).toFixed(2)}) ` +
      `brightness(${Math.max(0, 1 - (spec.dim ?? 0.08)).toFixed(2)})`,
  };
};

export interface VoxStampOverlaySpec {
  text: string;
  subText?: string;
  /** 章中心（画布坐标） */
  x: number;
  y: number;
  /** 主文字字号，默认 62 */
  size?: number;
  /** 副文字号，默认 28 */
  subSize?: number;
  enterAt?: number;
  /** 落章时长（帧），默认 6 */
  dur?: number;
  color?: string;
  rotate?: number;
  /** 入帧初始缩放，默认 1.18 */
  scaleFrom?: number;
  /** 纸面压痕强度 0..1，默认 0.6；0 = 关闭 */
  press?: number;
  /** 拟音：相对 active_story/ 的路径（默认 'sfx/stamp_thud.wav'）；false = 静音 */
  sfx?: string | false;
  sfxVolume?: number;
  /** 音效相对 enterAt 的帧偏移；省略 = 落章瞬间（dur - 1） */
  sfxAt?: number;
  zIndex?: number;
}

/** 通用砸章叠加：任意 kind 可用，位置/角度/入帧/纸面压痕 + stamp_thud 拟音 */
export const VoxStampOverlay: React.FC<VoxStampOverlaySpec> = ({
  text,
  subText,
  x,
  y,
  size = 62,
  subSize = 28,
  enterAt = 10,
  dur = 6,
  color = VOX_COLORS.vermilion,
  rotate = -6,
  scaleFrom = 1.18,
  press = 0.6,
  sfx = 'sfx/stamp_thud.wav',
  sfxVolume = 0.5,
  sfxAt,
  zIndex = 18,
}) => {
  const frame = useCurrentFrame();
  const start = Math.max(0, enterAt);
  if (frame < start) return null;
  const d = Math.max(1, dur);
  const p = easeOutCubic(progress(frame, start, d));
  const scale = interpolate(p, [0, 1], [scaleFrom, 1]);
  const impact = start + d - 1;
  const dentAge = frame - impact;
  const dent = press <= 0 ? 0 : press * (dentAge < 0 ? 0.15 : Math.max(0, 1 - dentAge / 12));
  const sfxFrame = start + (sfxAt ?? d - 1);
  return (
    <>
      {sfx !== false && (
        <Sequence from={sfxFrame} layout="none">
          <Audio src={staticFile(sfx)} volume={sfxVolume} />
        </Sequence>
      )}
      <div
        style={{
          position: 'absolute',
          left: x,
          top: y,
          transform: 'translate(-50%, -50%)',
          zIndex,
          pointerEvents: 'none',
        }}
      >
        <div style={{position: 'relative', transform: `rotate(${rotate}deg) scale(${scale.toFixed(4)})`, opacity: p}}>
          {dent > 0 && (
            <div
              style={{
                position: 'absolute',
                inset: -30,
                borderRadius: 18,
                background: 'radial-gradient(closest-side, rgba(8,6,4,0.42), rgba(8,6,4,0) 74%)',
                opacity: dent,
                filter: 'blur(2px)',
              }}
            />
          )}
          <div
            style={{
              position: 'relative',
              border: `7px solid ${color}`,
              outline: `3px solid ${color}`,
              outlineOffset: 6,
              backgroundColor: 'rgba(14,14,16,0.72)',
              padding: '16px 36px',
              borderRadius: 10,
              boxShadow:
                press > 0
                  ? `0 14px 36px rgba(0,0,0,0.55), inset 0 0 ${Math.round(8 + press * 14)}px rgba(0,0,0,${(0.16 + press * 0.18).toFixed(2)})`
                  : '0 14px 36px rgba(0,0,0,0.55)',
              textAlign: 'center',
            }}
          >
            <div
              style={{
                fontFamily: 'NotoSC, sans-serif',
                fontWeight: 900,
                fontSize: size,
                color: VOX_COLORS.highlightYellow,
                letterSpacing: 4,
                lineHeight: 1.08,
                whiteSpace: 'nowrap',
              }}
            >
              {text}
            </div>
            {subText && (
              <div
                style={{
                  marginTop: 6,
                  fontFamily: 'NotoSC, sans-serif',
                  fontWeight: 800,
                  fontSize: subSize,
                  color: '#FFFFFF',
                  letterSpacing: 5,
                }}
              >
                {subText}
              </div>
            )}
          </div>
        </div>
      </div>
    </>
  );
};
