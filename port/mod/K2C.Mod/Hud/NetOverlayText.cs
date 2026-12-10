// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The network overlay's words and graph cells (docs/port/network-overlay.md), from a snapshot of
// numbers and fixed words: no Unity or game types, so it compiles into tests/unit/netinfo. The
// snapshot carries no address: the session fills it from counters, enums, names and the candidate
// pair's summary (Net/Direct/PairInfo.cs). Every free text that does reach it (a name, the relay's
// host name, a version) goes through Scrub, and Guard checks each finished line once more.
// Texts are in capitals and use only letters the game's menu font has (no '%', quotes, '&').

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;
using K2C.Mod.Net.Direct;

namespace K2C.Mod.Hud
{
    public enum OverlayLevel
    {
        Off = 0,
        Compact = 1,
        Detailed = 2,
    }

    /// <summary>One connected peer as the overlay shows it.</summary>
    public sealed class OverlayPeer
    {
        public int Peer;
        /// <summary>"HOST", "PLAYER" or "WATCHER": the peer's role in the session.</summary>
        public string Role = "";
        public string Name = "";
        /// <summary>The path this side sends on: 1 relay, 2 direct.</summary>
        public int Path = 1;
        /// <summary>The path the peer last said it sends on.</summary>
        public bool PeerOnDirect;
        /// <summary>The direct attempt in words when there is something to say ("TRYING DIRECT", "DIRECT ENDED SILENT", "SERVER ONLY"); else "".</summary>
        public string State = "";
        /// <summary>The direct path in words (PairSummary.Words), used while it carries the frames.</summary>
        public string DirectWords = "";
        public double RttMs = -1;
        public RingStats Rtt;
        public double OutRate = -1, InRate = -1;
        public long Resent;
        public long ToDirect, ToRelay;
        public double LastReceiveSeconds = -1;
        public int NetVersion = -1;
        public string Patch;
        public byte Platform;
        public bool HasInfo;
        /// <summary>The last minute, oldest first: round trips (negative: not known) and paths (1 relay, 2 direct).</summary>
        public double[] Graph = new double[0];
        public int[] GraphPath = new int[0];
    }

    /// <summary>Everything the overlay shows, read from the session once per update.</summary>
    public sealed class OverlaySnapshot
    {
        /// <summary>This side: "HOST", "PLAYER" or "WATCHER".</summary>
        public string Role = "HOST";
        /// <summary>The game's peer (the host's player, a joiner's host) is in the game.</summary>
        public bool GamePeer;
        public int Players, Watchers;
        /// <summary>The relay's host name, already reduced (<see cref="NetOverlayText.RelayHostOf"/>).</summary>
        public string RelayHost = "";
        public double RelayRttMs = -1;
        /// <summary>False in a browser: there is no direct path, everything goes through the relay.</summary>
        public bool DirectAvailable = true;
        /// <summary>The steady path label of the game's peer (Session.ShowsDirect).</summary>
        public bool ShowsDirect;
        /// <summary>The game's heartbeat round trip to the game's peer; negative when none.</summary>
        public double RttMs = -1;
        /// <summary>The last heartbeat answer is older than 3 s (the game's own rule).</summary>
        public bool Stale;
        public string ModVersion = "";
        public int NetVersion;
        public byte Platform;
        public readonly List<OverlayPeer> Peers = new List<OverlayPeer>();
    }

    /// <summary>A line of the detailed view: text, or the graph of a peer (its index in the snapshot).</summary>
    public struct OverlayLine
    {
        public string Text;
        public int Graph;
        public bool IsGraph => Graph >= 0;
    }

    public static class NetOverlayText
    {
        public const int GraphWidth = PeerHistory.Window;
        public const int GraphHeight = 16;
        /// <summary>Graph cells: nothing, a relay second, a direct second, a second with no round trip known.</summary>
        public const byte CellEmpty = 0, CellRelay = 1, CellDirect = 2, CellUnknown = 3;
        /// <summary>The graph's scale tops, in milliseconds: the smallest that holds the largest round trip.</summary>
        public static readonly int[] Tops = { 50, 100, 200, 400, 800, 1600, 3200 };

