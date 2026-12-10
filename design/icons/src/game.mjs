// SPDX-License-Identifier: AGPL-3.0-or-later
// Game icon compositions: two round crowns and the greed that is after them.
import { put, loc, aim, halo, dark, reflect, sparkles, N, MID, Grid, mix, ramp, rng, P } from './scene.mjs';
const { GOLD, SILVER, TEAL, ROSE, WOOD, NIGHT, INK, BODY, crown, greed, hoodFace, sprite, icon } = P;

const d = [];
export default d;
const add = (name, idea, build) => d.push(icon(name, idea, build));

const BLUE = ['#2a3a6e', '#1f2c58', '#172145', '#101834', '#0b1024'];
const cr = (o = {}) => crown({ W: 22, D: 8, hgt: 7.5, t: 4.5, ...o });

/** The usual pair: one crown behind and up to the right, one in front, lower left. */
function pair(fg, o = {}) {
  const { ax = 28, ay = 43, ar = -16, bx = 45, by = 30, br = 14, a = {}, b = {} } = o;
  put(fg, cr(b), bx, by, br);
  put(fg, cr(a), ax, ay, ar);
}
/** A creature on a layer. */
const g = (layer, x, y, o = {}) => put(layer, greed(o), x, y, o.rot ?? 0, { s: o.s ?? 1, flip: o.flip });
/** Dark backdrop with lit shapes creeping in. */
function lurk(bg, seed = 3, eyeList = [], tones = NIGHT) {
  dark(bg, tones);
  P.tendrils(bg, '#2b1c40', seed, 6, '#35244e');
  P.eyes(bg, eyeList);
}
/** Something worn or held by a creature: far side, creature, near side. */
function crowned(layer, T, o = {}) {
  const c = { W: 10 * T.s, D: 3.6 * T.s, hgt: 3.2 * T.s, t: 2.2 * T.s, ...o.crown };
  const at = loc({ x: T.x, y: T.y, rot: T.rot || 0, s: T.s }, (T.flip ? -1 : 1) * 0.5, -10.4);
  put(layer, crown({ ...c, part: 'back' }), at[0], at[1], (T.rot || 0) + (o.tilt || 0));
  put(layer, greed(o), T.x, T.y, T.rot || 0, { s: T.s, flip: T.flip });
  put(layer, crown({ ...c, part: 'front' }), at[0], at[1], (T.rot || 0) + (o.tilt || 0));
}

// 01
add('Watched', 'The tossed pair, with two of the greed watching from the dark behind.', (bg, fg) => {
  lurk(bg, 3, [[57, 20], [14, 56]]);
  g(fg, 21, 27, { s: 1.2, masked: true });
  g(fg, 53, 50, { s: 1.2, flip: true, arms: 'up' });
  pair(fg);
  halo(bg, fg);
});

// 02
add('From Below', 'Three of them coming up from the bottom of the picture, hands out for the crowns.', (bg, fg) => {
  lurk(bg, 8);
  pair(fg, { ax: 28, ay: 37, bx: 45, by: 25 });
  g(fg, 19, 56, { arms: 'up', s: 1.2 });
  g(fg, 53, 57, { arms: 'both', flip: true, s: 1.2 });
  g(fg, 36, 60, { arms: 'both', s: 1.3, look: -1 });
  halo(bg, fg);
});

// 03
add('Reaching', 'One creature behind the pair, stretching for the nearer crown.', (bg, fg) => {
  lurk(bg, 12, [[58, 52], [15, 22]]);
  g(fg, 26, 24, { arms: 'fore', s: 1.5 });
  pair(fg, { ax: 30, ay: 45, bx: 47, by: 33 });
  halo(bg, fg);
});

// 04
add('The Face Behind', 'A huge hooded face looming out of the dark behind the two crowns.', (bg, fg) => {
  dark(bg);
  bg.local({ x: 27, y: 44, rot: 0, s: 5.2 }, hoodFace({ dim: 0.5 }));
  pair(fg, { ax: 28, ay: 48, bx: 47, by: 40 });
  halo(bg, fg);
});

// 05
add('Thief', 'One crown left on the ground, the other being carried off overhead.', (bg, fg) => {
  lurk(bg, 5, [[16, 20]]);
  P.shadow(bg, 36, 55, 26, 4);
  put(fg, cr(), 24, 46, -10);
  g(fg, 49, 45, { arms: 'both', s: 1.35 });
  put(fg, cr({ W: 18, D: 6.5, hgt: 6, t: 3.8 }), 50, 27, 10);
  halo(bg, fg);
});

