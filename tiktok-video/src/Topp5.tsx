// "topp5": samma stil som topp5-fynd-discord.mp4. Slutet är klippt direkt ur den videon.
import React from 'react';
import { AbsoluteFill, Img, interpolate, Sequence, spring, staticFile, useCurrentFrame, useVideoConfig } from 'remotion';
import { Clip, Deal, INTER, VideoProps } from './delar';

const INTRO = 78, CARD = 96, OUTRO = 263;
export const topp5Length = INTRO + 5 * CARD + OUTRO;

const Fade: React.FC<{ frames: number; children: React.ReactNode; photo?: string; dark?: number }> = ({ frames, children, photo, dark = 0.35 }) => {
  const f = useCurrentFrame();
  const opacity = interpolate(f, [0, 7, frames - 7, frames], [0, 1, 1, 0], { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' });
  return (
    <AbsoluteFill style={{ opacity, overflow: 'hidden' }}>
      {photo ? <Img src={staticFile(photo)} style={{ position: 'absolute', left: -120, top: -120, width: 1320, height: 2160,
        objectFit: 'cover', filter: 'blur(46px) brightness(.62) saturate(.8)' }} /> : null}
      <AbsoluteFill style={{ background: `rgba(10,11,20,${dark})` }} />
      {children}
    </AbsoluteFill>
  );
};

const Intro: React.FC<{ deal?: Deal; when: string }> = ({ deal, when }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const p = spring({ frame: f, fps, config: { damping: 15, stiffness: 130 } });
  return (
    <Fade frames={INTRO} photo={deal?.photo} dark={0.5}>
      <AbsoluteFill style={{ alignItems: 'center', justifyContent: 'center', textAlign: 'center', color: '#fff', fontFamily: INTER }}>
        <div style={{ font: `800 92px/1.1 ${INTER}`, letterSpacing: -2.5, padding: '0 60px', textWrap: 'balance', textShadow: '0 6px 30px rgba(0,0,0,.5)',
          transform: `scale(${0.86 + 0.14 * p})` }}>
          Topp 5 fynd vår bot hittade på Vinted <span style={{ color: '#4DF285' }}>{when}</span> 👀
        </div>
        <div style={{ marginTop: 44, fontSize: 52, fontWeight: 500, color: '#dcdcf5', opacity: interpolate(f, [10, 20], [0, 1], { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' }) }}>
          sorterat efter marginal 📈</div>
      </AbsoluteFill>
    </Fade>
  );
};

const Card: React.FC<{ deal: Deal; place: number }> = ({ deal, place }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const p = spring({ frame: f, fps, config: { damping: 16, stiffness: 140 } });
  const q = spring({ frame: f - 14, fps, config: { damping: 15, stiffness: 150 } });
  const r = spring({ frame: f - 34, fps, config: { damping: 11, stiffness: 190 } });
  return (
    <Fade frames={CARD} photo={deal.photo}>
      <div style={{ position: 'absolute', top: 68, left: 0, right: 0, display: 'flex', justifyContent: 'center', alignItems: 'center', gap: 28,
        color: '#fff', font: `700 72px/1.2 ${INTER}`, letterSpacing: -1.5, textShadow: '0 4px 20px rgba(0,0,0,.5)' }}>
        <span style={{ background: '#FFE14D', color: '#111', borderRadius: 26, padding: '4px 32px', fontWeight: 800, textShadow: 'none' }}>#{place}</span>
        <span style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', maxWidth: 760 }}>{deal.label}</span>
      </div>
      <div style={{ position: 'absolute', left: 100, top: 224, width: 880, height: 1194, borderRadius: 42, border: '6px solid #fff', background: '#fff',
        overflow: 'hidden', boxShadow: '0 30px 80px rgba(0,0,0,.5)', transform: `translateY(${(1 - p) * 60}px) scale(${0.94 + 0.06 * p})` }}>
        <Img src={staticFile(deal.photo)} style={{ width: '100%', height: 520, objectFit: 'cover', display: 'block' }} />
        <div style={{ padding: '18px 22px', font: `400 43px/57px Roboto, "Noto Color Emoji", sans-serif`, color: '#111' }}>
          {/* Elva hela rader får plats – annars syns en halv rad längst ner. */}
          <div style={{ maxHeight: 11 * 57, overflow: 'hidden' }}>
          <b style={{ fontWeight: 700 }}>{deal.title}</b>
          {deal.lines.map((l, i) => <div key={i} style={{ color: l.startsWith('🏷') ? '#3b8fd6' : undefined,
            ...(i ? {} : { display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }) }}>{l}</div>)}
          </div>
        </div>
      </div>
      {f >= 34 ? <div style={{ position: 'absolute', right: 66, top: 246, background: '#EF4444', color: '#fff', font: `800 46px/1.2 ${INTER}`, padding: '16px 28px',
        borderRadius: 18, transform: `rotate(6deg) scale(${1.5 - 0.5 * r})`, opacity: Math.min(1, r * 2), boxShadow: '0 12px 34px rgba(0,0,0,.4)' }}>❌ SÅLD {deal.sold}</div> : null}
      <div style={{ position: 'absolute', left: 64, right: 64, top: 1586, height: 244, borderRadius: 42, border: '4px solid rgba(77,242,133,.45)', background: 'rgba(16,18,32,.94)',
        display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', color: '#dfe3ea', fontFamily: INTER,
        opacity: Math.min(1, q * 1.4), transform: `translateY(${(1 - q) * 40}px)` }}>
        <div style={{ fontSize: 45, fontWeight: 500 }}>Pris <b>{deal.price} kr</b> → värd ca <b>{deal.resale} kr</b></div>
        <div style={{ font: `800 92px/1.1 ${INTER}`, letterSpacing: -3, color: '#4DF285' }}>+{deal.profit} kr <span style={{ fontSize: 56, letterSpacing: -1, color: '#FFE14D' }}>({deal.percent} %)</span></div>
      </div>
    </Fade>
  );
};

export const Topp5: React.FC<VideoProps> = ({ deals, when }) => {
  const f = useCurrentFrame();
  const { durationInFrames } = useVideoConfig();
  return (
    <AbsoluteFill style={{ backgroundColor: '#14152a' }}>
      <Sequence durationInFrames={INTRO}><Intro deal={deals[0]} when={when} /></Sequence>
      {deals.slice(0, 5).reverse().map((d, i) => (
        <Sequence key={i} from={INTRO + i * CARD} durationInFrames={CARD}><Card deal={d} place={5 - i} /></Sequence>
      ))}
      <Sequence from={INTRO + 5 * CARD}><Clip name="topp5-slut" /></Sequence>
      <div style={{ position: 'absolute', top: 0, left: 0, right: 0, height: 13, background: '#15161f' }}>
        <div style={{ height: 13, background: '#4DF285', width: `${(f / durationInFrames) * 100}%` }} />
      </div>
    </AbsoluteFill>
  );
};
