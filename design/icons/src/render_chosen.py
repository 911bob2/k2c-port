# SPDX-License-Identifier: AGPL-3.0-or-later
"""PNG exports of the chosen icons in design/icons/chosen/ (headless Chrome or Edge; nothing installed).

Layers at 432 px (108 dp at xxxhdpi, three screen pixels per art pixel), the whole icon at 432 and 1024 px,
and a preview strip showing each under round and squircle masks and as a themed icon.
"""
import shutil
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from render import shot

OUT = Path(__file__).resolve().parent.parent / "chosen"


def main():
    tmp = Path(tempfile.mkdtemp(prefix="k2c-icons-"))
    try:
        for key in ("patcher", "game"):
            for layer, sizes in (("", (432, 1024)), ("-background", (432,)), ("-foreground", (432,)), ("-monochrome", (432,))):
                for size in sizes:
                    page = tmp / "p.html"
                    page.write_text(
                        "<!doctype html><html style='background:transparent'><body style='margin:0;background:transparent'>"
                        f"<img src='{(OUT / (key + layer + '.svg')).as_uri()}' style='display:block;width:{size}px;height:{size}px'>",
                        encoding="utf-8")
                    target = OUT / f"{key}{layer}-{size}.png"
                    from render import run
                    target.unlink(missing_ok=True)
                    run(tmp, f"--window-size={size},{size}", "--default-background-color=00000000", f"--screenshot={target}", page.as_uri())
                    if not target.exists():
                        raise SystemExit(f"failed: {target}")
                    Image.open(target).save(target, optimize=True)
        # preview: each icon under a circle and a squircle-ish rounded square, and themed light/dark
        tile, pad = 192, 16
        strip = Image.new("RGB", (pad + 8 * (tile + pad), tile + 2 * pad), "#e9e6df")
        x = pad
        for key in ("patcher", "game"):
            full = Image.open(OUT / f"{key}-432.png").convert("RGBA")
            mono = Image.open(OUT / f"{key}-monochrome-432.png").convert("RGBA")
            view = full.crop((72, 72, 360, 360)).resize((tile, tile), Image.LANCZOS)   # the central 72 of 108
            mview = mono.crop((72, 72, 360, 360)).resize((tile, tile), Image.LANCZOS)
            for shape in ("circle", "round"):
                mask = Image.new("L", (tile * 4, tile * 4), 0)
                d = ImageDraw.Draw(mask)
                if shape == "circle":
                    d.ellipse((0, 0, tile * 4 - 1, tile * 4 - 1), fill=255)
                else:
                    d.rounded_rectangle((0, 0, tile * 4 - 1, tile * 4 - 1), radius=tile, fill=255)
                mask = mask.resize((tile, tile), Image.LANCZOS)
                strip.paste(view, (x, pad), mask)
                x += tile + pad
            circle = Image.new("L", (tile * 4, tile * 4), 0)
            ImageDraw.Draw(circle).ellipse((0, 0, tile * 4 - 1, tile * 4 - 1), fill=255)
            circle = circle.resize((tile, tile), Image.LANCZOS)
            for bgc, fgc in (("#d6e4f5", "#1d3a5f"), ("#2b3a4f", "#c5dcf7")):
                base = Image.new("RGBA", (tile, tile), bgc)
                ink = Image.new("RGBA", (tile, tile), fgc)
                base.paste(ink, (0, 0), mview.getchannel("A"))
                strip.paste(base.convert("RGB"), (x, pad), circle)
                x += tile + pad
        strip.save(OUT / "preview.png", optimize=True)
        print("chosen/: PNG layers and preview.png written")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
