// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Making the port's texts fit the game's boxes: player names cut to a length, addresses shown
// as a short host name, possessives, and word wrapping against a measuring function (the game's
// message box grows with its text and never wraps by itself). No Unity or game types: this file
// also compiles into the stand-alone tests under tests/unit/ui.

using System;
using System.Collections.Generic;
using System.Text;

namespace K2C.Mod.Ui
{
    public static class TextFit
    {
        /// <summary>The game's menu font has no '…': three dots instead.</summary>
        public const string Ellipsis = "...";

        /// <summary>Letters of a player name shown before it is cut.</summary>
        public const int NameLength = 16;

        /// <summary>Letters of a server address shown before it is shortened (its end is kept).</summary>
        public const int AddressLength = 30;

        /// <summary>
        /// A player name as the port shows it: control characters and line breaks removed, blanks
        /// squeezed, at most <see cref="NameLength"/> letters and then "...". An empty name gives
        /// <paramref name="fallback"/>.
        /// </summary>
        public static string Name(string name, string fallback = "")
        {
            var clean = Clean(name);
            if (clean.Length == 0) return fallback ?? "";
            return Cut(clean, NameLength);
        }

        /// <summary>
        /// The name a player without a name of their own goes by: what the port answers for the
        /// local user name when none is set (K2C_PLAYER_NAME, Android's debug.k2c.player_name),
        /// and what a session records for a peer that sent none.
        /// </summary>
        public const string DefaultPlayerName = "Player";

        /// <summary>
        /// The other player's name as the panel and the notices show it: <see cref="Name"/>, but
        /// the port's stand-in <see cref="DefaultPlayerName"/> (sent by every build for a player
        /// who set no name) counts as no name, so the sentence's own wording is used ("PLAYER 2",
        /// "THE HOST") instead of "PLAYER".
        /// </summary>
        public static string PeerName(string name, string fallback = "")
        {
            var clean = Clean(name);
            return string.Equals(clean, DefaultPlayerName, StringComparison.OrdinalIgnoreCase) ? fallback ?? "" : Name(clean, fallback);
        }

        /// <summary>
        /// What the address field shows for <paramref name="text"/> as typed: in capitals, as the
        /// panel shows codes (the menu font draws small letters as capitals anyway, but a phone's
        /// input bar shows them as typed), unless it is or begins to be a server address
        /// (ws://, wss://, http://, https://), whose path and credentials keep their case.
        /// </summary>
        public static string FieldCase(string text)
        {
            text = text ?? "";
            var trimmed = text.TrimStart();
            foreach (var scheme in AddressSchemes)
                if (trimmed.StartsWith(scheme, StringComparison.OrdinalIgnoreCase) ||
                    (trimmed.Length > 0 && scheme.StartsWith(trimmed, StringComparison.OrdinalIgnoreCase)))
                    return text;
            return text.ToUpperInvariant();
        }

        private static readonly string[] AddressSchemes = { "ws://", "wss://", "http://", "https://" };

        /// <summary>
        /// A one-line value (a Mod page choice) that fits <paramref name="width"/> as
        /// <paramref name="measure"/> measures it: as it is when it fits; else without its first
        /// words, as long as more than one word is left and that fits ("GAME DEFAULT" gives
        /// "DEFAULT": the last word names the choice); else cut with "..." to the letters that fit.
        /// </summary>
        public static string FitValue(string text, float width, Func<string, float> measure)
        {
            if (measure == null) throw new ArgumentNullException(nameof(measure));
            text = text ?? "";
            if (width <= 0f || measure(text) <= width) return text;
            var words = text.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
            for (var first = 1; first < words.Length; first++)
            {
                var shorter = string.Join(" ", words, first, words.Length - first);
                if (measure(shorter) <= width) return shorter;
            }
            var last = words.Length > 0 ? words[words.Length - 1] : text;
            for (var keep = last.Length - 1; keep > 0; keep--)
            {
                var cut = last.Substring(0, keep) + Ellipsis;
                if (measure(cut) <= width) return cut;
            }
            return last.Length > 0 ? last.Substring(0, 1) : "";
        }

        /// <summary>The first <paramref name="max"/> letters of <paramref name="text"/> and "..." when it is longer.</summary>
        public static string Cut(string text, int max)
        {
            text = text ?? "";
            if (max < 1 || text.Length <= max) return text;
            return text.Substring(0, max).TrimEnd() + Ellipsis;
        }