// 06
add('Two Thieves', 'Each crown held high by a creature making off with it.', (bg, fg) => {
  dark(bg);
  P.shadow(bg, 36, 57, 28, 4);
  g(fg, 23, 46, { arms: 'both', s: 1.3, flip: true });
  g(fg, 50, 46, { arms: 'both', s: 1.3 });
  put(fg, cr({ W: 18, D: 6.5, hgt: 6, t: 3.8 }), 22, 28, -8);
  put(fg, cr({ W: 18, D: 6.5, hgt: 6, t: 3.8 }), 51, 28, 8);
  halo(bg, fg);
});

// 07
add('On the Hoard', 'The pair on a heap of coins, with creatures creeping in from both sides.', (bg, fg) => {
  dark(bg);
  const r = rng(21);
  for (let i = 0; i < 60; i++) {
    const x = 16 + r() * 40, y = 46 + r() * 12 + Math.abs(x - 36) * 0.3;
    P.blob(bg, x, y, 2.8, 1.5, GOLD[5]); P.blob(bg, x, y - 0.7, 2.8, 1.5, i % 3 ? GOLD[3] : GOLD[2]); P.blob(bg, x - 0.6, y - 1.1, 1.4, 0.5, GOLD[1]);
  }
  g(fg, 13, 47, { arms: 'fore', s: 1.1 });
  g(fg, 59, 47, { arms: 'fore', s: 1.1, flip: true });
  pair(fg, { ax: 29, ay: 39, bx: 44, by: 28 });
  halo(bg, fg, '#ffb84a', 5, 0.25);
});

// 08
add('Ringed', 'The pair in the middle of a ring of hooded faces.', (bg, fg) => {
  dark(bg);
  for (let k = 0; k < 7; k++) {
    const a = (k / 7) * 2 * Math.PI - 1.2, x = 36 + 21 * Math.cos(a), y = 36 + 21 * Math.sin(a);
    put(bg, hoodFace({ dim: k % 2 ? 0.35 : 0 }), x + (x > 36 ? 2 : -2), y + 4, 0, { s: 1.25, flip: x > 36 });
  }
  pair(fg, { ax: 30, ay: 41, bx: 43, by: 31, a: { W: 18, D: 6.5, hgt: 6, t: 3.8 }, b: { W: 18, D: 6.5, hgt: 6, t: 3.8 } });
  halo(bg, fg);
});

// 09
add('Out of the Portal', 'A swirling purple portal behind the crowns, with shapes coming out of it.', (bg, fg) => {
  dark(bg, ['#1a1030', '#150c28', '#100920', '#0b0617']);
  bg.paint((x, y) => {
    const dx = x - 36, dy = (y - 30) * 1.25, rr = Math.hypot(dx, dy), a = Math.atan2(dy, dx);
    if (rr > 21) return null;
    const band = Math.floor(rr * 0.45 + a * 1.1) % 3;
    return ramp(['#f0a0ff', '#b060e0', '#7a38b8', '#4a2088'], rr / 21 + band * 0.12, x, y);
  });
  g(fg, 20, 30, { s: 1.05, dim: 0.25 });
  g(fg, 53, 27, { s: 1.05, flip: true, arms: 'up', dim: 0.25 });
  pair(fg, { ax: 28, ay: 46, bx: 46, by: 38 });
});

// 10
add('Across the Water', 'The pair on the near bank at night; purple faces glow on the far shore and in the water.', (bg, fg) => {
  P.vfade(bg, BLUE.slice().reverse(), 0, 30);
  P.stars(bg, 9, 40, undefined, 26);
  P.moon(bg, 52, 16, 5);
  bg.rect(0, 27, N, 3, '#0a0e1c');
  for (const x of [16, 26, 38, 47, 58]) bg.local({ x: x - 1.5, y: 27.6, rot: 0, s: 0.8 }, hoodFace({ dim: 0.35 }));
  P.water(bg, 30, ['#1c2a58', '#151f44', '#0f1632', '#0a0f24'], 7, '#4a5c9a');
  for (const x of [16, 26, 38, 47, 58]) bg.rect(x - 1.5, 31.5, 3, 0.5, '#b83c8a').rect(x - 1, 33, 2, 0.5, '#6c2060');
  bg.rect(0, 52, N, 20, '#141a16').rect(0, 52, N, 0.5, '#2a342a');
  pair(fg, { ax: 27, ay: 49, ar: -10, bx: 46, by: 46, br: 10 });
  halo(bg, fg, '#ffcf6a', 5, 0.25);
});

