import React from 'react';
import { Composition } from 'remotion';
import { Fynd, fyndLength, Salt, saltLength } from './Fynd';
import { Topp5, topp5Length } from './Topp5';
import { VideoProps } from './delar';

const size = { fps: 30, width: 1080, height: 1920 };
const empty: VideoProps = { deals: [], when: 'idag' };
export const Root: React.FC = () => (
  <>
    <Composition id="fynd" component={Fynd} durationInFrames={fyndLength} defaultProps={empty} {...size} />
    <Composition id="salt" component={Salt} durationInFrames={saltLength} defaultProps={empty} {...size} />
    <Composition id="topp5" component={Topp5} durationInFrames={topp5Length} defaultProps={empty} {...size} />
  </>
);
