// Byggstenarna från de första videorna: kameran, de vita textrutorna, de gula markeringarna, och boten i Telegram
// och Discord. Fyndens text är exakt den boten skickade till gruppen.
import React from 'react';
import {
  AbsoluteFill, continueRender, delayRender, Easing, Img, interpolate, OffthreadVideo, spring, staticFile,
  useCurrentFrame, useVideoConfig,
} from 'remotion';
import '@fontsource-variable/inter/index.css';
import '@fontsource-variable/figtree/index.css';
import '@fontsource/roboto/400.css';
import '@fontsource/roboto/500.css';
import '@fontsource/roboto/700.css';

const waiting = delayRender('typsnitt');
Promise.all(['800 60px "Inter Variable"', '500 40px "Figtree Variable"', '400 40px Roboto', '700 40px Roboto']
  .map((f) => document.fonts.load(f, 'Åäö 123 ąłż'))).then(() => continueRender(waiting));

export type Deal = {
  photo: string; title: string; lines: string[]; label: string; brand: string; price: string; resale: string;
  profit: string; percent: number; sold: string; time: string; date: string;
};
export type VideoProps = { deals: Deal[]; when: string };

const EMOJI = '"Noto Color Emoji"';
export const INTER = `"Inter Variable", ${EMOJI}, sans-serif`;
const ROBOTO = `Roboto, ${EMOJI}, sans-serif`;
const FIGTREE = `"Figtree Variable", ${EMOJI}, sans-serif`;

export type Cam = [number, number, number, number, number, number]; // skala, x, y → skala, x, y
export const Shot: React.FC<{ cam: Cam; children: React.ReactNode }> = ({ cam, children }) => {
  const f = useCurrentFrame();
  const { durationInFrames, fps } = useVideoConfig();
  const e = interpolate(f, [0, durationInFrames], [0, 1], { extrapolateRight: 'clamp', easing: Easing.inOut(Easing.cubic) });
  const p = spring({ frame: f, fps, config: { damping: 18, stiffness: 170 } });
  const s = (cam[0] + (cam[3] - cam[0]) * e) * (1 + 0.08 * (1 - p));
  const cx = cam[1] + (cam[4] - cam[1]) * e, cy = cam[2] + (cam[5] - cam[2]) * e;
  return (
    <AbsoluteFill style={{ backgroundColor: '#0b0d12', overflow: 'hidden' }}>
      <div style={{ position: 'absolute', left: 0, top: 0, width: 1080, height: 2340, transformOrigin: '0 0',
        transform: `translate(${540 - cx * s}px, ${960 - cy * s}px) scale(${s})` }}>
        {children}
      </div>
    </AbsoluteFill>
  );
};

/** Gul ram runt texten den ligger om. */
const Marked: React.FC<{ at?: number; children: React.ReactNode }> = ({ at, children }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  if (at === undefined) return <div>{children}</div>;
  const p = spring({ frame: f - at, fps, config: { damping: 14, stiffness: 160 } });
  return (
    <div style={{ position: 'relative', width: 'fit-content', margin: '9px 0' }}>
      {children}
      {f >= at ? <div style={{ position: 'absolute', left: -15, right: -15, top: -8, bottom: -8, border: '7px solid #FFD43B',
        borderRadius: 22, transformOrigin: '0 50%', transform: `scaleX(${p})`, opacity: Math.min(1, p * 2),
        boxShadow: '0 0 0 4px rgba(0,0,0,.35), 0 0 44px rgba(255,212,59,.6)' }} /> : null}
    </div>
  );
};

