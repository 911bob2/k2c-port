// SPDX-License-Identifier: AGPL-3.0-or-later
// Pixel-art rasteriser for the icons.
// Everything is described in a 72 x 72 "logical" grid (1.5 units of the 108-unit
// adaptive-icon canvas per cell; launchers show the central 48 x 48). Each logical
// cell is K x K real cells, so with K = 2 the visible art is 96 x 96 pixels:
// exactly 1 screen pixel per cell at 96 px and 2 at 192 px.

export const N = 72;
export const MID = N / 2;
export let K = 2;
export const setK = (k) => { K = k; };

const h2 = (v) => Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, '0');
const rgb = (c) => [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16));
export function mix(a, b, t) {
  const A = rgb(a), B = rgb(b);
  return '#' + A.map((v, i) => h2(v + (B[i] - v) * t)).join('');
}

const BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5];
/** Ordered-dither threshold in 0..1 for a position (dithers at real-cell size). */
export const bayer = (x, y) => (BAYER[(Math.floor(y * K) & 3) * 4 + (Math.floor(x * K) & 3)] + 0.5) / 16;
/** Pick from a list of tones by t in 0..1, dithered between neighbours. */
export function ramp(tones, t, x, y) {
  const f = Math.max(0, Math.min(0.9999, t)) * (tones.length - 1);
  const i = Math.floor(f);
  return tones[Math.min(tones.length - 1, i + (f - i > bayer(x, y) ? 1 : 0))];
}

