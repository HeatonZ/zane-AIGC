import React from 'react';
import {CalculateMetadataFunction, Composition} from 'remotion';
import {VoxStoryEngine, VoxStorySpec} from './VoxStoryEngine';
import activeSpecData from './active_spec.json';

export interface VoxRootProps {
  spec?: VoxStorySpec;
}

const DEFAULT_SPEC = activeSpecData as VoxStorySpec;

const calculateVoxMetadata: CalculateMetadataFunction<VoxRootProps> = ({props}) => {
  const s = (props?.spec ?? DEFAULT_SPEC) as VoxStorySpec & {width?: number; height?: number};
  const fps = Math.max(12, Math.min(60, Number(s?.fps || 25)));
  const totalFrames = Math.max(1, Number(s?.totalFrames || fps));
  const width = Math.max(320, Number(s?.width || 1080));
  const height = Math.max(320, Number(s?.height || 1920));
  return {
    fps,
    durationInFrames: totalFrames,
    width,
    height,
    props,
  };
};

export const VoxRoot: React.FC = () => {
  return (
    <Composition
      id="VoxStoryEngine"
      component={VoxStoryEngine}
      durationInFrames={Math.max(1, Number(DEFAULT_SPEC.totalFrames || 25))}
      fps={Math.max(12, Math.min(60, Number(DEFAULT_SPEC.fps || 25)))}
      width={1080}
      height={1920}
      defaultProps={{spec: DEFAULT_SPEC}}
      calculateMetadata={calculateVoxMetadata}
    />
  );
};
