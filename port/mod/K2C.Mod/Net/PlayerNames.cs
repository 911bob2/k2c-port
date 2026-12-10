// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Player names (docs/port/player-names.md): the one rule for a name typed on the Mod page and for
// a name that arrives from another player. Pure C#: no Unity or game types, so it compiles into
// the stand-alone tests under tests/unit/net.

using System.Globalization;
using System.Text;

namespace K2C.Mod.Net
{
    public static class PlayerNames
    {
        /// <summary>What a player who set no name is called (and what older builds send for one).</summary>
        public const string Default = "Player";

        /// <summary>Visible characters (text elements: a letter with its accents, an emoji) a name keeps.</summary>
        public const int MaxVisible = 16;

        /// <summary>Accents and other combining marks kept on one letter (more is drawing noise, not a name).</summary>
        public const int MaxMarksPerLetter = 2;

        /// <summary>A name in UTF-8 bytes at most (the HELLO frame's limit, Framing.MaxNameBytes).</summary>
        public const int MaxBytes = 64;

        /// <summary>A markup tag longer than this is not treated as a tag (its brackets still go).</summary>
        private const int MaxTagLength = 64;

        /// <summary>
        /// A name as the port keeps, sends and shows it: markup tags (&lt;b&gt;, &lt;color=...&gt;,
        /// the game's text boxes read them) removed with any stray '&lt;' or '&gt;'; control,
        /// invisible formatting and line or paragraph separator characters removed; runs of blanks
        /// made one blank; trimmed; at most <see cref="MaxVisible"/> visible characters and
        /// <see cref="MaxBytes"/> UTF-8 bytes, never cut inside a character. Empty gives
        /// <see cref="Default"/>. Used for a typed name and, as the same bound, for a received one.
        /// </summary>
        public static string Clean(string name)
        {
            var text = Strip(name);
            if (text.Length == 0) return Default;
            var builder = new StringBuilder(text.Length);
            var bytes = 0;
            var letters = 0;
            var elements = StringInfo.GetTextElementEnumerator(text);
            while (elements.MoveNext() && letters < MaxVisible)
            {
                var element = LimitMarks((string)elements.Current);
                var size = Encoding.UTF8.GetByteCount(element);
                if (bytes + size > MaxBytes) break;
                builder.Append(element);
                bytes += size;
                letters++;
            }
            var result = builder.ToString().Trim();
            return result.Length == 0 ? Default : result;
        }

        /// <summary>True when <paramref name="name"/> is the stand-in of a player who set none.</summary>
        public static bool IsDefault(string name) =>
            string.IsNullOrEmpty(name) || string.Equals(name.Trim(), Default, System.StringComparison.OrdinalIgnoreCase);

        /// <summary>The visible characters of a cleaned name (what the 16 counts).</summary>
        public static int Visible(string name)
        {
            if (string.IsNullOrEmpty(name)) return 0;
            return new StringInfo(name).LengthInTextElements;
        }

        // Tags out, then every character that is not drawn as itself, blanks squeezed.
        private static string Strip(string name)
        {
            if (string.IsNullOrEmpty(name)) return "";
            var untagged = new StringBuilder(name.Length);
            for (var i = 0; i < name.Length; i++)
            {
                var c = name[i];
                if (c == '<')
                {
                    var close = name.IndexOf('>', i + 1);
                    var next = name.IndexOf('<', i + 1);
                    if (close > i && close - i <= MaxTagLength && (next < 0 || next > close))
                    {
                        i = close; // the whole tag
                        continue;
                    }
                    continue; // a stray bracket
                }
                if (c == '>') continue;
                untagged.Append(c);
            }
            var builder = new StringBuilder(untagged.Length);
            var blank = false;
            for (var i = 0; i < untagged.Length; i++)
            {
                var c = untagged[i];
                if (char.IsHighSurrogate(c))
                {
                    if (i + 1 < untagged.Length && char.IsLowSurrogate(untagged[i + 1]))
                    {
                        var category = CharUnicodeInfo.GetUnicodeCategory(untagged.ToString(i, 2), 0);
                        if (category != UnicodeCategory.Format && category != UnicodeCategory.PrivateUse)
                        {
                            builder.Append(c).Append(untagged[i + 1]);
                            blank = false;
                        }
                        i++;
                    }
                    continue; // a lone half of a pair
                }
                if (char.IsLowSurrogate(c)) continue;
                // A blank of any width is one blank; tabs and line breaks are control characters
                // and go (as before: "Bad\nName" reads "BadName").
                if (char.GetUnicodeCategory(c) == UnicodeCategory.SpaceSeparator)
                {
                    if (!blank && builder.Length > 0) builder.Append(' ');
                    blank = true;
                    continue;
                }
                if (char.IsControl(c) || c == (char)0xFFFD) continue;
                switch (char.GetUnicodeCategory(c))
                {
                    case UnicodeCategory.Format:             // direction overrides, zero-width joiners, ...
                    case UnicodeCategory.LineSeparator:
                    case UnicodeCategory.ParagraphSeparator:
                    case UnicodeCategory.PrivateUse:
                    case UnicodeCategory.OtherNotAssigned:
                        continue;
                }
                builder.Append(c);
                blank = false;
            }
            return builder.ToString().Trim();
        }

        // A letter with at most MaxMarksPerLetter combining marks after it.
        private static string LimitMarks(string element)
        {
            if (element.Length <= 2) return element;
            var builder = new StringBuilder(element.Length);
            var marks = 0;
            for (var i = 0; i < element.Length; i++)
            {
                var c = element[i];
                var category = char.GetUnicodeCategory(c);
                var mark = i > 0 && (category == UnicodeCategory.NonSpacingMark || category == UnicodeCategory.SpacingCombiningMark ||
                                     category == UnicodeCategory.EnclosingMark);
                if (mark && ++marks > MaxMarksPerLetter) continue;
                builder.Append(c);
            }
            return builder.ToString();
        }
    }
}
