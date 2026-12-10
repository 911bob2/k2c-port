// SPDX-License-Identifier: AGPL-3.0-or-later
// Building blocks of the icons: round crowns, masked creatures, a detailed cog, backdrops.
// All artwork is drawn from scratch by these functions; nothing is sampled or traced from the game.
import { N, MID, Grid, mix, ramp, bayer, rng } from './raster.mjs';

// Eight tones each, light to dark.
export const GOLD = ['#fff6b0', '#ffdf5a', '#f7bd33', '#e0952a', '#b56a1c', '#7c4513', '#48260e', '#24130c'];
export const SILVER = ['#ffffff', '#e6e8f2', '#c3c7d8', '#989db6', '#6d7190', '#474a66', '#2b2c42', '#17171f'];
export const TEAL = ['#e2fff6', '#9cf0dc', '#56d0bb', '#2fa596', '#1f7a72', '#175a58', '#0f3c40', '#0a2428'];
export const ROSE = ['#ffe6f2', '#ffb0d6', '#f070b0', '#cc4792', '#9a2f78', '#6c2060', '#431543', '#250c28'];
export const STEEL = ['#f4f6fb', '#d5d9e4', '#aab0c2', '#7f869c', '#5a6078', '#3d4258', '#272a3a', '#16171f'];
export const IRON = ['#b9bdd0', '#8f94ac', '#6c7190', '#525674', '#3d4059', '#2c2e43', '#1e1f30', '#131420'];
export const COPPER = ['#ffe0c0', '#f7b088', '#e08458', '#c0623c', '#96452a', '#6c2f1e', '#451d14', '#28100c'];
export const WOOD = ['#e0a868', '#c08748', '#9a6432', '#744624', '#4f2d18', '#2f1a0f'];
export const INK = '#150d1c';
export const NIGHT = ['#3a2a52', '#2c2042', '#211833', '#181226', '#110c1b'];
export const BODY = ['#50506e', '#383850', '#27273b', '#19192a', '#101020'];
export const MASK = ['#fff0f8', '#ffb4da', '#f06cb0', '#b83c8a', '#6c2060'];
export const BONE = ['#ffffff', '#ece6da', '#cfc6b4', '#a59a88', '#6c6258'];

const cl = (i) => Math.max(0, Math.min(7, i));

// ------------------------------------------------------------------ crowns

/**
 * A round crown (a circlet seen from a little above) as a function of local position.
 * o: W width, D depth of the opening, hgt wall height, t tooth height, n teeth across the front,
 *    teeth 'merlon' | 'spike' | 'ball' | 'wave' | 'fleur', pal, gemA, gemB.
 */