// 11
add('Gold and Silver, Watched', 'A gold crown and a silver one, and the greed behind them.', (bg, fg) => {
  lurk(bg, 11, [[15, 54]]);
  g(fg, 18, 25, { s: 1.15, arms: 'up' });
  g(fg, 57, 50, { s: 1.1, flip: true });
  pair(fg, { b: { pal: SILVER, gemA: '#5a8fe6', gemB: GOLD[1] } });
  halo(bg, fg, '#d8c9ff', 5, 0.22);
});

// 12
add('Peeking Out', 'One big crown with a creature peering out of it, the second crown behind.', (bg, fg) => {
  lurk(bg, 14, [[14, 22]]);
  put(fg, cr({ W: 17, D: 6, hgt: 6, t: 3.6 }), 51, 24, 16);
  const c = { W: 34, D: 13, hgt: 11, t: 6.5 };
  put(fg, crown({ ...c, part: 'back' }), 33, 41, -6);
  g(fg, 33, 37, { s: 1.6, arms: 'none', rot: -6, look: -0.6 });
  put(fg, crown({ ...c, part: 'front' }), 33, 41, -6);
  halo(bg, fg);
});

// 13
add('Something in the Crowns', 'Nothing to see but the pair, and a purple glow inside each.', (bg, fg) => {
  dark(bg);
  P.tendrils(bg, '#2b1c40', 17, 5, '#35244e');
  pair(fg);
  for (const [T, dy] of [[{ x: 45, y: 30, rot: 14 }, -1.2], [{ x: 28, y: 43, rot: -16 }, -1.2]]) {
    const [x, y] = loc(T, -1.2, dy - 0.6); fg.rect(x - 0.6, y - 0.6, 3.6, 4.4, '#4a1668').rect(x, y, 2.4, 3.2, '#9a2298').rect(x, y, 1.4, 1.6, '#d62aa4'); fg.set(x, y, '#ff8ad2');
  }
  halo(bg, fg);
});

// 14
add('Hands', 'No faces at all: just hands reaching in from every side.', (bg, fg) => {
  dark(bg);
  const arm = (x0, y0, x1, y1) => { fg.seg(x0, y0, x1, y1, 4.6, INK).seg(x0, y0, x1, y1, 3, BODY[2]); fg.disc(x1, y1, 3.4, INK).disc(x1, y1, 2.6, BODY[1]).disc(x1 - 0.6, y1 - 0.6, 1, BODY[0]); };
  arm(4, 8, 22, 22); arm(68, 6, 57, 19); arm(2, 62, 15, 53); arm(70, 64, 53, 55); arm(40, 72, 42, 58);
  pair(fg);
  halo(bg, fg);
});

// 15
add('Crowned Greed', 'One of them has put a crown on; the other crown lies beside it.', (bg, fg) => {
  lurk(bg, 19, [[57, 20]]);
  P.shadow(bg, 36, 58, 26, 4);
  put(fg, cr({ W: 19, D: 7, hgt: 6.5, t: 4 }), 52, 49, 12);
  crowned(fg, { x: 28, y: 43, s: 2.1 }, { arms: 'none', tilt: -6 });
  halo(bg, fg);
});

// 16
add('Both Crowned', 'Two of the greed side by side, each wearing one of the crowns.', (bg, fg) => {
  dark(bg);
  P.shadow(bg, 36, 58, 28, 4);
  crowned(fg, { x: 47, y: 43, s: 1.55, flip: true }, { tilt: 8 });
  crowned(fg, { x: 25, y: 45, s: 1.55 }, { tilt: -8 });
  halo(bg, fg);
});

// 17
add('Blood Moon', 'The pair under a red moon, a row of the greed on the dark horizon.', (bg, fg) => {
  P.vfade(bg, ['#2a0c1c', '#3a1024', '#4c152c', '#5e1a30']);
  P.moon(bg, 36, 26, 15, ['#f06a5a', '#d8483e', '#b8342e']);
  bg.rect(0, 50, N, 22, '#140810');
  for (const [x, s] of [[12, 1], [24, 0.8], [50, 0.85], [61, 1]]) {
    const c = new Grid();
    c.local({ x, y: 44, rot: 0, s: s * 1.15, flip: x > 36 }, greed({ dim: 0.72 }));
    bg.blit(c);
  }
  pair(fg, { ax: 28, ay: 48, bx: 45, by: 37 });
  halo(bg, fg, '#ff8a5a', 5, 0.25);
});

