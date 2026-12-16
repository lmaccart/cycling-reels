import React from 'react';
import { interpolate, useCurrentFrame } from 'remotion';
import type { NameTag } from '../types';
import { TikTokText } from './TikTokText';

const clamp = { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' } as const;

// A rider's first name in small plain text just above their helmet, moving with them, with a tiny
// pointer so it's clear who it belongs to. Fades in and out; nothing else animates.
export const NameTagView: React.FC<{ tag: NameTag }> = ({ tag }) => {
  const frame = useCurrentFrame();
  const duration = tag.endFrame - tag.startFrame;
  const [x, y] = tag.path[Math.min(tag.path.length - 1, Math.max(0, frame))];
  const opacity = Math.min(interpolate(frame, [-1, 3], [0, 1], clamp), interpolate(frame, [duration - 5, duration], [1, 0], clamp));
  return (
    <div
      style={{
        position: 'absolute',
        left: 0,
        top: 0,
        opacity,
        transform: `translate(${x}px, ${y}px) translate(-50%, -100%)`,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        whiteSpace: 'nowrap',
      }}
    >
      <TikTokText text={tag.name} textStyle="plain" fontSize={42} lineHeight={1.15} />
      <svg width={18} height={11} viewBox="0 0 18 11" style={{ display: 'block', overflow: 'visible' }}>
        <path d="M3 2 L15 2 L9 9 Z" fill="#fff" stroke="rgba(0,0,0,0.85)" strokeWidth={3} strokeLinejoin="round" style={{ paintOrder: 'stroke fill' }} />
      </svg>
    </div>
  );
};