export function crown(opt = {}) {
  const o = { W: 24, D: 9, hgt: 8, t: 5, n: 5, teeth: 'merlon', pal: GOLD, gemA: '#e8437a', gemB: '#58d6c0', part: 'all', ...opt };
  const { W, D, hgt, t, n, teeth, pal: P } = o, hw = W / 2;
  const near = o.part !== 'back', far = o.part !== 'front';
  // tooth height at position th (0..1 round the visible half)
  const prof = (th) => {
    const q = (th * n) % 1, c = Math.abs(q - 0.5) * 2, k = Math.floor(th * n);
    if (teeth === 'merlon') return c < 0.6 ? t : 0;
    if (teeth === 'spike') return t * (1 - c);
    if (teeth === 'wave') return t * (0.5 + 0.5 * Math.cos(c * Math.PI));
    if (teeth === 'fleur') return t * (k % 2 === (n % 2 === 1 ? 0 : 1) ? 1 : 0.55) * (1 - c ** 1.4);
    return t * 0.72 * Math.max(0, 1 - c * c * 1.15); // ball: a low arch under a pearl
  };
  const pearls = [];
  if (teeth === 'ball') for (let k = 0; k < n; k++) pearls.push((k + 0.5) / n);
  return (x, y) => {
    if (Math.abs(x) > hw + 1.6) return null;
    const inX = Math.abs(x) <= hw;
    const e = inX ? (D / 2) * Math.sqrt(1 - (x / hw) ** 2) : 0;
    const a = inX ? Math.asin(x / hw) : 0, th = a / Math.PI + 0.5;
    // pearls sit on the tips (front) and behind (back)
    for (const pt of pearls) {
      const pa = (pt - 0.5) * Math.PI, px = hw * Math.sin(pa), pe = (D / 2) * Math.cos(pa);
      const fy = pe - prof(pt) - 0.9, dd = Math.hypot(x - px, y - fy);
      if (near && dd <= 1.5) return dd < 0.75 && x - px < 0.2 && y - fy < 0.2 ? P[0] : x - px > 0.5 || y - fy > 0.6 ? P[3] : P[1];
    }
    if (!inX) return null;
    // light comes from the upper left: brightest about a third of the way round
    const b = Math.cos(a + 0.62);
    const tf = 1.25 + (1 - b) * 2.05;
    const tone = Math.floor(tf + 0.5 + (bayer(x, y) - 0.5) * 0.45);
    const v = y - e;
    if (near && v >= 0 && v <= hgt) {
      const gv = hgt * 0.58;
      if (o.gemA) {
        const m = Math.abs(x) + Math.abs(v - gv);
        if (m < 2.1) return m < 0.9 && x < 0.3 && v < gv ? mix(o.gemA, '#ffffff', 0.6) : x + (v - gv) > 0.9 ? mix(o.gemA, '#000000', 0.3) : o.gemA;
        if (m < 2.9) return P[5];
      }
      if (o.gemB) for (const ga of [-0.72, 0.72]) {
        const gx = hw * Math.sin(ga), ge = (D / 2) * Math.cos(ga), dd = Math.hypot(x - gx, y - (ge + gv));
        if (dd < 1.25) return dd < 0.6 && x < gx ? mix(o.gemB, '#ffffff', 0.55) : o.gemB;
        if (dd < 1.9) return P[5];
      }
      if (v < 0.6) return P[0];
      if (v < 1.2) return P[cl(tone + 1)];
      if (v > hgt - 0.6) return P[cl(tone + 3)];
      if (v > hgt - 1.7) return P[cl(tone + 2)];
      if (Math.abs(v - hgt * 0.3) < 0.3) return P[cl(tone + 1)];
      return P[cl(tone)];
    }
    const ph = prof(th);
    if (near && v < 0 && v >= -ph) return P[cl(tone - (v < -ph + 0.7 ? 1 : 0) + (v > -0.6 ? 1 : 0))];
    if (!far) return null;
    // the inside of the far wall, then its teeth
    if (y >= -e && y < e) {
      const w = y + e;
      if (w < 0.6) return P[3];
      if (w < hgt * 0.95) return P[x < -hw * 0.15 ? 6 : 5];
      return P[7];
    }
    const vb = y + e, pb = ph * 0.85;
    if (vb < 0 && vb >= -pb) return P[cl((x < 0 ? 4 : 3) + (vb < -pb + 0.7 ? -1 : 0))];
    return null;
  };
}

