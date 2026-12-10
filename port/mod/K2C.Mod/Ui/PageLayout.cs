// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The Mod page's list of entries as arithmetic (docs/port/mod-settings.md, "Room"): how many rows
// the panel holds under its fixed lines, which of them are shown (a window that follows the
// selection, one row ahead where the list goes on), the scroll markers, and the fit check that
// `mod_ui fit` reports. No Unity or game types: this file also compiles into the stand-alone
// tests under tests/unit/ui.

using System;
using System.Collections.Generic;
using System.Globalization;
using K2C.Mod.Hud;

namespace K2C.Mod.Ui
{
    public static class PageLayout
    {
        /// <summary>
        /// The panel's frame, in its own units: the backdrop's outer edge to the inner line of its
        /// border (17 screen pixels at 4.15 pixels per unit on the emulator's 1200 x 540 picture).
        /// Rows, the description and the build's line stay inside it.
        /// </summary>
        public const float PanelInset = 4f;

        /// <summary>
        /// The room between the description's line and the build's line (canvas units). The
        /// description's text sits on its line's bottom, so its last line keeps this gap at one,
        /// two and three lines (plus the build line's own blank above its letters).
        /// </summary>
        public const float DescriptionGap = 6f;

        /// <summary>The height of the spacer row that makes <see cref="DescriptionGap"/> in a column with <paramref name="spacing"/> between its rows.</summary>
        public static float GapRowHeight(float spacing) => Math.Max(0f, DescriptionGap - 2f * spacing);

        /// <summary>Rounding allowed when a rectangle is compared with the panel (canvas units).</summary>
        public const float Tolerance = 0.5f;

        /// <summary>
        /// How many rows of <paramref name="rowHeight"/>, <paramref name="spacing"/> apart, fit in
        /// <paramref name="space"/> together with the column's other parts
        /// (<paramref name="fixedHeight"/>: the padding above the rows, the description, the
        /// build's line and the spacing between them). At least 1: a page always shows a row.
        /// </summary>
        public static int Capacity(float space, float rowHeight, float spacing, float fixedHeight)
        {
            if (rowHeight <= 0f || rowHeight + spacing <= 0f) return 1;
            // n rows take n * rowHeight + (n - 1) * spacing.
            var rows = (int)Math.Floor((space - fixedHeight + spacing) / (rowHeight + spacing) + 1e-4);
            return Math.Max(1, rows);
        }

        /// <summary>Rows shown at once: the capacity, or fewer when the list is shorter.</summary>
        public static int Shown(int count, int capacity) => Math.Max(0, Math.Min(count, Math.Max(1, capacity)));

        /// <summary>
        /// The rows kept between the selected row and the window's edge where the list goes on:
        /// one, so the next row a pad or the arrow keys move to is already on screen; none in a
        /// window of fewer than three rows.
        /// </summary>
        public static int Margin(int capacity) => capacity >= 3 ? 1 : 0;

        /// <summary>
        /// The first row shown, for <paramref name="count"/> rows and room for
        /// <paramref name="capacity"/>: <paramref name="first"/> moved as little as needed to show
        /// the row at <paramref name="selected"/> (-1: none) with <see cref="Margin"/> rows beyond
        /// it where the list goes on; never past either end.
        /// </summary>
        public static int Window(int first, int count, int capacity, int selected)
        {
            capacity = Math.Max(1, capacity);
            if (count <= capacity) return 0;
            var last = count - capacity;
            first = Clamp(first, 0, last);
            if (selected < 0 || selected >= count) return first;
            var margin = Margin(capacity);
            if (selected < first + margin) first = selected - margin;
            else if (selected > first + capacity - 1 - margin) first = selected - (capacity - 1 - margin);
            return Clamp(first, 0, last);
        }

        /// <summary>Rows hidden above the window.</summary>
        public static bool MoreAbove(int first, int count, int capacity) => count > Math.Max(1, capacity) && first > 0;

        /// <summary>Rows hidden below the window.</summary>
        public static bool MoreBelow(int first, int count, int capacity) => count > Math.Max(1, capacity) && first + Math.Max(1, capacity) < count;

        /// <summary>
        /// The window for a selection that moved (a pad, the arrow keys, a page action): as it is
        /// while it shows the row at <paramref name="selected"/>, so a tap on a shown row never
        /// moves the list under the finger; else <see cref="Window"/>, which brings the row in
        /// with <see cref="Margin"/> rows beyond it. Always kept inside the list.
        /// </summary>
        public static int Follow(int first, int count, int capacity, int selected)
        {
            capacity = Math.Max(1, capacity);
            first = Window(first, count, capacity, -1);
            if (selected < 0 || selected >= count || (selected >= first && selected < first + capacity)) return first;
            return Window(first, count, capacity, selected);
        }

        /// <summary>Rows a tap on a marker moves the window: a page, keeping one row of the old page in sight (one row for a window of one or two).</summary>
        public static int Page(int capacity) => Math.Max(1, capacity - 1);

        /// <summary>
        /// The window moved by <paramref name="rows"/> (negative: up), for a marker (a
        /// <see cref="Page"/>) or the mouse wheel (one row); never past either end.
        /// </summary>
        public static int Scroll(int first, int count, int capacity, int rows) => Window(first + rows, count, capacity, -1);

        /// <summary>
        /// The row to select after the window moved without the selection (a marker, the mouse
        /// wheel): <paramref name="selected"/> while the window shows it, else the shown row
        /// nearest to it, so the selected row is always in sight and the window stays where the
        /// player put it. -1 (nothing selected) stays -1.
        /// </summary>
        public static int KeepSelection(int first, int count, int capacity, int selected)
        {
            if (selected < 0 || count <= 0) return selected;
            var shown = Shown(count, capacity);
            first = Window(first, count, capacity, -1);
            return Clamp(selected, first, first + shown - 1);
        }