// 18
add('Kept at Bay', 'The crowns by a fire; the greed hang back at the edge of the light.', (bg, fg) => {
  dark(bg, ['#5a3020', '#40221c', '#2a1618', '#180d14', '#0e0810'], 36, 46, 40);
  for (const [x, y, f] of [[17, 25, false], [55, 25, true], [13, 52, false], [59, 53, true]]) {
    const c = new Grid();
    c.local({ x, y, rot: 0, s: 1.1, flip: f }, greed({ dim: 0.5 }));
    bg.blit(c);
  }
  const F = ['#fff4c0', '#ffd052', '#f2762e'];
  fg.poly([[36, 26], [41, 38], [39, 45], [33, 45], [31, 38]], F[2]).poly([[36, 31], [39, 39], [37.5, 45], [34.5, 45], [33, 39]], F[1]).poly([[36, 36], [37.5, 41], [36, 45], [34.5, 41]], F[0]);
  fg.seg(30, 46, 42, 44, 2, WOOD[3]).seg(30, 44, 42, 46, 2, WOOD[2]);
  put(fg, cr({ W: 17, D: 6, hgt: 6, t: 3.6 }), 22, 43, -12);
  put(fg, cr({ W: 17, D: 6, hgt: 6, t: 3.6 }), 50, 43, 12);
  halo(bg, fg, '#f2762e', 6, 0.3);
});

// 19
add('Many Faces', 'The pair in a dark full of glowing faces.', (bg, fg) => {
  dark(bg);
  const r = rng(40), list = [];
  for (let i = 0; i < 16; i++) { const a = r() * 6.283, q = 17 + r() * 14; list.push([36 + q * Math.cos(a), 36 + q * Math.sin(a), 1.2 + r() * 0.8]); }
  P.eyes(bg, list);
  pair(fg);
  halo(bg, fg);
});

// 20
add('Pointed Pair, Watched', 'Crowns with pointed teeth, and a creature at each shoulder.', (bg, fg) => {
  lurk(bg, 23);
  g(fg, 19, 28, { s: 1.15, masked: true });
  g(fg, 54, 52, { s: 1.15, flip: true, masked: true });
  pair(fg, { a: { teeth: 'spike', t: 5.5 }, b: { teeth: 'spike', t: 5.5 } });
  halo(bg, fg);
});

// 21
add('Pearl Pair', 'Crowns of arches and pearls, with two hoods coming up from the corners.', (bg, fg) => {
  lurk(bg, 27);
  pair(fg, { ay: 40, by: 28, a: { teeth: 'ball', t: 5 }, b: { teeth: 'ball', t: 5 } });
  g(fg, 16, 57, { s: 1.25, arms: 'up' });
  g(fg, 57, 58, { s: 1.25, flip: true });
  halo(bg, fg);
});

// 22
add('The Climb', 'One crown stacked on the other, a creature climbing up after them.', (bg, fg) => {
  P.vfade(bg, BLUE.slice().reverse());
  P.stars(bg, 4, 50);
  P.shadow(bg, 36, 58, 24, 4);
  put(fg, cr(), 40, 47, 4);
  put(fg, cr(), 41, 31, -6);
  g(fg, 20, 46, { s: 1.4, arms: 'up' });
  halo(bg, fg, '#ffcf6a', 5, 0.25);
});

// 23
add('Over the Wall', 'The pair on top of a stone wall, with two of them climbing it.', (bg, fg) => {
  P.vfade(bg, ['#2a2540', '#211d34', '#191628']);
  P.stars(bg, 11, 30, undefined, 30);
  bg.paint((x, y) => {
    if (y < 42) return null;
    const row = Math.floor((y - 42) / 5), xx = x + (row % 2 ? 5.5 : 0);
    if ((y - 42) % 5 < 0.6 || xx % 11 < 0.6) return '#2c2940';
    return (Math.floor(xx / 11) * 7 + row * 3) % 5 === 0 ? '#4a4660' : '#5a556e';
  });
  bg.rect(0, 41.5, N, 0.7, '#8a84a0');
  pair(fg, { ax: 27, ay: 35, ar: -10, bx: 46, by: 33, br: 10 });
  g(fg, 22, 55, { s: 1.2, arms: 'both' });
  g(fg, 50, 57, { s: 1.2, arms: 'up', flip: true });
});