/** The square crown on the cog (the composition "As Before, Sharper"). */
export function boxCrown(opt = {}) {
  const o = { W: 22, H: 14, D: 5, n: 3, pal: GOLD, gemA: '#e8437a', gemB: '#58d6c0', ...opt };
  const { W, H, D, n, pal: P } = o, hw = W / 2, hh = H / 2, k = 0.84;
  const bandH = Math.max(4, Math.round(H * 0.42)), yb = hh - bandH;
  const shape = (x, y) => {
    if (Math.abs(x) > hw || y > hh || y < -hh) return 0;
    if (y >= yb) return 2;
    return Math.floor(Math.max(0, Math.min(0.9999, (x + hw) / W)) * (2 * n - 1)) % 2 === 0 ? 1 : 0;
  };
  return (x, y) => {
    const fy = y - D / 2, f = shape(x, fy);
    if (f) {
      const xr = x / hw;
      let tn = xr < -0.6 ? 1 : xr < 0.1 ? 2 : xr < 0.62 ? 3 : 4;
      if (f === 2) {
        const by = fy - yb, gy = yb + bandH / 2 + 0.2;
        if (Math.abs(x) + Math.abs(fy - gy) < 2) return o.gemA;
        for (const gx of [-hw * 0.56, hw * 0.56]) if (Math.hypot(x - gx, fy - gy) < 1.2) return o.gemB;
        if (by < 0.6) tn = 0; else if (by >= bandH - 1.2) tn += 2; else tn += 1;
      } else if (fy + hh < 0.7) tn -= 1;
      return P[cl(tn)];
    }
    const b = shape(x / k, y + D / 2);
    if (b) return P[cl((x < 0 ? 4 : 5) + (b === 2 ? 1 : 0))];
    const ax = Math.abs(x);
    if (ax <= hw && ax >= hw * k) {
      const fr = (hw - ax) / (hw * (1 - k));
      if (y >= yb + D / 2 - fr * D && y <= hh + D / 2 - fr * D) return P[x < 0 ? 5 : 6];
    }
    if (ax < hw * k && y > yb - D / 2 && y < hh + D / 2) return P[7];
    return null;
  };
}

/** A sprite: paint some parts into a fresh grid, then give it a dark outline. */
export function sprite(parts, outline = INK, w = 1) {
  const g = new Grid();
  for (const [T, fn] of parts) g.local(T, fn);
  if (outline) g.outline(outline, w);
  return g;
}

// ------------------------------------------------------------------ creatures

const CLOAK = ['#a3b8aa', '#80998c', '#627d74', '#48615d', '#32464a', '#202e36'];
const DARKB = ['#50506e', '#383850', '#27273b', '#19192a'];
export const VOID = '#120a22';
export const FACE = ['#ff5cc0', '#d62aa4', '#9a2298', '#6c1e84', '#4a1668'];
const SKULL = ['#f4f6f8', '#d3dae0', '#adb8c4', '#828d9c', '#4c5464'];
const DIMTO = '#150d1c';

/** The hooded head: cloak hood, the dark opening, the purple glow inside; o.masked adds the pale mask. */
function head(x, y, o) {
  const fx = 2.4 + (o.look || 0) * 1.1, fy = -3;
  if (o.masked) {
    const mx = x - (fx - 0.2), my = y - (fy - 3.5);
    if (Math.abs(mx) <= 3.4 && Math.abs(my) <= 2.6 && !(Math.abs(mx) > 2.6 && Math.abs(my) > 1.8)) {
      for (const ex of [-1.5, 1.4]) if (Math.abs(mx - ex) < 0.9 && Math.abs(my - 0.5) < 0.95) return VOID;
      return my < -1.7 ? SKULL[0] : mx > 2.3 || my > 1.7 ? SKULL[3] : mx < -1.6 ? SKULL[1] : SKULL[2];
    }
    const cx2 = x - (fx + 0.1), cy2 = y - (fy + 3.3);
    if (Math.abs(cx2) <= 2.3 && Math.abs(cy2) <= 0.9 && !(Math.abs(cx2) > 1.6 && cy2 > 0.2)) return cy2 > 0.2 ? SKULL[3] : SKULL[1];
  }
  const cx = (x - fx) / 2.7, cy = (y - fy) / 3.4, c = cx * cx + cy * cy;
  if (c <= 1) {
    const gx = (x - (fx + 0.15)) / 1.7, gy = (y - (fy + 0.2)) / 2.5;
    if (gx * gx + gy * gy <= 1) {
      // mostly purple, with a ragged patch of magenta towards the upper front
      const t = gy * 0.8 - gx * 0.35 + 0.16 * Math.sin(gx * 5.1 + 1) + 0.13 * Math.cos(gy * 4.3);
      return t < -0.62 ? FACE[0] : t < -0.22 ? FACE[1] : t < 0.3 ? FACE[2] : FACE[3];
    }
    return VOID;
  }
  const dx = (x - 0.5) / 4.7, dy = (y + 3.5) / 4.9;
  if (dx * dx + dy * dy <= 1) {
    if (c <= 1.5) return CLOAK[4];
    const q = dx * 0.6 + dy;
    return q < -0.6 ? CLOAK[0] : q < -0.05 ? CLOAK[1] : q < 0.45 ? CLOAK[2] : CLOAK[3];
  }
  return null;
}