        // ---- compact -------------------------------------------------------------------------

        /// <summary>
        /// One line: "P2P 23 MS", "RELAY 48 MS", "RELAY SERVER 24 MS" (no game peer yet: the relay's
        /// own round trip), "P2P --- MS" (no answer for 3 s), "WATCH RELAY 48 MS" on a watcher. In a
        /// browser always RELAY.
        /// </summary>
        public static string Compact(OverlaySnapshot s)
        {
            if (s == null) return "";
            var prefix = s.Role == "WATCHER" ? "WATCH " : "";
            if (!s.GamePeer) return prefix + "RELAY SERVER " + Ms(s.RelayRttMs) + " MS";
            return prefix + (CompactDirect(s) ? "P2P " : "RELAY ") + (s.Stale ? "---" : Ms(s.RttMs)) + " MS";
        }

        /// <summary>Whether the compact line's mark is the direct one.</summary>
        public static bool CompactDirect(OverlaySnapshot s) => s != null && s.GamePeer && s.DirectAvailable && s.ShowsDirect;

        // ---- detailed ------------------------------------------------------------------------

        public static List<OverlayLine> Detailed(OverlaySnapshot s)
        {
            var lines = new List<OverlayLine>();
            if (s == null) return lines;
            var count = s.Peers.Count;
            var head = new StringBuilder(s.Role).Append("  ").Append(count).Append(count == 1 ? " PEER" : " PEERS");
            if (s.Role == "HOST" && count > 0)
                head.Append(": ").Append(s.Players).Append(" PLAYING, ").Append(s.Watchers).Append(" WATCHING");
            Add(lines, head.ToString());
            Add(lines, "SERVER " + Scrub(s.RelayHost) + "  " + Ms(s.RelayRttMs) + " MS");
            Add(lines, "MOD " + Version(s.ModVersion) + "  NET M" + s.NetVersion.ToString(CultureInfo.InvariantCulture) +
                       PlatformSuffix(s.Platform) + (s.DirectAvailable ? "" : "  SERVER ONLY"));
            for (var i = 0; i < s.Peers.Count; i++)
            {
                var p = s.Peers[i];
                var direct = s.DirectAvailable && p.Path == 2;
                var header = new StringBuilder(p.Role).Append(' ').Append(Name(p.Name)).Append("  ")
                    .Append(direct ? "P2P" : "RELAY");
                if (s.DirectAvailable && p.PeerOnDirect != direct) header.Append(p.PeerOnDirect ? " IN P2P" : " IN RELAY");
                header.Append("  ").Append(Ms(p.RttMs)).Append(" MS");
                Add(lines, header.ToString());
                lines.Add(new OverlayLine { Text = "", Graph = i });
                Add(lines, "  MIN " + Ms(p.Rtt.Min) + "  AVG " + Ms(p.Rtt.Average) + "  MAX " + Ms(p.Rtt.Max) + "  VAR " + Ms(p.Rtt.Variation));
                Add(lines, "  OUT " + Rate(p.OutRate) + "  IN " + Rate(p.InRate) + "  RESENT " + p.Resent.ToString(CultureInfo.InvariantCulture));
                Add(lines, "  " + Connection(s, p));
                if (p.State.Length > 0) Add(lines, "  " + Words(p.State));
                Add(lines, "  SWITCHES " + p.ToDirect.ToString(CultureInfo.InvariantCulture) + "/" + p.ToRelay.ToString(CultureInfo.InvariantCulture) +
                           "  LAST " + Seconds(p.LastReceiveSeconds) + " S");
                Add(lines, "  " + (p.HasInfo ? "MOD " + Version(p.Patch) : "MOD OLDER BUILD") +
                           "  NET " + (p.NetVersion >= 0 ? "M" + p.NetVersion.ToString(CultureInfo.InvariantCulture) : "?") +
                           (p.HasInfo ? PlatformSuffix(p.Platform) : ""));
            }
            return lines;
        }

        private static void Add(List<OverlayLine> lines, string text) => lines.Add(new OverlayLine { Text = Guard(text), Graph = -1 });

