// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Pure rules about versions (docs/patchers/patcher-versions.md): how two version numbers compare,
// what the release file says about this build's game version, and the sentences for a join that
// was refused because the two builds differ. No Unity or game types here, so the file also
// compiles into the stand-alone tests under tests/unit/net.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace K2C.Mod.Net
{
    /// <summary>
    /// Version numbers as the releases write them: numeric parts separated by dots, a leading
    /// "v" optional, a missing part counting as 0. A version with a suffix after '-' or '+'
    /// ("0.1.1-dev") is a build that comes before the release of that number.
    /// </summary>
    public static class VersionOrder
    {
        /// <summary>The numeric parts of "v0.1.1" or "0.1"; null for anything else ("0.1-dev", "", "latest").</summary>
        public static int[] Parse(string text)
        {
            if (text == null) return null;
            var s = text.Trim();
            if (s.StartsWith("v", StringComparison.OrdinalIgnoreCase)) s = s.Substring(1);
            if (s.Length == 0 || s.Length > 64) return null;
            var parts = s.Split('.');
            var numbers = new int[parts.Length];
            for (var i = 0; i < parts.Length; i++)
            {
                var part = parts[i];
                if (part.Length == 0 || part.Length > 9) return null;
                foreach (var c in part)
                    if (c < '0' || c > '9') return null;
                numbers[i] = int.Parse(part, NumberStyles.None, CultureInfo.InvariantCulture);
            }
            return numbers;
        }

        /// <summary>This build's own version: its numbers, and whether it carried a suffix. False when it does not parse.</summary>
        public static bool TryParseOwn(string text, out int[] numbers, out bool suffixed)
        {
            numbers = null;
            suffixed = false;
            if (text == null) return false;
            var s = text.Trim();
            var cut = s.IndexOfAny(new[] { '-', '+' });
            if (cut == 0) return false;
            suffixed = cut > 0;
            numbers = Parse(cut > 0 ? s.Substring(0, cut) : s);
            return numbers != null;
        }

        public static int Compare(int[] a, int[] b)
        {
            var length = Math.Max(a.Length, b.Length);
            for (var i = 0; i < length; i++)
            {
                var x = i < a.Length ? a[i] : 0;
                var y = i < b.Length ? b[i] : 0;
                if (x != y) return x < y ? -1 : 1;
            }
            return 0;
        }

        /// <summary>
        /// Whether the released version <paramref name="offered"/> is later than this build's
        /// <paramref name="own"/>; never when either does not parse (a release with a suffix is
        /// not one to offer).
        /// </summary>
        public static bool IsNewer(string offered, string own)
        {
            var released = Parse(offered);
            if (released == null || !TryParseOwn(own, out var mine, out var suffixed)) return false;
            var order = Compare(released, mine);
            return order > 0 || (order == 0 && suffixed);
        }

        /// <summary>"v0.1.1" as shown: "0.1.1".</summary>
        public static string Shown(string version)
        {
            var s = (version ?? "").Trim();
            return s.StartsWith("v", StringComparison.OrdinalIgnoreCase) ? s.Substring(1) : s;
        }
    }

    /// <summary>
    /// What the release file (release.json, docs/patchers/patcher-versions.md; a sample is
    /// apps/site/release.json) says about one game version. The file's form:
    /// <c>{"patcher":{...},"games":{"2.5.0":{"patch":"0.1.1","protocol":1,...}}}</c>; the game
    /// reads only the patch version and the protocol of its own game version.
    /// </summary>
    public sealed class ReleaseEntry
    {
        public string Patch;
        public int Protocol;

        /// <summary>Largest release file the game reads, in characters.</summary>
        public const int MaxLength = 256 * 1024;

        /// <summary>
        /// The entry for <paramref name="gameVersion"/> in <paramref name="json"/>, or null when
        /// the text is not a release file, has no such game version, or its patch version is not
        /// a plain version number. Never throws: the text comes from the network.
        /// </summary>
        /// <summary>Whether <paramref name="json"/> is a release file at all: an object with a "games" object. Never throws.</summary>
        public static bool Readable(string json)
        {
            if (string.IsNullOrEmpty(json) || json.Length > MaxLength) return false;
            try
            {
                var index = 0;
                return Json.Read(json, ref index, 0) is Dictionary<string, object> root &&
                       root.TryGetValue("games", out var games) && games is Dictionary<string, object>;
            }
            catch (Exception)
            {
                return false;
            }
        }

        public static ReleaseEntry Find(string json, string gameVersion)
        {
            if (string.IsNullOrEmpty(json) || json.Length > MaxLength || string.IsNullOrEmpty(gameVersion)) return null;
            try
            {
                var index = 0;
                if (!(Json.Read(json, ref index, 0) is Dictionary<string, object> root)) return null;
                if (!root.TryGetValue("games", out var listed) || !(listed is Dictionary<string, object> games)) return null;
                if (!games.TryGetValue(gameVersion, out var found) || !(found is Dictionary<string, object> entry)) return null;
                if (!entry.TryGetValue("patch", out var version) || !(version is string patch)) return null;
                if (VersionOrder.Parse(patch) == null) return null;
                var protocol = entry.TryGetValue("protocol", out var number) && number is double value && value >= 0 && value < 100000
                    ? (int)value
                    : 0;
                return new ReleaseEntry { Patch = VersionOrder.Shown(patch), Protocol = protocol };
            }
            catch (FormatException)
            {
                return null;
            }
            catch (IndexOutOfRangeException)
            {
                return null;
            }
            catch (ArgumentOutOfRangeException)
            {
                return null;
            }
            catch (OverflowException)
            {
                return null;
            }
        }

        // A small JSON reader that keeps nested objects (RelayProtocol.ParseObject drops them,
        // which is right for the relay's flat frames and wrong for this file).
        private static class Json
        {
            private const int MaxDepth = 8;

            public static object Read(string text, ref int index, int depth)
            {
                Skip(text, ref index);
                var c = text[index];
                if ((c == '{' || c == '[') && depth >= MaxDepth) throw new FormatException("nested too deeply");
                if (c == '{')
                {
                    var result = new Dictionary<string, object>();
                    index++;
                    Skip(text, ref index);
                    if (text[index] == '}')
                    {
                        index++;
                        return result;
                    }
                    while (true)
                    {
                        Skip(text, ref index);
                        if (text[index] != '"') throw new FormatException("key expected");
                        var key = ReadString(text, ref index);
                        Skip(text, ref index);
                        if (text[index] != ':') throw new FormatException("':' expected");
                        index++;
                        result[key] = Read(text, ref index, depth + 1);
                        Skip(text, ref index);
                        if (text[index] == ',')
                        {
                            index++;
                            continue;
                        }
                        if (text[index] == '}')
                        {
                            index++;
                            return result;
                        }
                        throw new FormatException("',' or '}' expected");
                    }
                }
                if (c == '[')
                {
                    var list = new List<object>();
                    index++;
                    Skip(text, ref index);
                    if (text[index] == ']')
                    {
                        index++;
                        return list;
                    }
                    while (true)
                    {
                        list.Add(Read(text, ref index, depth + 1));
                        Skip(text, ref index);
                        if (text[index] == ',')
                        {
                            index++;
                            continue;
                        }
                        if (text[index] == ']')
                        {
                            index++;
                            return list;
                        }
                        throw new FormatException("',' or ']' expected");
                    }
                }
                if (c == '"') return ReadString(text, ref index);
                if (string.CompareOrdinal(text, index, "true", 0, 4) == 0)
                {
                    index += 4;
                    return true;
                }
                if (string.CompareOrdinal(text, index, "false", 0, 5) == 0)
                {
                    index += 5;
                    return false;
                }
                if (string.CompareOrdinal(text, index, "null", 0, 4) == 0)
                {
                    index += 4;
                    return null;
                }
                var start = index;
                while (index < text.Length && "+-0123456789.eE".IndexOf(text[index]) >= 0) index++;
                if (index == start) throw new FormatException("value expected");
                return double.Parse(text.Substring(start, index - start), NumberStyles.Float, CultureInfo.InvariantCulture);
            }

            private static void Skip(string text, ref int index)
            {
                while (index < text.Length && (text[index] == ' ' || text[index] == '\t' || text[index] == '\n' || text[index] == '\r'))
                    index++;
            }

            private static string ReadString(string text, ref int index)
            {
                index++;
                var builder = new StringBuilder();
                while (true)
                {
                    var c = text[index++];
                    if (c == '"') return builder.ToString();
                    if (c != '\\')
                    {
                        builder.Append(c);
                        continue;
                    }
                    var escape = text[index++];
                    switch (escape)
                    {
                        case '"': builder.Append('"'); break;
                        case '\\': builder.Append('\\'); break;
                        case '/': builder.Append('/'); break;
                        case 'b': builder.Append('\b'); break;
                        case 'f': builder.Append('\f'); break;
                        case 'n': builder.Append('\n'); break;
                        case 'r': builder.Append('\r'); break;
                        case 't': builder.Append('\t'); break;
                        case 'u':
                            builder.Append((char)int.Parse(text.Substring(index, 4), NumberStyles.HexNumber, CultureInfo.InvariantCulture));
                            index += 4;
                            break;
                        default: throw new FormatException("bad escape");
                    }
                }
            }
        }
    }

    /// <summary>
    /// When and where the patch notice asks, and what it shows (docs/patchers/patcher-versions.md,
    /// "The version check"). Pure decisions; Net/UpdateCheck.cs does the asking.
    /// </summary>
    public static class UpdateRules
    {
        /// <summary>Seconds between two checks that got an answer.</summary>
        public const long Interval = 24 * 60 * 60;

        /// <summary>
        /// Whether a check is due at <paramref name="now"/> (Unix seconds): never answered before,
        /// the last answer 24 hours or more ago, or a stored time after now (the clock was set back).
        /// </summary>
        public static bool Due(long now, string lastAnswered)
        {
            if (!long.TryParse(lastAnswered, NumberStyles.None, CultureInfo.InvariantCulture, out var last)) return true;
            return last > now || now - last >= Interval;
        }

        /// <summary>
        /// The addresses to ask, in order: the release address the build names (when it is an
        /// http or https address), then <c>/release.json</c> on the host of the relay address
        /// (ws becomes http, wss https; a key in the address is left out). Duplicates and
        /// anything that does not parse are dropped; empty when there is nothing to ask.
        /// </summary>
        public static string[] Addresses(string releaseUrl, string relayUrl)
        {
            var result = new List<string>();
            var first = Http(releaseUrl);
            if (first != null) result.Add(first);
            var second = FromRelay(relayUrl);
            if (second != null && !result.Contains(second)) result.Add(second);
            return result.ToArray();
        }

        private static string Http(string address)
        {
            var text = (address ?? "").Trim();
            if (text.Length == 0 || text.Length > 400) return null;
            if (!Uri.TryCreate(text, UriKind.Absolute, out var uri)) return null;
            if (uri.Scheme != "http" && uri.Scheme != "https") return null;
            if (!string.IsNullOrEmpty(uri.UserInfo) || uri.Host.Length == 0) return null;
            return uri.AbsoluteUri;
        }

        private static string FromRelay(string relayUrl)
        {
            if (string.IsNullOrEmpty(relayUrl) || relayUrl.Trim().Length == 0) return null;
            try
            {
                // As RelayClient.ParseUrl reads a server address: without a scheme it is wss://.
                var text = relayUrl.Trim();
                if (text.IndexOf("://", StringComparison.Ordinal) < 0) text = "wss://" + text;
                if (!Uri.TryCreate(text, UriKind.Absolute, out var relay)) return null;
                string scheme;
                switch (relay.Scheme)
                {
                    case "ws":
                    case "http":
                        scheme = "http";
                        break;
                    case "wss":
                    case "https":
                        scheme = "https";
                        break;
                    default:
                        return null;
                }
                if (relay.Host.Length == 0) return null;
                var builder = new UriBuilder(scheme, relay.Host, relay.IsDefaultPort ? -1 : relay.Port, "/release.json");
                return builder.Uri.AbsoluteUri;
            }
            catch (Exception)
            {
                return null;
            }
        }

        /// <summary>
        /// The patch to tell the player about, or null: the release file's patch for this game
        /// version when it is newer than <paramref name="ownPatch"/> and not the one the player
        /// has already been told about (<paramref name="told"/>).
        /// </summary>
        public static string ToShow(string releaseFile, string gameVersion, string ownPatch, string told)
        {
            var entry = ReleaseEntry.Find(releaseFile, gameVersion);
            if (entry == null || !VersionOrder.IsNewer(entry.Patch, ownPatch)) return null;
            if (!string.IsNullOrEmpty(told) && VersionOrder.Shown(told) == entry.Patch) return null;
            return entry.Patch;
        }
    }

    /// <summary>
    /// The sentences for a join the relay refused because the two builds differ, and for the
    /// patch notice. Written for the game's menu font (no apostrophes, quotes or '%').
    /// </summary>
    public static class VersionTexts
    {
        /// <summary>The joiner's line before the relay told more (older relays, older hosts).</summary>
        public static string JoinerPlain(string ownNet) =>
            "That game runs another version of the port (yours: " + Cut(ownNet, 24) + ").";

        /// <summary>
        /// What a refused joiner reads: who has to update, with the host's patch when known.
        /// <paramref name="hostNet"/> and <paramref name="hostPatch"/> are null from a relay that
        /// does not tell; the plain line then.
        /// </summary>
        public static string Joiner(string ownNet, string hostNet, string hostPatch)
        {
            var patch = string.IsNullOrEmpty(hostPatch) || hostPatch == "unknown" ? "" : " (patch " + Cut(hostPatch, 16) + ")";
            switch (RelayProtocol.WhoUpdates(ownNet, hostNet))
            {
                case RelayProtocol.Mismatch.HostOlder:
                    return "The host has an older version of the port" + patch + ". The host has to update with the K2C Port patcher.";
                case RelayProtocol.Mismatch.JoinerOlder:
                    return "Your version of the port is older than the one of the host" + patch + ". Update with the K2C Port patcher.";
                case RelayProtocol.Mismatch.GameDiffers:
                    return "The host plays game version " + Cut(RelayProtocol.GameOf(hostNet), 16) + ", you play " +
                           Cut(RelayProtocol.GameOf(ownNet), 16) + ". Both need the same game version.";
                default:
                    return JoinerPlain(ownNet);
            }
        }

        /// <summary>Longest first and second line of the game's notification popup (CheatNotices).</summary>
        public const int NoticeLine1 = 20, NoticeLine2 = 37;

        /// <summary>
        /// The two lines the host reads in passing when a joiner was turned away for its version;
        /// null when the tags do not say why (nothing is shown then).
        /// </summary>
        public static string[] Host(string ownNet, string joinerNet)
        {
            switch (RelayProtocol.WhoUpdates(joinerNet, ownNet))
            {
                case RelayProtocol.Mismatch.HostOlder:
                    return new[] { "JOIN REFUSED", "YOUR PATCH IS OLDER THAN THEIRS" };
                case RelayProtocol.Mismatch.JoinerOlder:
                    return new[] { "JOIN REFUSED", "THEIR PATCH IS OLDER THAN YOURS" };
                case RelayProtocol.Mismatch.GameDiffers:
                    return new[] { "JOIN REFUSED", "THEY HAVE ANOTHER GAME VERSION" };
                default:
                    return null;
            }
        }

        /// <summary>The patch notice: Android and desktop wording, or the browser build's.</summary>
        public static string PatchAvailable(string patch, bool browser) =>
            "Patch " + Cut(VersionOrder.Shown(patch), 16) + " is available. " +
            (browser ? "Make a new browser file with the patcher." : "Update with the K2C Port patcher.");

        private static string Cut(string text, int length)
        {
            var value = text ?? "";
            return value.Length <= length ? value : value.Substring(0, length);
        }
    }
}
