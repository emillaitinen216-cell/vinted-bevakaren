// "fynd" och "salt": samma stil som VintedSnipes_Remotion – nya fynd varje gång, varvat med de riktiga inspelningarna.
import React from 'react';
import { AbsoluteFill, Sequence } from 'remotion';
import { linearTiming, springTiming, TransitionSeries } from '@remotion/transitions';
import { slide } from '@remotion/transitions/slide';
import { fade } from '@remotion/transitions/fade';
import { Caption, Clip, Deal, DiscordPost, Shot, SoldPost, TelegramPost, VideoProps } from './delar';

const T = 8; // övergångarnas längd
type Scene = { frames: number; into?: 'right' | 'bottom' | 'fade'; show: React.ReactNode };
const total = (s: Scene[]) => s.reduce((a, x) => a + x.frames - (x.into ? T : 0), 0);

const Timeline: React.FC<{ scenes: Scene[] }> = ({ scenes }) => (
  <AbsoluteFill style={{ backgroundColor: '#0b0d12' }}>
    <TransitionSeries>
      {scenes.map((s, i) => (
        <React.Fragment key={i}>
          {s.into === 'fade' ? <TransitionSeries.Transition presentation={fade()} timing={linearTiming({ durationInFrames: T })} /> : null}
          {s.into === 'right' || s.into === 'bottom' ? (
            <TransitionSeries.Transition presentation={slide({ direction: s.into === 'right' ? 'from-right' : 'from-bottom' })}
              timing={springTiming({ durationInFrames: T, config: { damping: 200 } })} />
          ) : null}
          <TransitionSeries.Sequence durationInFrames={s.frames}><AbsoluteFill>{s.show}</AbsoluteFill></TransitionSeries.Sequence>
        </React.Fragment>
      ))}
    </TransitionSeries>
  </AbsoluteFill>
);

const topics: Scene = { frames: 83, into: 'right', show: <>
  <Clip name="topics" />
  <Sequence durationInFrames={38} layout="none"><Caption text="Min bot bevakar Vinted dygnet runt ⏱️" /></Sequence>
  <Sequence from={38} layout="none"><Caption text="En flik för varje märke 👇" /></Sequence>
</> };
const feed: Scene = { frames: 120, show: <><Clip name="deals" /><Caption text="Varje fynd: pris, säljvärde & vinst 📲" /></> };
const resell: Scene = { frames: 106, show: <><Clip name="resell" /><Caption text="Köp billigt – sälj vidare 💸" /></> };
const end: Scene = { frames: 140, into: 'fade', show: <Clip name="cta" /> };

const none: Deal = { photo: 'tom.png', title: '', lines: [''], label: '', brand: '', price: '', resale: '', profit: '', percent: 0, sold: '', time: '', date: '' };

const fyndScenes = ([a = none, b = none, c = none]: Deal[]): Scene[] => [
  { frames: 90, show: <><Shot cam={[1.0, 540, 1150, 1.26, 590, 1010]}><DiscordPost deal={a} marks={[24, 48]} /></Shot>
    <Caption text={`${a.label} för ${a.price} kr på Vinted 🤯`} /></> },
  topics, feed,
  { frames: 80, show: <><Shot cam={[1.05, 540, 1200, 1.24, 560, 1330]}><TelegramPost deal={b} marks={[14, 35]} /></Shot>
    <Caption text={`${b.label} för ${b.price} kr 👀`} /></> },
  { frames: 101, into: 'bottom', show: <><Clip name="discord" /><Caption text="Samma fynd i Discord 💬" /></> },
  { frames: 84, show: <><Shot cam={[1.0, 540, 1130, 1.18, 580, 1010]}><SoldPost deal={c} marks={[12, 40]} /></Shot>
    <Caption text="De bästa fynden säljs snabbt ⚡" /></> },
  resell, end,
];

const saltScenes = ([a = none, b = none, c = none]: Deal[]): Scene[] => [
  { frames: 90, show: <><Shot cam={[1.0, 540, 1130, 1.24, 590, 1000]}><SoldPost deal={a} marks={[16, 46]} /></Shot>
    <Caption text={`${a.label} för ${a.price} kr – såld ${a.sold} ⚡`} /></> },
  { frames: 92, into: 'right', show: <><Shot cam={[1.02, 540, 1180, 1.22, 560, 1330]}><TelegramPost deal={a} marks={[18, 42]} /></Shot>
    <Caption text="Så här såg det ut i gruppen 📲" /></> },
  { ...topics },
  { frames: 80, show: <><Shot cam={[1.0, 540, 1130, 1.18, 580, 1010]}><SoldPost deal={b} marks={[12, 38]} /></Shot>
    <Caption text={`${b.label}: såld ${b.sold} 😳`} /></> },
  { frames: 80, show: <><Shot cam={[1.0, 540, 1130, 1.18, 580, 1010]}><SoldPost deal={c} marks={[12, 38]} /></Shot>
    <Caption text={`${c.label}: såld ${c.sold} 🔥`} /></> },
  feed, resell, end,
];

export const fyndLength = total(fyndScenes([]));
export const saltLength = total(saltScenes([]));
export const Fynd: React.FC<VideoProps> = ({ deals }) => <Timeline scenes={fyndScenes(deals)} />;
export const Salt: React.FC<VideoProps> = ({ deals }) => <Timeline scenes={saltScenes(deals)} />;