        /// <summary>The connection in words: "THROUGH THE RELAY", or the direct path's ("DIRECT, IPV4, THROUGH THE ROUTER").</summary>
        public static string Connection(OverlaySnapshot s, OverlayPeer p)
        {
            if (!s.DirectAvailable || p.Path != 2) return "THROUGH THE RELAY";
            return Words(string.IsNullOrEmpty(p.DirectWords) ? "direct" : p.DirectWords);
        }

        // ---- formatting ----------------------------------------------------------------------

        /// <summary>Whole milliseconds; "---" when not known.</summary>
        public static string Ms(double ms)
        {
            if (double.IsNaN(ms) || double.IsInfinity(ms) || ms < 0) return "---";
            return ms >= 99999 ? "99999" : Math.Round(ms).ToString("0", CultureInfo.InvariantCulture);
        }

        /// <summary>Bytes per second: "820 B/S", "4.1 KB/S", "38 KB/S", "1.2 MB/S"; "---" when not known.</summary>
        public static string Rate(double bytesPerSecond)
        {
            if (double.IsNaN(bytesPerSecond) || double.IsInfinity(bytesPerSecond) || bytesPerSecond < 0) return "---";
            if (bytesPerSecond < 1000) return Math.Round(bytesPerSecond).ToString("0", CultureInfo.InvariantCulture) + " B/S";
            if (bytesPerSecond < 999500)
            {
                var kb = bytesPerSecond / 1000.0;
                return (kb < 9.95 ? kb.ToString("0.0", CultureInfo.InvariantCulture) : Math.Round(kb).ToString("0", CultureInfo.InvariantCulture)) + " KB/S";
            }
            var mb = bytesPerSecond / 1000000.0;
            return (mb < 9.95 ? mb.ToString("0.0", CultureInfo.InvariantCulture) : Math.Round(mb).ToString("0", CultureInfo.InvariantCulture)) + " MB/S";
        }

        /// <summary>Seconds with one decimal below 10, whole above; "---" when not known.</summary>
        public static string Seconds(double seconds)
        {
            if (double.IsNaN(seconds) || seconds < 0) return "---";
            return seconds < 9.95 ? seconds.ToString("0.0", CultureInfo.InvariantCulture) : Math.Min(9999, Math.Round(seconds)).ToString("0", CultureInfo.InvariantCulture);
        }

        public static string PlatformName(byte platform)
        {
            switch (platform)
            {
                case 1: return "ANDROID";
                case 2: return "BROWSER";
                case 3: return "PC";
                default: return "";
            }
        }

        private static string PlatformSuffix(byte platform)
        {
            var name = PlatformName(platform);
            return name.Length > 0 ? "  " + name : "";
        }

        private static string Version(string version) => string.IsNullOrEmpty(version) ? "?" : Scrub(version.ToUpperInvariant());

        /// <summary>A name in capitals, at most 16 letters (names are cut on arrival already), scrubbed.</summary>
        public static string Name(string name)
        {
            var text = string.IsNullOrEmpty(name) ? "PLAYER" : name.Trim().ToUpperInvariant();
            return Scrub(text.Length > 24 ? text.Substring(0, 24) : text);
        }

        /// <summary>Lower-case words (an end reason, a pair summary) in capitals, letters, digits, blanks and commas only.</summary>
        public static string Words(string words)
        {
            var text = new StringBuilder();
            foreach (var c in (words ?? "").ToUpperInvariant())
            {
                if (c == '_' || c == '-') text.Append(' ');
                else if (c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == ' ' || c == ',') text.Append(c);
            }
            return Scrub(text.ToString().Trim());
        }

        /// <summary>
        /// The relay as the overlay names it: its host name in capitals (no scheme, key, port or
        /// path), the end kept when long; "IPV4 SERVER" / "IPV6 SERVER" for an address; "SERVER"
        /// when the address cannot be read.
        /// </summary>
        public static string RelayHostOf(string url)
        {
            if (string.IsNullOrEmpty(url)) return "SERVER";
            string host;
            try
            {
                host = new Uri(url.Trim()).Host;
            }
            catch (Exception)
            {
                return "SERVER";
            }
            if (string.IsNullOrEmpty(host)) return "SERVER";
            var bare = host.Trim('[', ']');
            if (IPAddress.TryParse(bare, out var ip))
                return ip.AddressFamily == System.Net.Sockets.AddressFamily.InterNetworkV6 && !ip.IsIPv4MappedToIPv6 ? "IPV6 SERVER" : "IPV4 SERVER";
            var upper = host.ToUpperInvariant();
            if (upper.Length > 28) upper = "..." + upper.Substring(upper.Length - 25).TrimStart('.', '-');
            var scrubbed = Scrub(upper);
            return scrubbed == upper ? upper : "SERVER";
        }