/**
 * One of the Greed, drawn our own way after the game's design: a hunched figure in a grey-green hooded
 * cloak, dark body and thin legs, and where a face should be a dark opening with a purple-magenta glow.
 * o: arms 'none' | 'up' | 'both' | 'fore', masked (a pale mask over the brow), look (-1..1 shifts the face),
 *    dim (0..1 sinks it into the dark; the glow fades less).
 * About 12 wide and 18 tall, origin at the middle of the body, facing right.
 */
export function greed(opt = {}) {
  const o = { arms: 'none', look: 0, dim: 0, ...opt };
  const segD = (x, y, x0, y0, x1, y1) => {
    const dx = x1 - x0, dy = y1 - y0, t = Math.max(0, Math.min(1, ((x - x0) * dx + (y - y0) * dy) / (dx * dx + dy * dy)));
    return Math.hypot(x - (x0 + t * dx), y - (y0 + t * dy));
  };
  const raw = (x, y) => {
    const arm = (x0, y0, x1, y1) => {
      if (Math.hypot(x - x1, y - y1) <= 1.25) return DARKB[0];
      return segD(x, y, x0, y0, x1, y1) <= 0.8 ? DARKB[1] : null;
    };
    if (o.arms === 'up' || o.arms === 'both') { const c = arm(3.2, 2, 7.5, -6.5); if (c) return c; }
    if (o.arms === 'fore') { const c = arm(3.4, 2.2, 9, 0.8); if (c) return c; const c2 = arm(2.4, 3.6, 7.8, 3.8); if (c2) return c2; }
    const hd = head(x, y, o);
    if (hd) return hd;
    if (o.arms === 'both') { const c = arm(-3.6, 1.5, -6.6, -7); if (c) return c; }
    // the cloak hanging down the back, ragged at the hem
    const hem = 5.3 + (Math.floor((x + 20) * 1.1) % 2 ? 0.9 : 0);
    if (x <= 1.4 && y <= hem && ((x + 1.6) / 4.7) ** 2 + ((y - 1.4) / 5.9) ** 2 <= 1) {
      if (y > hem - 1) return CLOAK[4];
      if (x < -4.6 + (y > 2 ? 0.5 : 0)) return CLOAK[1];
      return Math.floor((x + 20) * 0.85) % 2 ? CLOAK[3] : CLOAK[2];
    }
    // dark body and thin legs
    if (((x - 1.9) / 2.9) ** 2 + ((y - 2.6) / 3.9) ** 2 <= 1) return x > 3.2 ? DARKB[2] : DARKB[1];
    if (segD(x, y, 0.3, 5, -0.7, 8.4) <= 0.75 || segD(x, y, 2.7, 5, 3.5, 8.4) <= 0.75) return DARKB[2];
    if (y > 8.1 && y <= 9.1 && ((x > -1.8 && x < 0.9) || (x > 2.6 && x < 5.2))) return DARKB[3];
    return null;
  };
  if (!o.dim) return raw;
  return (x, y) => { const v = raw(x, y); return v && mix(v, DIMTO, FACE.includes(v) ? o.dim * 0.3 : o.dim); };
}

/** Only the hooded head, for huge or tiny faces in the backdrop. */
export function hoodFace(opt = {}) {
  const o = { look: 0, dim: 0, ...opt };
  if (!o.dim) return (x, y) => head(x, y, o);
  return (x, y) => { const v = head(x, y, o); return v && mix(v, DIMTO, FACE.includes(v) ? o.dim * 0.3 : o.dim); };
}

