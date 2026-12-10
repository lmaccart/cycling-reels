import React from 'react';
import { AbsoluteFill } from 'remotion';
import type { Hook } from '../types';
import { TEXT } from '../fonts';
import { TikTokText, useEntrance } from './TikTokText';

// Opening line, placed where TikTok creators put it: upper third (or centre).
// A hook that opens the reel is fully visible on frame 0: that frame is the feed's first
// impression, and every loop replay starts there. Only its exit animates.
export const HookTitle: React.FC<{ hook: Hook }> = ({ hook }) => {
  const dur = hook.endFrame - hook.startFrame;
  const anim = useEntrance(dur, { enter: hook.startFrame > 0 });
  const big = hook.size === 'big';
  const small = hook.size === 'small';
  const fontSize = big ? 168 : small ? (hook.text.length > 42 ? 40 : 46)
    : hook.text.length > 70 ? 52 : hook.text.length > 42 ? 58 : 64;
  const placement: React.CSSProperties =
    hook.y != null
      ? { justifyContent: 'flex-start' }
      : hook.position === 'center'
      ? { justifyContent: 'center' }
      : { justifyContent: 'flex-start', paddingTop: hook.offsetTop ?? 420 };
  if (big) {
    // a statement hook: clean off-white type with a soft glow, no box and no outline (trend look)
    return (
      <AbsoluteFill style={{ alignItems: 'center', ...placement }}>
        <div style={anim}>
          <div
            style={{
              fontFamily: TEXT,
              fontWeight: 600,
              fontSize,
              lineHeight: 1.06,
              letterSpacing: '0.01em',
              textAlign: 'center',
              color: '#fff8e6',
              textShadow: '0 0 18px rgba(0,0,0,0.35), 0 2px 6px rgba(0,0,0,0.3)',
              whiteSpace: 'pre-wrap',
              maxWidth: 1000,
            }}
          >
            {hook.text}
          </div>
        </div>
      </AbsoluteFill>
    );
  }
  const text = (
    <div style={anim}>
      <TikTokText text={hook.text} textStyle={hook.style} fontSize={fontSize} maxWidth={880} weight={hook.weight} />
    </div>
  );
  if (hook.y != null) {
    // placed by height: the text's centre sits on that line of the frame
    return (
      <AbsoluteFill>
        <div style={{ position: 'absolute', left: 0, right: 0, top: `${hook.y * 100}%`, transform: 'translateY(-50%)',
                      display: 'flex', justifyContent: 'center' }}>
          {text}
        </div>
      </AbsoluteFill>
    );
  }
  return <AbsoluteFill style={{ alignItems: 'center', ...placement }}>{text}</AbsoluteFill>;
};
