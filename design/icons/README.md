# K2C Port app icons

The chosen icons:

| App | Pick | Files |
|---|---|---|
| Patcher (`org.k2c.patcher`) | **The Pair on the Cog**: the game's two crowns in front of an iron cog | `chosen/patcher*` |
| The game | **Peeking Out**: one big crown with one of the Greed peering out of it, the second crown behind | `chosen/game*` |

The icons are this project's own work, under the same licence as the rest of the repository
(AGPL-3.0-or-later).

## `chosen/`

For each of `patcher` and `game`:

- `NAME.svg`: the whole icon (108 x 108 adaptive-icon canvas, `background` and `foreground` groups).
- `NAME-background.svg`, `NAME-foreground.svg`, `NAME-monochrome.svg`: the three adaptive-icon layers.
  The monochrome (themed) layer is one colour; lesser parts are at 45% so a launcher tints them lighter.

The SVGs are pixel art stored as rectangles (about 300 KB each) and are not suitable as Android vector
drawables, so the apps use PNG layers: `port/android-shell/res/mipmap-xxxhdpi/app_icon_*.png` (the game)
and `apps/android-patcher/app/src/main/res/mipmap-*/ic_launcher_*.png` (the patcher, scaled to Android's
five densities). The PC patcher draws its icon from `chosen/patcher.svg` when it is packaged.

## Regenerate

```
node design/icons/src/chosen.mjs
python design/icons/src/render_chosen.py
```

The first writes the SVGs in `chosen/`. The second (headless Chrome or Edge, and Pillow; nothing is
installed) writes, beside them and not tracked, the layers at 432 px (108 dp at xxxhdpi, three screen
pixels per art pixel; scale down by whole steps: 216, 144), the whole icon at 432 and 1024 px, and
`preview.png` (both icons under a round mask and a rounded square, and themed light and dark). The game's
432 px layers are byte for byte the files in `port/android-shell/res/mipmap-xxxhdpi/`.

`src/patcher.mjs` and `src/game.mjs` hold the compositions the choice was made from (the chosen ones are
`patcher[14]` and `game[11]`); `src/parts.mjs`, `src/scene.mjs` and `src/raster.mjs` are the drawing parts,
`src/render.py` the headless-browser helpers.

Everything was drawn from scratch by these scripts; there are no game files or downloaded images here. The
game icon is close to the official one in idea (round gold crowns, the Greed
drawn after the game's design).
