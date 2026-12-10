// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Where the HUD numbers go and how large they are drawn (docs/port/mod-settings.md, "HUD numbers"),
// as pure arithmetic on screen pixels, and the '%' sign the game's menu font lacks. No Unity or
// game types: this file also compiles into the stand-alone tests under tests/unit/ui.

using System;

namespace K2C.Mod.Hud
{
    /// <summary>A rectangle in screen pixels, origin bottom left.</summary>
    public struct Box
    {
        public float X, Y, W, H;

        public Box(float x, float y, float w, float h)
        {
            X = x;
            Y = y;
            W = w;
            H = h;
        }

        public float XMax => X + W;
        public float YMax => Y + H;
        public float CenterX => X + W * 0.5f;
        public float CenterY => Y + H * 0.5f;

        public bool Contains(Box inner) => inner.X >= X && inner.Y >= Y && inner.XMax <= XMax && inner.YMax <= YMax;

        public bool Overlaps(Box other) => other.X < XMax && other.XMax > X && other.Y < YMax && other.YMax > Y;

        public override string ToString() => "[" + X + "," + Y + "," + W + "," + H + "]";
    }

    /// <summary>Which side of the pouch the numbers went to.</summary>
    public enum HudSide
    {
        Below,
        Above,
        Left,
        Right,
    }

    public static class HudLayout
    {
        /// <summary>The numbers take at most this share of their player's view in height.</summary>
        public const float MaxHeightShare = 1f / 12f;

        /// <summary>The sizes of the size option: Small, Medium, Large (multipliers 1 to 3).</summary>
        public const int Sizes = 3;

        /// <summary>
        /// Screen pixels per text pixel for the size option <paramref name="multiplier"/> (1 Small,
        /// 2 Medium, 3 Large), always a whole number, at least 1, so the pixel font stays crisp.
        /// The cap is the largest scale at which a text of <paramref name="referenceHeight"/> text
        /// pixels (two lines) takes at most <see cref="MaxHeightShare"/> of a view
        /// <paramref name="viewHeight"/> pixels high. Large: three game pixels
        /// (<paramref name="gamePixel"/> screen pixels each), or the cap when that is less.
        /// Small: one game pixel, or the cap when that is less. Medium: two game pixels, but
        /// below Large when a whole number lies strictly between Small and Large (so 1920x1080
        /// at the game pixel 2 gives 2, 3, 4 where Medium and Large were both 4); when none does,
        /// two game pixels or the cap as before, equal to one of its neighbours. Small and Large
        /// are as before; Medium is smaller than before only where it moves below Large.
        /// </summary>
        public static float Scale(float gamePixel, int multiplier, float viewHeight, float referenceHeight)
        {
            var pixel = Math.Max(1, (int)Math.Round(gamePixel));
            var size = Math.Min(Math.Max(1, multiplier), Sizes);
            if (referenceHeight <= 0f || viewHeight <= 0f) return pixel * size;
            var cap = Math.Max(1, (int)Math.Floor(viewHeight * MaxHeightShare / referenceHeight));
            var small = Math.Min(pixel, cap);
            var large = Math.Min(pixel * Sizes, cap);
            if (size == 1) return small;
            if (size == Sizes) return large;
            var medium = Math.Min(pixel * 2, cap);
            return large - small >= 2 ? Math.Min(medium, large - 1) : medium;
        }

        /// <summary>
        /// The shadow's offset in screen pixels: one game pixel, or one text pixel when the text
        /// was drawn smaller than the game's pixel.
        /// </summary>
        public static float ShadowPixels(float gamePixel, float scale) => Math.Max(1f, Math.Min((float)Math.Round(gamePixel), scale));

