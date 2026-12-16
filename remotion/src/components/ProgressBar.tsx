import React from 'react';
import { AbsoluteFill, Easing, interpolate, useCurrentFrame } from 'remotion';
import { TEXT } from '../fonts';
import type { ProgressBar } from '../types';

const clamp = { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' } as const;
// A line drawing under Instagram's top bar (220px), clear of the right-hand buttons
// (from y=1000). Same numbers as BAR_TOP / BAR_HEIGHT in scripts/reels/progress.py.
const TOP = 240;
const HEIGHT = 156;
const SIDE = 60;
const WIDTH = 1080 - SIDE * 2;

// The bridge, inside that box. Flat approach road (the series' starting W/kg) up to FOOT,
// then the climb to CREST (the goal), and down the far side, which fades out.
const ROAD = 116;
const TOP_OF_CLIMB = 46;
const FOOT = 352;
const CREST = 704;
const PYLONS = [548, 860];
const PYLON_TOP = 6;
const BASE = 152;
const EASE = 0.18; // how much of the climb is the curve at its foot, and at the crest

// Height (0..1) at `t` (0..1) along the climb: a straight ramp, rounded at both ends.
const rise = (t: number) => {
  const k = 1 / (1 - EASE);
  if (t <= 0) return 0;
  if (t >= 1) return 1;
  if (t < EASE) return (k * t * t) / (2 * EASE);
  if (t > 1 - EASE) return 1 - (k * (1 - t) * (1 - t)) / (2 * EASE);
  return k * (t - EASE / 2);
};
const deckY = (x: number) => ROAD - (ROAD - TOP_OF_CLIMB) * rise(x <= CREST ? (x - FOOT) / (CREST - FOOT) : 1 - (x - CREST) / (CREST - FOOT));
// Where on the climb a W/kg is: its height is exactly `fill`, never more.
const climbX = (fill: number) => {
  if (fill <= 0) return FOOT;
  if (fill >= 1) return CREST;
  let lo = 0;
  let hi = 1;
  for (let i = 0; i < 24; i++) {
    const mid = (lo + hi) / 2;
    if (rise(mid) < fill) lo = mid;
    else hi = mid;
  }
  return FOOT + (CREST - FOOT) * hi;
};

const line = (from: number, to: number) => {
  const pts: string[] = [];
  for (let x = from; x < to; x += 8) pts.push(`${x},${deckY(x).toFixed(1)}`);
  return `M${[...pts, `${to},${deckY(to).toFixed(1)}`].join('L')}`;
};
const DECK = line(0, WIDTH);
const PIERS = [412, 480, 628, 704, 780, 924];
const CABLES = PYLONS.map((px) =>
  [-104, -76, -48, 48, 76, 104]
    .map((dx) => px + dx)
    .filter((x) => x <= WIDTH)
    .map((x) => `M${px},${PYLON_TOP + 4}L${x},${deckY(x).toFixed(1)}`)
    .join(''),
);
// Diamond towers, like the big cable-stayed bridge over the Ship Channel.
const PYLON = PYLONS.map((px) => `M${px},${PYLON_TOP}L${px - 11},${deckY(px)}L${px - 4},${BASE}M${px},${PYLON_TOP}L${px + 11},${deckY(px)}L${px + 4},${BASE}`);

type Placed = ProgressBar['marks'][number] & { x: number; y: number; text: string; textX: number; textY: number; anchor: 'middle' | 'start' };

const LABEL = 25;
const FLAT_STEP = 72;
const FLAT_FROM = 28;
const FLAT_TO = FOOT - 60; // leaves the foot of the climb to the dot
const labelWidth = (s: string) => s.length * LABEL * 0.56;

// Marks at the starting W/kg line up on the flat road in order. Later ones hang under the climb at
// their own W/kg; several at the same W/kg hang from the same spot, so none looks higher than it was.
const place = (marks: ProgressBar['marks']): Placed[] => {
  const flat = marks.filter((m) => m.fill <= 0);
  const step = flat.length > 1 ? Math.min(FLAT_STEP, (FLAT_TO - FLAT_FROM) / (flat.length - 1)) : 0;
  const out: Placed[] = flat.map((m, i) => {
    const x = FLAT_FROM + i * step;
    return { ...m, x, y: ROAD, text: m.label, textX: x, textY: ROAD + 33, anchor: 'middle' };
  });
  // Labels only where they fit, the newest first.
  let free = Infinity;
  for (const m of [...out].reverse()) {
    const half = labelWidth(m.text) / 2;
    if (m.x + half + 6 > free) m.text = '';
    else free = m.x - half;
  }
  const spots = new Map<number, ProgressBar['marks']>();
  for (const m of marks) if (m.fill > 0) spots.set(m.fill, [...(spots.get(m.fill) ?? []), m]);
  for (const [fill, group] of spots) {
    const x = climbX(fill);
    const y = deckY(x) + 24;
    const step = group.length > 1 ? Math.min(24, (BASE - 6 - y) / (group.length - 1)) : 0;
    group.forEach((m, i) => {
      // When they're packed, only the newest keeps its label.
      const text = step >= 22 || i === group.length - 1 ? m.label : '';
      out.push({ ...m, x, y: y + i * step, text, textX: x + 15, textY: y + i * step + 9, anchor: 'start' });
    });
  }
  return out;
};

const GLYPH: Record<Placed['kind'], string> = {
  normal: '',
  bonus: '',
  failed: 'M-8,-8L8,8M-8,8L8,-8',
  crash: 'M0,-12L0,12M-10.5,-6L10.5,6M-10.5,6L10.5,-6',
};

const Glyph: React.FC<{ kind: Placed['kind'] }> = ({ kind }) =>
  GLYPH[kind] ? (
    <>
      <path d={GLYPH[kind]} stroke="rgba(0,0,0,0.55)" strokeWidth={10} />
      <path d={GLYPH[kind]} stroke="#fff" strokeWidth={4.5} />
    </>
  ) : (
    <circle r={7.5} fill="#fff" stroke="rgba(0,0,0,0.5)" strokeWidth={3} />
  );

const outline = { paintOrder: 'stroke', stroke: 'rgba(0,0,0,0.5)', strokeWidth: 5, strokeLinejoin: 'round' } as const;

// Series progress ("road to 5 w/kg") as the climb up a Houston bridge: the user's own FTP / weight,
// from the series' first entry (foot of the climb) to the goal (the crest). The dot is him.
export const ProgressBarView: React.FC<{ bar: ProgressBar; accent: string }> = ({ bar, accent }) => {
  const frame = useCurrentFrame();
  const dur = bar.endFrame - bar.startFrame;
  const opacity = Math.min(interpolate(frame, [0, 6], [0, 1], clamp), interpolate(frame, [dur - 5, dur], [1, 0], clamp));
  // Everything below holds still from frame 6 + fillFrames on: overlay.py (_bar_moves) relies on it.
  const end = 6 + bar.fillFrames;
  const t = bar.fillFrames > 0 ? interpolate(frame, [0, end], [0, 1], clamp) : 1;
  const ease = Easing.inOut(Easing.cubic);
  const drawn = interpolate(t, [0, 0.6], [0, 1], { ...clamp, easing: ease });
  const roll = interpolate(t, [0.25, 1], [0, 1], { ...clamp, easing: ease });

  const to = climbX(bar.fill);
  // It rolls from the previous W/kg, or along the flat road when that hasn't changed.
  const from = bar.prevFill === bar.fill ? (bar.fill > 0 ? to : 0) : climbX(bar.prevFill);
  const dotX = from + (to - from) * roll;
  const value = bar.prevValue + (bar.value - bar.prevValue) * roll;
  const marks = place(bar.marks);
  const piers = PIERS.filter((x) => marks.every((m) => m.fill <= 0 || x < m.x - 14 || x > m.x + 20 + labelWidth(m.text)));
  const grown = (x: number) => interpolate(drawn * WIDTH, [x, x + 60], [0, 1], clamp);

  return (
    <AbsoluteFill style={{ pointerEvents: 'none' }}>
      <svg
        width={WIDTH}
        height={HEIGHT}
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        fill="none"
        strokeLinecap="round"
        strokeLinejoin="round"
        fontFamily={TEXT}
        style={{ position: 'absolute', top: TOP, left: SIDE, opacity, overflow: 'visible' }}
      >
        <defs>
          <linearGradient id="bridge-fade" gradientUnits="userSpaceOnUse" x1={0} x2={WIDTH} y1={0} y2={0}>
            <stop offset="0" stopColor="#fff" stopOpacity={0} />
            <stop offset="0.03" stopColor="#fff" />
            <stop offset="0.9" stopColor="#fff" />
            <stop offset="1" stopColor="#fff" stopOpacity={0} />
          </linearGradient>
          <mask id="bridge-mask" maskUnits="userSpaceOnUse" x={-20} y={-20} width={WIDTH + 40} height={HEIGHT + 40}>
            <rect x={-20} y={-20} width={WIDTH + 40} height={HEIGHT + 40} fill="url(#bridge-fade)" />
          </mask>
        </defs>

        {/* Each line has a soft dark edge, so it reads on bright sky and on a white helmet. */}
        <g mask="url(#bridge-mask)" style={{ filter: 'drop-shadow(0 0 5px rgba(0,0,0,0.45))' }}>
          {['rgba(0,0,0,0.5)', '#fff'].map((stroke, i) => {
            const edge = i === 0 ? 4 : 0;
            return (
              <g key={stroke} stroke={stroke}>
                {PYLONS.map((px, k) => (
                  <g key={px} opacity={grown(px)}>
                    <path d={CABLES[k]} strokeWidth={1.75 + edge / 2} opacity={0.75} />
                    <path d={PYLON[k]} strokeWidth={3.5 + edge} />
                  </g>
                ))}
                {piers.map((x) => (
                  <path key={x} d={`M${x},${deckY(x)}L${x},${BASE}`} strokeWidth={2.5 + edge} opacity={grown(x)} />
                ))}
                <path d={DECK} strokeWidth={5 + edge} pathLength={1} strokeDasharray="1 1" strokeDashoffset={1 - drawn} />
              </g>
            );
          })}
        </g>

        <g fill="#fff" {...outline}>
          <text x={0} y={42} fontSize={56} fontWeight={800} style={{ fontVariantNumeric: 'tabular-nums' }}>
            {value.toFixed(2)}
            <tspan fontSize={32} fontWeight={600}>{` ${bar.unit}`}</tspan>
          </text>
          <text x={0} y={80} fontSize={28} fontWeight={600}>
            {[bar.label, bar.note].filter(Boolean).join(' · ')}
          </text>
          <text x={CREST} y={TOP_OF_CLIMB - 23} fontSize={30} fontWeight={700} textAnchor="middle" opacity={grown(CREST)}>
            {bar.goalText}
          </text>
        </g>

        {marks.map((m, i) => (
          <g key={i} opacity={grown(m.x)}>
            <g transform={`translate(${m.x},${m.y})`}>
              <Glyph kind={m.kind} />
            </g>
            {m.text ? (
              <text x={m.textX} y={m.textY} fontSize={LABEL} fontWeight={600} textAnchor={m.anchor} fill="#fff" {...outline}>
                {m.text}
              </text>
            ) : null}
          </g>
        ))}

        <circle cx={dotX} cy={deckY(dotX)} r={14} fill={accent} stroke="rgba(0,0,0,0.6)" strokeWidth={4} />
      </svg>
    </AbsoluteFill>
  );
};