/** Small seeded random source, so every build draws the same stars. */
export function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export class Grid {
  constructor() { this.k = K; this.n = N * K; this.c = new Array(this.n * this.n).fill(null); }
  /** Colour at a logical position. */
  get(x, y) {
    const ix = Math.floor(x * this.k), iy = Math.floor(y * this.k);
    return ix < 0 || iy < 0 || ix >= this.n || iy >= this.n ? null : this.c[iy * this.n + ix];
  }
  dget(ix, iy) { return ix < 0 || iy < 0 || ix >= this.n || iy >= this.n ? null : this.c[iy * this.n + ix]; }
  /** Fill size x size real cells at a logical position (size defaults to one logical cell). */
  set(x, y, v, size = this.k) {
    const ix = Math.floor(x * this.k), iy = Math.floor(y * this.k);
    for (let j = 0; j < size; j++) for (let i = 0; i < size; i++) {
      const px = ix + i, py = iy + j;
      if (v && px >= 0 && py >= 0 && px < this.n && py < this.n) this.c[py * this.n + px] = v;
    }
    return this;
  }
  clone() { const g = new Grid(); g.c = this.c.slice(); return g; }

  /** fn(x, y, current) at each real cell centre, in logical coordinates. */
  paint(fn) {
    const { n, k } = this;
    for (let iy = 0; iy < n; iy++) for (let ix = 0; ix < n; ix++) {
      const v = fn((ix + 0.5) / k, (iy + 0.5) / k, this.c[iy * n + ix]);
      if (v) this.c[iy * n + ix] = v;
    }
    return this;
  }

  /** Paint in a local frame: T = { x, y, rot (degrees), s (scale), flip }. */
  local(T, fn) {
    const r = ((T.rot || 0) * Math.PI) / 180, c = Math.cos(r), s = Math.sin(r), k = 1 / (T.s || 1);
    return this.paint((gx, gy) => {
      const dx = gx - T.x, dy = gy - T.y;
      let lx = (dx * c + dy * s) * k;
      const ly = (-dx * s + dy * c) * k;
      if (T.flip) lx = -lx;
      return fn(lx, ly, gx, gy);
    });
  }

  rect(x, y, w, h, col) { return this.paint((px, py) => (px >= x && px < x + w && py >= y && py < y + h ? col : null)); }
  disc(cx, cy, r, col) { return this.paint((px, py) => ((px - cx) ** 2 + (py - cy) ** 2 <= r * r ? (typeof col === 'function' ? col(px, py) : col) : null)); }
  seg(x0, y0, x1, y1, th, col) {
    const dx = x1 - x0, dy = y1 - y0, L2 = dx * dx + dy * dy || 1;
    return this.paint((px, py) => {
      const t = Math.max(0, Math.min(1, ((px - x0) * dx + (py - y0) * dy) / L2));
      const ex = px - (x0 + t * dx), ey = py - (y0 + t * dy);
      return ex * ex + ey * ey <= (th * th) / 4 ? col : null;
    });
  }
  poly(p, col) {
    return this.paint((px, py) => {
      let inside = false;
      for (let i = 0, j = p.length - 1; i < p.length; j = i++) {
        const [xi, yi] = p[i], [xj, yj] = p[j];
        if ((yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi) inside = !inside;
      }
      return inside ? col : null;
    });
  }

  /** Copy another grid's painted cells over this one. o.map(v, x, y) recolours, o.skip(x, y) drops cells (logical coordinates). */
  blit(g, o = {}) {
    const { n, k } = this;
    for (let iy = 0; iy < n; iy++) for (let ix = 0; ix < n; ix++) {
      const v = g.c[iy * n + ix];
      if (!v) continue;
      const x = (ix + 0.5) / k, y = (iy + 0.5) / k;
      if (o.skip && o.skip(x, y)) continue;
      this.c[iy * n + ix] = o.map ? o.map(v, x, y) : v;
    }
    return this;
  }

  /** An outline around everything painted so far; w is its width in logical cells. */
  outline(col, w = 1, diagonal = false) {
    const { n } = this;
    for (let pass = 0; pass < Math.max(1, Math.round(w * this.k)); pass++) {
      const add = [];
      for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
        if (this.c[y * n + x]) continue;
        const near = this.dget(x - 1, y) || this.dget(x + 1, y) || this.dget(x, y - 1) || this.dget(x, y + 1) ||
          (diagonal && (this.dget(x - 1, y - 1) || this.dget(x + 1, y - 1) || this.dget(x - 1, y + 1) || this.dget(x + 1, y + 1)));
        if (near) add.push(y * n + x);
      }
      for (const i of add) this.c[i] = col;
    }
    return this;
  }

  /** Distance in logical cells (up to max) from each empty real cell to the nearest painted one. */
  distance(max) {
    const { n, k } = this, m = Math.ceil(max * k);
    const d = new Float32Array(n * n).fill(max + 1);
    // two-pass chamfer distance, good enough for a banded glow
    const INF = 1e9, a = new Float32Array(n * n);
    for (let i = 0; i < n * n; i++) a[i] = this.c[i] ? 0 : INF;
    for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
      let v = a[y * n + x];
      if (x > 0) v = Math.min(v, a[y * n + x - 1] + 1);
      if (y > 0) v = Math.min(v, a[(y - 1) * n + x] + 1);
      if (x > 0 && y > 0) v = Math.min(v, a[(y - 1) * n + x - 1] + 1.414);
      if (x < n - 1 && y > 0) v = Math.min(v, a[(y - 1) * n + x + 1] + 1.414);
      a[y * n + x] = v;
    }
    for (let y = n - 1; y >= 0; y--) for (let x = n - 1; x >= 0; x--) {
      let v = a[y * n + x];
      if (x < n - 1) v = Math.min(v, a[y * n + x + 1] + 1);
      if (y < n - 1) v = Math.min(v, a[(y + 1) * n + x] + 1);
      if (x < n - 1 && y < n - 1) v = Math.min(v, a[(y + 1) * n + x + 1] + 1.414);
      if (x > 0 && y < n - 1) v = Math.min(v, a[(y + 1) * n + x - 1] + 1.414);
      a[y * n + x] = v;
    }
    for (let i = 0; i < n * n; i++) d[i] = Math.min(max + 1, a[i] / k);
    void m;
    return d;
  }

  /** Mirror top to bottom about a logical row (for reflections); returns a new grid. */
  flipV(row) {
    const g = new Grid(), { n, k } = this, r = Math.round(row * k);
    for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
      const v = this.c[y * n + x], ty = 2 * r - 1 - y;
      if (v && ty >= 0 && ty < n) g.c[ty * n + x] = v;
    }
    return g;
  }

  /** SVG paths, one per colour, with runs merged across and down. */
  toSVG() {
    const { n, k } = this;
    const by = new Map(), open = new Map();
    const out = (r) => { if (!by.has(r.col)) by.set(r.col, []); by.get(r.col).push(r); };
    for (let y = 0; y <= n; y++) {
      const seen = new Set();
      if (y < n) {
        let x = 0;
        while (x < n) {
          const col = this.c[y * n + x];
          if (!col) { x++; continue; }
          let e = x;
          while (e < n && this.c[y * n + e] === col) e++;
          const key = `${x},${e - x},${col}`;
          if (open.has(key)) open.get(key).h++;
          else open.set(key, { x, y, w: e - x, h: 1, col });
          seen.add(key);
          x = e;
        }
      }
      for (const [key, r] of open) if (!seen.has(key)) { out(r); open.delete(key); }
    }
    const f = (v) => +((v * 1.5) / k).toFixed(3);
    let s = '';
    for (const [col, list] of by) {
      s += `<path fill="${col}" d="${list.map((r) => `M${f(r.x)} ${f(r.y)}h${f(r.w)}v${f(r.h)}h-${f(r.w)}z`).join('')}"/>`;
    }
    return `<g shape-rendering="crispEdges">${s}</g>`;
  }
}

/** A soft banded glow in the background around whatever the foreground holds. */
export function glow(bg, fg, radius, colour, strength = 0.3, steps = 4) {
  const d = fg.distance(radius);
  let i = 0;
  bg.paint((x, y, cur) => {
    const q = d[i++];
    if (q <= 0 || q > radius || !cur) return null;
    const t = (1 - q / radius) ** 1.5 * strength;
    const k = Math.floor(t * steps + bayer(x, y) * 0.6) / steps;
    return k > 0 ? mix(cur, colour, Math.min(1, k)) : null;
  });
}

export function svgDoc(title, bgSVG, fgSVG) {
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 108 108" width="108" height="108">\n<title>${title}</title>\n` +
    `<g id="background">${bgSVG}</g>\n<g id="foreground">${fgSVG}</g>\n</svg>\n`;
}