// 24
add('Teal Watch', 'The same scene on sea green, where the dark creatures stand out.', (bg, fg) => {
  dark(bg, ['#2f8f88', '#22736f', '#185957', '#104241', '#0a2e2e']);
  g(fg, 17, 26, { s: 1.15 });
  g(fg, 56, 52, { s: 1.15, flip: true, arms: 'up' });
  pair(fg);
  halo(bg, fg, '#fff0a0', 5, 0.25);
});

// 25
add('Amber', 'Gold on amber, with the creatures as the only dark things in the picture.', (bg, fg) => {
  dark(bg, ['#ffd768', '#f9bd44', '#eca232', '#d98727', '#bd6c1f']);
  g(fg, 17, 26, { s: 1.2 });
  g(fg, 55, 53, { s: 1.2, flip: true, arms: 'up' });
  pair(fg);
});

// 26
add('Sticker', 'The pair and one creature with a thick cream outline, like a sticker.', (bg, fg) => {
  P.vfade(bg, ['#4a2f72', '#3a2460', '#2c1b4c', '#20143a']);
  const s = new Grid();
  g(s, 52, 50, { s: 1.3, flip: true, arms: 'up' });
  pair(s, { ax: 27, ay: 41, bx: 43, by: 29 });
  fg.blit(s.clone().outline('#fff3df', 1.6, true)).blit(s);
});

// 27
add('Behind the Coin', 'A big coin struck with the two crowns, and someone peeking round it.', (bg, fg) => {
  dark(bg);
  g(fg, 19, 22, { s: 1.5, arms: 'fore' });
  const c = new Grid();
  c.disc(40, 40, 18, GOLD[4]).disc(40, 39.4, 17.4, GOLD[2]).disc(40, 39.4, 15, GOLD[4]).disc(40.5, 39.9, 14.4, GOLD[3]);
  c.paint((x, y, cur) => (cur === GOLD[2] && x + y < 58 ? GOLD[1] : null));
  fg.blit(c.outline(INK));
  const relief = [GOLD[0], GOLD[1], GOLD[1], GOLD[2], GOLD[4], GOLD[5], GOLD[5], GOLD[6]];
  const o = { pal: relief, gemA: null, gemB: null, W: 14, D: 5.2, hgt: 4.8, t: 3 };
  put(fg, cr(o), 44.5, 35, 12, { outline: GOLD[5], w: 0.5 });
  put(fg, cr(o), 36, 44, -14, { outline: GOLD[5], w: 0.5 });
});

// 28
add('Tug of War', 'Two of them pulling one crown between them while the other lies forgotten.', (bg, fg) => {
  lurk(bg, 31);
  P.shadow(bg, 36, 58, 28, 4);
  put(fg, cr({ W: 18, D: 6.5, hgt: 6, t: 3.8 }), 38, 52, 8);
  g(fg, 17, 36, { s: 1.4, arms: 'fore' });
  g(fg, 55, 36, { s: 1.4, arms: 'fore', flip: true });
  put(fg, cr({ W: 20, D: 7.5, hgt: 7, t: 4.2 }), 36, 34, -4);
  sparkles(fg, [[36, 22, 3]]);
  halo(bg, fg);
});

// 29
add('Into the Crowd', 'The two crowns tumbling down into a crowd of raised hands.', (bg, fg) => {
  dark(bg);
  const r = rng(52);
  for (let i = 0; i < 6; i++) g(bg, 10 + i * 10.5 + (r() - 0.5) * 3, 50 + (i % 2) * 3, { s: 1.05, dim: 0.45, flip: i > 2 });
  for (const [x, f, a] of [[14, false, 'up'], [28, false, 'both'], [44, true, 'both'], [58, true, 'up']]) g(fg, x, 58, { s: 1.3, arms: a, flip: f });
  put(fg, cr({ W: 19, D: 7, hgt: 6.5, t: 4 }), 46, 22, 28);
  put(fg, cr({ W: 19, D: 7, hgt: 6.5, t: 4 }), 26, 31, -24);
  sparkles(fg, [[36, 14, 2.5], [14, 20, 2]]);
  halo(bg, fg);
});

// 30
add('Close Up', 'The pair drawn large, with one of the greed looking through the gap between them.', (bg, fg) => {
  dark(bg);
  g(fg, 30, 26, { s: 1.9, look: 0.4 });
  const big = { W: 30, D: 11, hgt: 10, t: 6 };
  pair(fg, { ax: 25, ay: 48, ar: -18, bx: 50, by: 29, br: 16, a: big, b: big });
});
