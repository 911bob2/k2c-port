// SPDX-License-Identifier: AGPL-3.0-or-later
// Patcher icon compositions: a crown in front of a cog, in many variants.
import { put, loc, aim, halo, dark, sparkles, N, MID, Grid, mix, ramp, rng, P } from './scene.mjs';
const { GOLD, SILVER, TEAL, IRON, STEEL, COPPER, NIGHT, INK, BODY, MASK, crown, boxCrown, greed, gear, icon } = P;

const d = [];
export default d;
const add = (name, idea, build) => d.push(icon(name, idea, build));

const BRONZE = [GOLD[1], GOLD[2], GOLD[3], GOLD[4], GOLD[4], GOLD[5], GOLD[6], GOLD[7]];
const TEALM = [TEAL[1], TEAL[2], TEAL[3], TEAL[4], TEAL[4], TEAL[5], TEAL[6], TEAL[7]];
const cog = (o = {}) => gear({ r: 16.5, n: 10, tl: 4, ...o });
const cr = (o = {}) => crown({ W: 21, D: 7.5, hgt: 6.8, t: 4.3, ...o });

/** The standard picture: a cog turned a little, a crown in front. */
function basic(crownFn, o = {}) {
  return (bg, fg) => {
    dark(bg, o.tones);
    if (o.back) o.back(bg, fg);
    put(fg, cog(o.cog), 36, 36, o.turn ?? 9);
    put(fg, crownFn, 36, o.cy ?? 37, o.rot ?? 0);
    if (o.front) o.front(bg, fg);
  };
}

add('As Before, Sharper', 'The square crown on an iron cog, at twice the resolution.', basic(boxCrown({ W: 20, H: 13, D: 5 })));
add('Round Crown', 'The same cog with a round crown with square teeth.', basic(cr()));
add('Pointed Crown', 'A round crown with pointed teeth.', basic(cr({ teeth: 'spike', t: 5.5 })));
add('Pearl Crown', 'A crown of low arches, each topped with a pearl.', basic(cr({ teeth: 'ball', t: 5 })));
add('Tall and Short Points', 'A crown whose points alternate tall and short.', basic(cr({ teeth: 'fleur', t: 6.5 })));
add('Wavy Crown', 'A crown with a soft, wavy edge.', basic(cr({ teeth: 'wave', t: 4.5 })));
add('Tall Crown', 'A narrow, tall crown with three long points.', basic(cr({ W: 18, D: 6.5, hgt: 7.5, t: 7.5, n: 3, teeth: 'spike' }), { cy: 39 }));
add('Low Coronet', 'A low, wide coronet with many small teeth.', basic(cr({ W: 25, D: 8.5, hgt: 5.2, t: 2.8, n: 7 }), { cy: 36 }));
add('Tilted', 'The crown knocked a little askew, with a glint.', basic(cr(), { rot: -14, front: (bg, fg) => sparkles(fg, [[47, 25, 3.5], [22, 46, 2]]) }));

add('Crown in the Ring', 'The cog as a toothed ring, the crown sitting inside it.', (bg, fg) => {
  dark(bg);
  put(fg, cog({ hole: 11.5, bolts: 0, r: 17.5 }), 36, 36, 9);
  put(fg, cr({ W: 17.5, D: 6.5, hgt: 5.6, t: 3.6 }), 36, 37, 0);
  halo(bg, fg, '#ffb84a', 4, 0.2);
});

add('Copper Cog', 'A warm copper cog behind the gold.', basic(cr(), { cog: { pal: COPPER } }));
add('Bronze Cog', 'Cog and crown in the same family of metal.', basic(cr({ teeth: 'spike', t: 5.5 }), { cog: { pal: BRONZE }, tones: ['#4a2f72', '#3a2460', '#2c1b4c', '#20143a', '#150c28'] }));
add('Teal Cog', 'A teal cog: the colour used for "patched" elsewhere.', basic(cr(), { cog: { pal: TEALM } }));
add('Silver Crown', 'A silver crown on the iron cog, cooler all round.', basic(cr({ pal: SILVER, gemA: '#5a8fe6', gemB: GOLD[1] }), { tones: ['#2a3a6e', '#1f2c58', '#172145', '#101834', '#0b1024'] }));

add('The Pair on the Cog', 'Both of the game’s crowns in front of the cog.', (bg, fg) => {
  dark(bg);
  put(fg, cog(), 36, 36, 9);
  put(fg, cr({ W: 17, D: 6, hgt: 5.5, t: 3.5 }), 43, 31, 14);
  put(fg, cr({ W: 17, D: 6, hgt: 5.5, t: 3.5 }), 30, 41, -16);
});

add('Two Cogs', 'A large cog and a small copper one meshing behind the crown.', (bg, fg) => {
  dark(bg);
  put(fg, gear({ r: 6, n: 6, tl: 2.8, pal: COPPER, bolts: 0 }), 51, 25, 20);
  put(fg, cog({ r: 14.5 }), 31, 40, 9);
  put(fg, cr({ W: 19, D: 7, hgt: 6.2, t: 4 }), 31, 41, 0);
});

add('Cog Rising', 'The cog coming up behind the crown like a sun, with a warm glow.', (bg, fg) => {
  dark(bg, ['#6a3a3a', '#4c2a34', '#341c2c', '#201222', '#140b18'], 36, 50, 40);
  put(fg, cog({ r: 19, n: 12, tl: 4.5, bolts: 6 }), 36, 52, 0);
  put(fg, cr({ W: 23, D: 8.5, hgt: 7.2, t: 4.8 }), 36, 35, 0);
  halo(bg, fg, '#ff9a4a', 6, 0.3);
});

add('Eyes in the Dark', 'The cog and crown with the game’s watchers behind them.', basic(cr(), {
  back: (bg) => { P.tendrils(bg, '#2b1c40', 5, 5, '#35244e'); P.eyes(bg, [[15, 20], [58, 54], [57, 17], [14, 55]]); },
}));

add('Greed in the Works', 'One of the creatures clinging to the cog, reaching for the crown.', (bg, fg) => {
  dark(bg);
  put(fg, cog(), 40, 35, 9);
  put(fg, greed({ arms: 'up' }), 17, 44, 0, { s: 1.3 });
  put(fg, cr(), 40, 36, 0);
});

add('Hammer and Cog', 'A hammer laid across the cog, the crown on top.', (bg, fg) => {
  dark(bg);
  put(fg, cog(), 36, 36, 9);
  put(fg, P.hammer({ L: 34, hw: 6.5, hh: 4.2 }), 50, 22, aim(-0.72, 0.7));
  put(fg, cr({ W: 19, D: 7, hgt: 6.2, t: 4 }), 34, 39, 0);
});