// ------------------------------------------------------------------ machinery

/** A cog with bevelled teeth, a groove, bolts and a hub. o: r, n, tl, hole, pal, bolts. */
export function gear(opt = {}) {
  const o = { r: 17, n: 10, tl: 4, hole: 0, pal: IRON, bolts: 5, ...opt };
  const { r, n, tl, hole, pal: P } = o;
  return (x, y) => {
    const rr = Math.hypot(x, y), ang = Math.atan2(y, x);
    const ph = ((((ang / (2 * Math.PI)) * n) % 1) + 1) % 1, c = Math.abs(ph - 0.5) * 2;
    const tooth = c < 0.42 ? tl : c < 0.62 ? (tl * (0.62 - c)) / 0.2 : 0;
    const rad = r + tooth;
    if (rr > rad || rr < hole) return null;
    const lit = rr > 0.01 ? (-x - y) / (rr * 1.414) : 0; // 1 facing the light, -1 away
    if (rr > rad - 0.9) return P[lit > 0.25 ? 1 : lit < -0.25 ? 6 : 3];
    if (hole && rr < hole + 0.9) return P[lit > 0.25 ? 6 : lit < -0.25 ? 1 : 4];
    if (rr > r - 0.5 && tooth > 0.5) return P[3];
    if (Math.abs(rr - r * 0.74) < 0.45) return P[5];
    if (Math.abs(rr - (r * 0.74 - 0.7)) < 0.3) return P[2];
    if (o.bolts) for (let k = 0; k < o.bolts; k++) {
      const ba = (k / o.bolts) * 2 * Math.PI + 0.3, bx = r * 0.52 * Math.cos(ba), by = r * 0.52 * Math.sin(ba), dd = Math.hypot(x - bx, y - by);
      if (dd < 1.5) return dd < 0.7 && x < bx && y < by ? P[1] : dd > 1 ? P[6] : P[4];
    }
    if (!hole && rr < r * 0.26) return rr > r * 0.26 - 0.8 ? P[lit > 0 ? 1 : 5] : P[2];
    return P[rr < r * 0.74 ? 3 : 2 + (bayer(x, y) < 0.5 - lit * 0.5 ? 1 : 0)];
  };
}

export function hammer(o = {}) {
  const { L = 22, hw = 7, hh = 4.5 } = o;
  return (x, y) => {
    if (Math.abs(x) <= hw && Math.abs(y) <= hh) {
      if (x < -hw + 1.2) return STEEL[1];
      if (x > hw - 1.2) return STEEL[4];
      if (y < -hh + 0.8) return STEEL[0];
      if (y > hh - 1) return STEEL[4];
      return y < 0 ? STEEL[1] : STEEL[2];
    }
    if (Math.abs(x) <= 1.6 && y > hh && y <= L) return y < hh + 1.6 ? GOLD[2] : x < -0.4 ? WOOD[1] : x > 0.7 ? WOOD[3] : WOOD[2];
    return null;
  };
}

export function wrench(o = {}) {
  const { L = 20, pal = STEEL } = o;
  return (x, y) => {
    const tone = x < -1 ? pal[1] : x > 1.2 ? pal[3] : pal[2];
    if (x * x + y * y <= 42 && !(Math.abs(x) < 2.3 && y < -0.5)) return tone;
    if (Math.abs(x) <= 2.3 && y >= 4 && y <= L) return tone;
    const ry = y - (L + 2.5), rr = x * x + ry * ry;
    if (rr <= 20 && rr >= 3.6) return tone;
    return null;
  };
}

/** A four-point sparkle, straight onto a grid. */
export function spark(g, cx, cy, r, c0 = '#ffffff', c1 = '#ffe27a') {
  g.paint((x, y) => {
    const dx = Math.abs(x - cx), dy = Math.abs(y - cy);
    if ((dx < 0.45 && dy <= r) || (dy < 0.45 && dx <= r)) return dx + dy < r * 0.5 ? c0 : c1;
    if (dx + dy <= r * 0.5) return dx + dy < r * 0.25 ? c0 : c1;
    return null;
  });
}

