// SPDX-License-Identifier: AGPL-3.0-or-later
// Writes the two chosen icons, split into adaptive-icon layers, to design/icons/chosen/.
//   patcher = C15 "The Pair on the Cog"      game = G12 "Peeking Out"
// Run:  node design/icons/src/chosen.mjs   then   python design/icons/src/render_chosen.py
import { writeFileSync, mkdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Grid } from './raster.mjs';
import * as P from './parts.mjs';
import patcher from './patcher.mjs';
import game from './game.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const out = join(here, '..', 'chosen');
mkdirSync(out, { recursive: true });

const doc = (title, inner) =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 108 108" width="108" height="108">\n<title>${title}</title>\n${inner}\n</svg>\n`;

// Themed (monochrome) layers: one colour, the lesser parts at 45% so a launcher tints them lighter.
const FULL = '#000000', SOFT = '#00000073';
/** Stamp a shape onto the layer with a clear gap round it, so it reads against what is behind. */
function stamp(layer, T, fn, colour) {
  const s = new Grid();
  s.local(T, (x, y) => { const v = fn(x, y); return v ? (typeof colour === 'function' ? colour(v) || 'gap' : colour) : null; });
  const edge = s.clone().outline('gap', 1);
  for (let i = 0; i < edge.c.length; i++) {
    if (edge.c[i] === 'gap') layer.c[i] = null;
    else if (edge.c[i]) layer.c[i] = edge.c[i];
  }
}
const cr = (o = {}) => P.crown({ W: 21, D: 7.5, hgt: 6.8, t: 4.3, ...o });

const monoPatcher = new Grid();
stamp(monoPatcher, { x: 36, y: 36, rot: 9 }, P.gear({ r: 16.5, n: 10, tl: 4 }), SOFT);
stamp(monoPatcher, { x: 43, y: 31, rot: 14 }, cr({ W: 17, D: 6, hgt: 5.5, t: 3.5 }), FULL);
stamp(monoPatcher, { x: 30, y: 41, rot: -16 }, cr({ W: 17, D: 6, hgt: 5.5, t: 3.5 }), FULL);

const monoGame = new Grid();
const big = { W: 34, D: 13, hgt: 11, t: 6.5 };
const face = (v) => (P.FACE.includes(v) ? FULL : v === P.VOID ? null : SOFT);
stamp(monoGame, { x: 51, y: 24, rot: 16 }, P.crown({ W: 17, D: 6, hgt: 6, t: 3.6 }), FULL);
stamp(monoGame, { x: 33, y: 41, rot: -6 }, P.crown({ ...big, part: 'back' }), SOFT);
stamp(monoGame, { x: 33, y: 37, rot: -6, s: 1.6 }, P.greed({ look: -0.6 }), face);
stamp(monoGame, { x: 33, y: 41, rot: -6 }, P.crown({ ...big, part: 'front' }), FULL);

for (const [key, d, mono, label] of [
  ['patcher', patcher[14], monoPatcher, 'K2C Patcher icon (C15, The Pair on the Cog)'],
  ['game', game[11], monoGame, 'K2C game icon (G12, Peeking Out)'],
]) {
  writeFileSync(join(out, `${key}.svg`), doc(label, `<g id="background">${d.bg}</g>\n<g id="foreground">${d.fg}</g>`));
  writeFileSync(join(out, `${key}-background.svg`), doc(`${label}: background layer`, d.bg));
  writeFileSync(join(out, `${key}-foreground.svg`), doc(`${label}: foreground layer`, d.fg));
  writeFileSync(join(out, `${key}-monochrome.svg`), doc(`${label}: themed (monochrome) layer`, mono.toSVG()));
  console.log(key, d.name);
}
