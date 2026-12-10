// SPDX-License-Identifier: AGPL-3.0-or-later
// Shared staging for the icons: placing things, backdrops, glow.
import { N, MID, K, Grid, mix, glow, ramp, bayer, rng } from './raster.mjs';
import * as P from './parts.mjs';
const { NIGHT, INK, sprite } = P;

/** Draw one thing (a function of local position) onto a layer, outlined. */
export function put(layer, fn, x, y, rot = 0, o = {}) {
  layer.blit(sprite([[{ x, y, rot, s: o.s, flip: o.flip }, fn]], o.outline === undefined ? INK : o.outline, o.w ?? 1));
  return layer;
}
/** Where a point in a tilted frame lands on the grid. */
export const loc = (T, lx, ly) => {
  const r = ((T.rot || 0) * Math.PI) / 180, c = Math.cos(r), s = Math.sin(r), k = T.s || 1;
  return [T.x + (lx * c - ly * s) * k, T.y + (lx * s + ly * c) * k];
};
/** The rotation that points a tool's handle (its local +y) along (dx, dy). */
export const aim = (dx, dy) => (Math.atan2(-dx, dy) * 180) / Math.PI;
export const halo = (bg, fg, col = '#ffb84a', r = 6, k = 0.3) => glow(bg, fg, r, col, k);
export const dark = (bg, tones = NIGHT, cx = MID, cy = MID, R = 44) => P.vignette(bg, tones, cx, cy, R);
/** A mirror image of the foreground in the backdrop below a waterline. */
export function reflect(bg, fg, row, waterCol, t = 0.55) {
  const g = fg.flipV(row);
  bg.blit(g, { map: (v) => mix(v, waterCol, t), skip: (x, y) => y < row || Math.floor((y - row) * 2) % 3 === 2 });
}
export function sparkles(g, list) { for (const [x, y, r = 3] of list) P.spark(g, x, y, r); }
export { N, MID, K, Grid, mix, glow, ramp, bayer, rng, P };