        // ---- no addresses ----------------------------------------------------------------------

        // An IPv4 address (four dotted numbers), an IPv6 address (hex groups with two or more
        // colons, "::" too), and ":port" after a letter, digit, dot or bracket.
        private static readonly Regex V4 = new Regex(@"\d{1,3}(?:\s*\.\s*\d{1,3}){3}", RegexOptions.CultureInvariant);
        private static readonly Regex V6 = new Regex(@"[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}", RegexOptions.CultureInvariant);
        private static readonly Regex Port = new Regex(@"(?<=[0-9A-Za-z.\]]):\d{1,5}", RegexOptions.CultureInvariant);

        /// <summary>True when <paramref name="text"/> holds anything that reads as an IP address or a port.</summary>
        public static bool HasAddress(string text)
        {
            if (string.IsNullOrEmpty(text)) return false;
            return V4.IsMatch(text) || V6.IsMatch(text) || Port.IsMatch(text);
        }

        /// <summary><paramref name="text"/> with every address-like part (<see cref="HasAddress"/>) replaced by "#".</summary>
        public static string Scrub(string text)
        {
            if (string.IsNullOrEmpty(text)) return text ?? "";
            var result = V4.Replace(text, "#");
            result = V6.Replace(result, "#");
            return Port.Replace(result, "#");
        }

        /// <summary>The last check of a finished line: scrubbed, and counted when it had to be (<see cref="Scrubbed"/>).</summary>
        public static string Guard(string line)
        {
            if (!HasAddress(line)) return line;
            Scrubbed++;
            return Scrub(line);
        }

        /// <summary>Lines the last check had to scrub (should stay 0; a test reads it).</summary>
        public static int Scrubbed { get; private set; }

        // ---- the graph -----------------------------------------------------------------------

        /// <summary>The scale top for a largest round trip of <paramref name="max"/> ms.</summary>
        public static int GraphTop(double max)
        {
            if (double.IsNaN(max) || max <= 0) return Tops[0];
            foreach (var top in Tops)
                if (max <= top) return top;
            return Tops[Tops.Length - 1];
        }

        /// <summary>
        /// The graph's cells, <see cref="GraphWidth"/> x <see cref="GraphHeight"/>, row 0 at the
        /// bottom: one column per second, newest at the right, a bar as high as the round trip
        /// against <paramref name="top"/> in the colour of its path (at least one cell for a known
        /// second), one <see cref="CellUnknown"/> cell for a second without one.
        /// </summary>
        public static byte[] GraphCells(double[] rtt, int[] path, out int top)
        {
            var cells = new byte[GraphWidth * GraphHeight];
            rtt = rtt ?? new double[0];
            var max = double.NaN;
            foreach (var value in rtt)
                if (value >= 0 && (double.IsNaN(max) || value > max)) max = value;
            top = GraphTop(max);
            var count = Math.Min(rtt.Length, GraphWidth);
            var first = rtt.Length - count;
            for (var i = 0; i < count; i++)
            {
                var x = GraphWidth - count + i;
                var value = rtt[first + i];
                var kind = path != null && first + i < path.Length && path[first + i] == 2 ? CellDirect : CellRelay;
                if (value < 0 || double.IsNaN(value))
                {
                    cells[x] = CellUnknown;
                    continue;
                }
                var height = (int)Math.Round(Math.Min(value, top) / top * GraphHeight);
                height = Math.Max(1, Math.Min(GraphHeight, height));
                for (var y = 0; y < height; y++) cells[y * GraphWidth + x] = kind;
            }
            return cells;
        }
    }
}