        // ---- the fit check ------------------------------------------------------------------------

        /// <summary>One entry of the page as the fit check sees it.</summary>
        public sealed class RowFit
        {
            public string Key;
            /// <summary>The entry shows itself (its row is active).</summary>
            public bool Visible;
            /// <summary>The row is in the window: drawn and taking taps.</summary>
            public bool Shown;
            /// <summary>Up and down from the row next to it (or BACK) lead to it: a pad and the arrow keys reach it.</summary>
            public bool Wired;
            /// <summary>Where it is drawn (panel units), when shown.</summary>
            public Box Rect;
        }

        /// <summary>What the page has and where, for <see cref="Problems"/>.</summary>
        public sealed class PageFit
        {
            /// <summary>The panel inside its frame (panel units).</summary>
            public Box Inside;
            /// <summary>The screen in the same units (the root canvas).</summary>
            public Box Screen;
            public bool HasScreen;
            public List<RowFit> Rows = new List<RowFit>();
            /// <summary>The description's line, as tall as the tallest description needs.</summary>
            public Box Description;
            public bool HasDescription;
            /// <summary>The height the tallest description needs at the line's width, and whose it is.</summary>
            public float DescriptionNeed;
            public string DescriptionNeedKey;
            /// <summary>The build's line under it.</summary>
            public Box Version;
            public bool HasVersion;
            /// <summary>The description's text sits on its line's bottom (a steady gap to the build's line).</summary>
            public bool DescriptionBottomAligned;
            /// <summary>A marker for hidden rows above / below is shown inside the panel and takes taps.</summary>
            public bool UpMarker;
            public bool DownMarker;
        }

        /// <summary>
        /// Everything wrong with the page as laid out: a shown row, the description or the build's
        /// line outside the panel's frame, the panel off the screen, shown rows that overlap or
        /// leave a gap a hidden row should fill, the description over the rows or shorter than a
        /// description needs, and a hidden row
        /// that a pad cannot move to or that no marker a finger can tap leads to. Empty when the
        /// page is right.
        /// </summary>
        public static List<string> Problems(PageFit page)
        {
            var problems = new List<string>();
            if (page == null) return problems;
            var inside = Grow(page.Inside, Tolerance);
            if (page.HasScreen && !Grow(page.Screen, Tolerance).Contains(page.Inside))
                problems.Add("the panel " + Show(page.Inside) + " is not on the screen " + Show(page.Screen));
            var visible = page.Rows.FindAll(row => row.Visible);
            int firstShown = -1, lastShown = -1;
            for (var n = 0; n < visible.Count; n++)
            {
                if (!visible[n].Shown) continue;
                if (firstShown < 0) firstShown = n;
                lastShown = n;
            }
            RowFit previous = null;
            for (var n = 0; n < visible.Count; n++)
            {
                var row = visible[n];
                if (!row.Wired) problems.Add("row " + row.Key + " is not in the pad's path (up and down do not reach it)");
                if (row.Shown)
                {
                    if (!inside.Contains(row.Rect)) problems.Add("row " + row.Key + " " + Show(row.Rect) + " is outside the panel " + Show(page.Inside));
                    if (previous != null && previous.Rect.Y < row.Rect.YMax - 1f)
                        problems.Add("row " + row.Key + " overlaps row " + previous.Key);
                    previous = row;
                    continue;
                }
                if (firstShown < 0) problems.Add("row " + row.Key + " is hidden and no row is shown");
                else if (n < firstShown)
                {
                    if (!page.UpMarker) problems.Add("row " + row.Key + " is hidden above with no marker to tap");
                }
                else if (n > lastShown)
                {
                    if (!page.DownMarker) problems.Add("row " + row.Key + " is hidden below with no marker to tap");
                }
                else problems.Add("row " + row.Key + " is hidden between shown rows");
            }
            if (page.HasDescription)
            {
                if (!inside.Contains(page.Description))
                    problems.Add("the description " + Show(page.Description) + " is outside the panel " + Show(page.Inside));
                if (previous != null && page.Description.YMax > previous.Rect.Y + 1f)
                    problems.Add("the description overlaps row " + previous.Key);
                if (page.DescriptionNeed > page.Description.H + Tolerance)
                    problems.Add("the description of " + page.DescriptionNeedKey + " needs " + R(page.DescriptionNeed) + " units, its line has " +
                                 R(page.Description.H));
            }
            if (page.HasVersion && !inside.Contains(page.Version))
                problems.Add("the build's line " + Show(page.Version) + " is outside the panel " + Show(page.Inside));
            if (page.HasVersion && page.HasDescription)
            {
                var gap = page.Description.Y - page.Version.YMax;
                if (gap < DescriptionGap - Tolerance)
                    problems.Add("the build's line is " + R(gap) + " units under the description, not " + R(DescriptionGap));
                if (!page.DescriptionBottomAligned)
                    problems.Add("the description's text does not sit on its line's bottom: the gap to the build's line changes with its lines");
            }
            return problems;
        }

        /// <summary>A rectangle as "[x,y,w,h]" with whole units (for reports).</summary>
        public static string Show(Box box) =>
            "[" + R(box.X) + "," + R(box.Y) + "," + R(box.W) + "," + R(box.H) + "]";

        private static string R(float value) => Math.Round(value, 1).ToString(CultureInfo.InvariantCulture);

        private static Box Grow(Box box, float by) => new Box(box.X - by, box.Y - by, box.W + 2f * by, box.H + 2f * by);

        private static int Clamp(int value, int low, int high) => value < low ? low : value > high ? high : value;
    }
}