// ------------------------------------------------------------------ backdrops

export function vignette(g, tones, cx = MID, cy = MID, R = 44) {
  return g.paint((x, y) => ramp(tones, Math.hypot(x - cx, y - cy) / R, x, y));
}
export function vfade(g, tones, y0 = 0, y1 = N) {
  return g.paint((x, y) => (y >= y0 && y < y1 ? ramp(tones, (y - y0) / (y1 - y0), x, y) : null));
}
export function stars(g, seed, n, cols = ['#cfd6f0', '#8f97c4'], yMax = N) {
  const r = rng(seed);
  for (let i = 0; i < n; i++) g.set(r() * N, r() * yMax, cols[i % cols.length], 1);
  return g;
}
/** Small purple glows in the dark: faces under hoods, far off. list of [x, y, size]. */
export function eyes(g, list, col = '#d62aa4', dim = '#4a1668') {
  for (const [x, y, s = 1.6] of list) {
    g.rect(x - 0.7, y - 0.7, s + 1.4, s * 1.5 + 1.4, dim);
    g.rect(x, y, s, s * 1.5, col);
    g.rect(x, y + s * 0.7, s, s * 0.8, '#7c1f8c');
    g.set(x, y, '#ff8ad2', 1);
  }
  return g;
}
export function blob(g, cx, cy, rx, ry, col) {
  return g.paint((x, y) => (((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1 ? (typeof col === 'function' ? col(x, y) : col) : null));
}
/** Dark curling shapes creeping in from the edges. */
export function tendrils(g, col, seed = 3, count = 5, lit = null) {
  const r = rng(seed);
  for (let i = 0; i < count; i++) {
    const side = i % 4;
    let x = side === 0 ? 0 : side === 1 ? N : r() * N, y = side === 2 ? N : side === 3 ? 0 : r() * N;
    let ang = Math.atan2(MID - y, MID - x) + (r() - 0.5);
    let w = 7 + r() * 4;
    for (let k = 0; k < 24 && w > 1; k++) {
      g.disc(x, y, w / 2, col);
      if (lit) g.disc(x - w * 0.15, y - w * 0.15, w * 0.28, lit);
      ang += Math.sin(k * 0.5 + i) * 0.28;
      x += Math.cos(ang) * 1.5; y += Math.sin(ang) * 1.5; w *= 0.93;
    }
  }
  return g;
}
export function water(g, y0, tones, seed = 5, glint = null) {
  vfade(g, tones, y0, N);
  if (glint) {
    const r = rng(seed);
    for (let i = 0; i < 26; i++) { const y = y0 + 1 + Math.floor(r() * (N - y0 - 2)), x = Math.floor(r() * N), w = 2 + Math.floor(r() * 5); g.rect(x, y, w, 0.5, glint); }
  }
  return g;
}
export function moon(g, cx, cy, r, cols = ['#fbf6da', '#e4dcb4', '#c9c094']) {
  g.disc(cx, cy, r, (x, y) => (Math.hypot(x - cx - r * 0.25, y - cy + r * 0.2) > r * 0.95 ? cols[1] : cols[0]));
  g.disc(cx - r * 0.3, cy + r * 0.25, r * 0.18, cols[2]).disc(cx + r * 0.25, cy - r * 0.35, r * 0.12, cols[2]);
  return g;
}
export function shadow(g, cx, cy, rx, ry, col = '#0b0710', amount = 0.55) {
  return g.paint((x, y, cur) => (cur && ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1 ? mix(cur, col, amount) : null));
}

/** One icon: build(bg, fg) paints the two layers; they are turned into SVG straight away. */
export function icon(name, idea, build) {
  const bg = new Grid(), fg = new Grid();
  build(bg, fg);
  return { name, idea, bg: bg.toSVG(), fg: fg.toSVG() };
}