        /// <summary>"..." and the last letters of <paramref name="text"/>, <paramref name="max"/> letters in all, when it is longer.</summary>
        public static string KeepEnd(string text, int max)
        {
            text = text ?? "";
            if (max <= Ellipsis.Length || text.Length <= max) return text;
            return Ellipsis + text.Substring(text.Length - (max - Ellipsis.Length)).TrimStart('.', '-');
        }

        /// <summary>
        /// The host name of a server address ("wss://relay.example.org:8443/k2c" gives
        /// "relay.example.org"); what is not an address comes back cleaned, without a scheme or path.
        /// </summary>
        public static string HostName(string address)
        {
            var text = Clean(address);
            if (text.Length == 0) return "";
            if (Uri.TryCreate(text, UriKind.Absolute, out var uri) && !string.IsNullOrEmpty(uri.Host)) return uri.Host;
            var scheme = text.IndexOf("://", StringComparison.Ordinal);
            if (scheme >= 0) text = text.Substring(scheme + 3);
            var end = text.IndexOfAny(new[] { '/', '?', '#' });
            if (end >= 0) text = text.Substring(0, end);
            var at = text.LastIndexOf('@');
            if (at >= 0) text = text.Substring(at + 1);
            if (!text.StartsWith("[", StringComparison.Ordinal))
            {
                var colon = text.LastIndexOf(':');
                if (colon > 0 && text.IndexOf(':') == colon) text = text.Substring(0, colon);
            }
            return text;
        }

        /// <summary>A server address as the port shows it: its host name, about 30 letters at most (the end kept).</summary>
        public static string ShortAddress(string address) => KeepEnd(HostName(address), AddressLength);

        /// <summary>
        /// The letters the port's texts in the game's menu font must not use: the font has no
        /// glyph for them, and Unity draws them from a smooth system font that does not match.
        /// So names are never written with a possessive ("PLAYING WITH CARLA", not "CARLA'S
        /// GAME"), and three dots stand for '…'.
        /// </summary>
        public const string MissingFromMenuFont = "%$&{}~'…\"";

        /// <summary>The letters of <paramref name="text"/> the game's menu font lacks ("" when none).</summary>
        public static string Unsafe(string text)
        {
            var found = new StringBuilder();
            foreach (var c in text ?? "")
                if (MissingFromMenuFont.IndexOf(c) >= 0 && found.ToString().IndexOf(c) < 0) found.Append(c);
            return found.ToString();
        }

        /// <summary>
        /// Breaks <paramref name="text"/> into lines no wider than <paramref name="width"/>, as
        /// <paramref name="measure"/> measures a line: at blanks, keeping the text's own line
        /// breaks; a word wider than a line on its own is broken between letters.
        /// </summary>
        public static List<string> Wrap(string text, float width, Func<string, float> measure)
        {
            if (measure == null) throw new ArgumentNullException(nameof(measure));
            var lines = new List<string>();
            foreach (var paragraph in (text ?? "").Replace("\r\n", "\n").Split('\n'))
            {
                var line = "";
                foreach (var word in paragraph.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries))
                {
                    var candidate = line.Length == 0 ? word : line + " " + word;
                    if (measure(candidate) <= width)
                    {
                        line = candidate;
                        continue;
                    }
                    if (line.Length > 0) lines.Add(line);
                    line = word;
                    // A word that is too wide alone: as many letters per line as fit (one at least).
                    while (line.Length > 1 && measure(line) > width)
                    {
                        var fit = 1;
                        while (fit < line.Length - 1 && measure(line.Substring(0, fit + 1)) <= width) fit++;
                        lines.Add(line.Substring(0, fit));
                        line = line.Substring(fit);
                    }
                }
                lines.Add(line);
            }
            return lines;
        }

        /// <summary><see cref="Wrap"/> joined with line breaks.</summary>
        public static string WrapText(string text, float width, Func<string, float> measure) =>
            string.Join("\n", Wrap(text, width, measure).ToArray());

        /// <summary>The widest line of <paramref name="text"/> as <paramref name="measure"/> measures it.</summary>
        public static float Widest(string text, Func<string, float> measure)
        {
            var widest = 0f;
            foreach (var line in (text ?? "").Split('\n')) widest = Math.Max(widest, measure(line));
            return widest;
        }

        // Control characters (line breaks among them) out, blanks squeezed to one, trimmed.
        private static string Clean(string text)
        {
            var builder = new StringBuilder();
            var blank = false;
            foreach (var c in (text ?? "").Trim())
            {
                if (char.IsControl(c) || char.IsWhiteSpace(c))
                {
                    blank = builder.Length > 0;
                    continue;
                }
                if (blank) builder.Append(' ');
                blank = false;
                builder.Append(c);
            }
            return builder.ToString();
        }
    }
}