        /// <summary>
        /// Where a text of <paramref name="width"/> x <paramref name="height"/> screen pixels goes
        /// for a pouch at <paramref name="pouch"/>, inside the player's own <paramref name="view"/>
        /// (the whole screen, or its half in split screen): centred under the pouch with
        /// <paramref name="gap"/> pixels between when the pouch is in the upper half of the view,
        /// centred above it otherwise, or centred on the other side when only that one has room.
        /// When neither fits centred, beside the pouch on the side with more room, level with it.
        /// Inside the view whenever it is large enough; whole pixels.
        /// </summary>
        public static Box Place(Box pouch, float width, float height, Box view, float gap, out HudSide side)
        {
            var below = pouch.CenterY >= view.CenterY;
            for (var attempt = 0; attempt < 2; attempt++)
            {
                var under = attempt == 0 ? below : !below;
                var centred = Whole(new Box(pouch.CenterX - width * 0.5f, under ? pouch.Y - gap - height : pouch.YMax + gap, width, height));
                if (view.Contains(centred))
                {
                    side = under ? HudSide.Below : HudSide.Above;
                    return centred;
                }
            }
            var left = pouch.X - view.X > view.XMax - pouch.XMax;
            side = left ? HudSide.Left : HudSide.Right;
            var x = left ? pouch.X - gap - width : pouch.XMax + gap;
            var y = pouch.CenterY - height * 0.5f;
            return Whole(new Box(Clamp(x, view.X, view.XMax - width), Clamp(y, view.Y, view.YMax - height), width, height));
        }

        /// <summary>
        /// The player's view for a pouch: the whole <paramref name="screen"/>, or in split screen
        /// the half that holds the pouch's centre (top and bottom halves when the split line is
        /// horizontal, left and right otherwise).
        /// </summary>
        public static Box View(Box screen, bool split, bool horizontalLine, Box pouch)
        {
            if (!split) return screen;
            if (horizontalLine)
            {
                var half = (float)Math.Floor(screen.H * 0.5f);
                return pouch.CenterY >= screen.Y + half
                    ? new Box(screen.X, screen.Y + half, screen.W, screen.H - half)
                    : new Box(screen.X, screen.Y, screen.W, half);
            }
            var middle = (float)Math.Floor(screen.W * 0.5f);
            return pouch.CenterX >= screen.X + middle
                ? new Box(screen.X + middle, screen.Y, screen.W - middle, screen.H)
                : new Box(screen.X, screen.Y, middle, screen.H);
        }

        private static float Clamp(float value, float min, float max) => max < min ? min : Math.Min(Math.Max(value, min), max);

        private static Box Whole(Box box) =>
            new Box((float)Math.Round(box.X), (float)Math.Round(box.Y), box.W, box.H);
    }

    /// <summary>
    /// A '%' drawn by hand for the game's menu font (KingdomMenu has none, and Unity would draw it
    /// from a smooth system font): a 5 x 5 pattern on the font's own pixel grid, with the
    /// heavy two-pixel strokes of its digits. Original work.
    /// </summary>
    public static class PercentGlyph
    {
        public static readonly string[] Rows =
        {
            "##..#",
            "##.#.",
            "..#..",
            ".#.##",
            "#..##",
        };

        public const int Width = 5;
        public const int Height = 5;

        /// <summary>Font pixels from the glyph's left edge to the next letter's (one blank column).</summary>
        public const int Advance = Width + 1;

        /// <summary>Whether the pixel at (<paramref name="x"/>, <paramref name="y"/>) is drawn; y counts from the top.</summary>
        public static bool Lit(int x, int y) => x >= 0 && y >= 0 && x < Width && y < Height && Rows[y][x] == '#';

        /// <summary>The pattern as alpha bytes, bottom row first (the order textures take), 255 for a drawn pixel.</summary>
        public static byte[] Alpha()
        {
            var alpha = new byte[Width * Height];
            for (var y = 0; y < Height; y++)
                for (var x = 0; x < Width; x++)
                    alpha[(Height - 1 - y) * Width + x] = Lit(x, y) ? (byte)255 : (byte)0;
            return alpha;
        }
    }
}