const isEmoji = (w: string) => /\p{Extended_Pictographic}/u.test(w);
export const Caption: React.FC<{ text: string }> = ({ text }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const words = text.split(' ');
  const box = spring({ frame: f, fps, config: { damping: 13, stiffness: 210 } });
  return (
    <AbsoluteFill style={{ alignItems: 'center', justifyContent: 'flex-start', paddingTop: 250 }}>
      <div style={{ maxWidth: 880, textAlign: 'center', textWrap: 'balance', background: '#fff', color: '#111', font: `800 60px/1.12 ${INTER}`,
        letterSpacing: -0.5, padding: '16px 30px 18px', borderRadius: 20, boxShadow: '0 10px 40px rgba(0,0,0,.45)',
        transform: `scale(${0.6 + 0.4 * box})` }}>
        {words.map((w, i) => {
          const q = spring({ frame: f - 2 - i * 2, fps, config: { damping: 12, stiffness: 240 } });
          return (
            <span key={i} style={{ display: 'inline-block', marginRight: i < words.length - 1 ? '0.26em' : 0,
              opacity: Math.min(1, q * 1.5), transform: `translateY(${(1 - q) * 18}px) scale(${0.85 + 0.15 * q})`,
              fontFamily: isEmoji(w) ? EMOJI : undefined }}>{w}</span>
          );
        })}
      </div>
    </AbsoluteFill>
  );
};

/** Klipp ur de riktiga skärminspelningarna (kamera och suddning är redan gjorda). */
export const Clip: React.FC<{ name: string }> = ({ name }) => (
  <AbsoluteFill style={{ backgroundColor: '#0b0d12' }}>
    <OffthreadVideo src={staticFile(`broll/${name}.mp4`)} muted style={{ width: 1080, height: 1920 }} />
  </AbsoluteFill>
);

const short: React.CSSProperties = { display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' };
const isValue = (l: string) => l.startsWith('📈');
const isTags = (l: string) => l.startsWith('🏷');

/** Fyndet som inlägg i Telegram-gruppen (mörkt läge, som i inspelningen). marks: när rutorna ska komma. */
export const TelegramPost: React.FC<{ deal: Deal; marks?: [number, number] }> = ({ deal, marks }) => (
  <AbsoluteFill style={{ height: 2340, background: 'linear-gradient(170deg, #0d1522, #101b2b 45%, #0a121d)', fontFamily: ROBOTO, color: '#f3f6fa' }}>
    <div style={{ position: 'absolute', left: 183, top: 330, width: 700, borderRadius: 18, overflow: 'visible', background: '#212c3a' }}>
      <Img src={staticFile(deal.photo)} style={{ width: 700, height: 857, objectFit: 'cover', borderRadius: '18px 18px 0 0', display: 'block' }} />
      <div style={{ padding: '24px 20px 22px 22px', fontSize: 44, lineHeight: '56px' }}>
        <Marked at={marks?.[0]}><b style={{ fontWeight: 700 }}>{deal.title}</b></Marked>
        {deal.lines.map((l, i) => (
          <Marked key={i} at={isValue(l) ? marks?.[1] : undefined}>
            <div style={{ ...(i === 0 ? short : {}), color: isTags(l) ? '#6ab3f3' : undefined }}>{l}</div>
          </Marked>
        ))}
        <div style={{ position: 'absolute', right: 26, bottom: 14, fontSize: 32, lineHeight: '36px', color: '#7f91a4' }}>{deal.time}</div>
      </div>
      <div style={{ position: 'absolute', top: '100%', left: -8, width: 760, display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14, paddingTop: 14 }}>
        {['Öppna på Vinted', '🔍 Legitcheck', '🙋 Jag tar den', '📝 Säljtext'].map((b) => (
          <div key={b} style={{ height: 126, borderRadius: 18, background: '#2a3a4c', display: 'flex', alignItems: 'center',
            justifyContent: 'center', fontSize: 42, fontWeight: 500 }}>{b}</div>
        ))}
      </div>
      <div style={{ position: 'absolute', left: -165, bottom: 0, width: 126, height: 126, borderRadius: 63, background: 'linear-gradient(#8fd96a, #4fb84a)',
        display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 44, fontWeight: 700 }}>V</div>
    </div>
  </AbsoluteFill>
);

const DiscordFrame: React.FC<{ channel: string; stamp: string; children: React.ReactNode }> = ({ channel, stamp, children }) => (
  <AbsoluteFill style={{ height: 2340, background: '#1a1b1f', fontFamily: FIGTREE, color: '#e6e7ea' }}>
    <div style={{ position: 'absolute', left: 60, top: 140, fontSize: 48, fontWeight: 700 }}>←&nbsp;&nbsp;# {channel} ›</div>
    <div style={{ position: 'absolute', left: 0, right: 0, top: 554, textAlign: 'center', fontSize: 34, fontWeight: 600, color: '#8d9097' }}>
      <span style={{ background: '#1a1b1f', padding: '0 24px', position: 'relative', zIndex: 1 }}>{stamp.split(' kl. ')[0]}</span>
      <div style={{ position: 'absolute', left: 36, right: 36, top: 20, height: 2, background: '#35373d' }} />
    </div>
    <svg style={{ position: 'absolute', left: 36, top: 631 }} width={120} height={120} viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="12" fill="#5865F2" />
      <path fill="#fff" transform="translate(4.4 4.4) scale(.63)" d="M20.3 4.4A19.8 19.8 0 0 0 15.4 2.9l-.6 1.3a18.3 18.3 0 0 0-5.5 0l-.6-1.3a19.7 19.7 0 0 0-5 1.5C.6 9 -.3 13.600 .1 18.100a19.900 19.900 0 0 0 6 3l1.200-2a13 13 0 0 1-1.900-.9l.5-.4a14.200 14.200 0 0 0 12.100 0l.5.4c-.6.400-1.200.700-1.900.9l1.200 2a19.800 19.800 0 0 0 6-3c.5-5.200-.8-9.700-3.500-13.700zM8 15.300c-1.200 0-2.100-1.100-2.100-2.400S6.800 10.500 8 10.500s2.200 1.100 2.100 2.400c0 1.300-.9 2.400-2.100 2.400zm8 0c-1.200 0-2.100-1.100-2.100-2.400s.9-2.400 2.100-2.400 2.200 1.100 2.100 2.400c0 1.300-.9 2.400-2.100 2.400z" />
    </svg>
    <div style={{ position: 'absolute', left: 194, top: 636, display: 'flex', alignItems: 'center', gap: 16, fontSize: 45, fontWeight: 700 }}>
      Vinted-Bevakaren
      <span style={{ background: '#5865F2', color: '#fff', fontSize: 32, borderRadius: 8, padding: '4px 12px' }}>APP</span>
      <span style={{ fontSize: 34, fontWeight: 500, color: '#8d9097' }}>{stamp}</span>
    </div>
    <div style={{ position: 'absolute', left: 194, top: 722, width: 846, borderLeft: '10px solid #1abc9c', borderRadius: 16,
      background: '#232428', padding: '28px 40px 40px', fontSize: 43, lineHeight: '56px', fontWeight: 500 }}>
      {children}
    </div>
  </AbsoluteFill>
);

/** Fyndet som det ser ut i Discord. */
export const DiscordPost: React.FC<{ deal: Deal; marks?: [number, number] }> = ({ deal, marks }) => (
  <DiscordFrame channel={deal.brand.toLowerCase().replace(/[^a-zåäö0-9]+/g, '-')} stamp={`${deal.date} kl. ${deal.time}`}>
    <div style={{ marginBottom: 26, color: '#5b9bf0', fontWeight: 700 }}><Marked at={marks?.[0]}>{deal.title}</Marked></div>
    {deal.lines.map((l, i) => (
      <Marked key={i} at={isValue(l) ? marks?.[1] : undefined}><div style={i === 0 ? short : {}}>{l}</div></Marked>
    ))}
    <Img src={staticFile(deal.photo)} style={{ width: 750, height: 1000, objectFit: 'cover', borderRadius: 34, marginTop: 24, display: 'block' }} />
  </DiscordFrame>
);

/** "SÅLD"-inlägget i #sålda-fynd. */
export const SoldPost: React.FC<{ deal: Deal; marks?: [number, number] }> = ({ deal, marks }) => (
  <DiscordFrame channel="sålda-fynd" stamp={deal.date}>
    <div style={{ marginBottom: 26, color: '#5b9bf0', fontWeight: 700 }}><Marked at={marks?.[0]}>❌ SÅLD {deal.sold} – {deal.brand}</Marked></div>
    <div style={short}>{deal.lines[0]}</div>
    <div>Pris: {deal.price} kr · säljs för ca {deal.resale} kr</div>
    <Marked at={marks?.[1]}>Möjlig vinst: ≈ +{deal.profit} kr</Marked>
    <Img src={staticFile(deal.photo)} style={{ width: 750, height: 900, objectFit: 'cover', borderRadius: 34, marginTop: 30, display: 'block' }} />
  </DiscordFrame>
);
