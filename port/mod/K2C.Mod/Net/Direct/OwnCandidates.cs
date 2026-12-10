// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// What this device's own session description may tell the other player (docs/research/direct-path.md
// 9.1, docs/port/multiplayer.md "Direct path"). SdpRules limits what a peer's description may make this
// side do; this limits what this side offers. The library lists every interface's address; only
// the ones another player could use to reach this device are offered:
//
//   withheld  loopback (unless the loopback test knob is on), link-local (169.254/16, fe80::/10,
//             fec0::/10), shared address space 100.64/10 (carrier NAT, and VPN overlays such as
//             Tailscale), 192.0.0/24 (464XLAT and DS-Lite interfaces), 198.18/15, unique-local
//             fc00::/7, Teredo 2001::/32 and 6to4 2002::/16, everything outside 2000::/3 in IPv6,
//             unspecified, multicast, reserved, host names other than mDNS ".local" names; relay
//             and peer-reflexive types, TCP, malformed lines; every host candidate with the
//             server-reflexive-only test knob; anything past the caps below
//   offered   server-reflexive (the public address; the point of STUN), public IPv4 hosts, private
//             IPv4 hosts (RFC 1918; two devices behind one router without hairpinning need them),
//             at most 4; global IPv6 hosts (2000::/3), at most 2; mDNS ".local" names
//   rewritten a server-reflexive candidate's related address ("raddr 0.0.0.0 rport 0", as libjuice
//             and browsers write it); the c= address and the m= port, set to the offered default
//             candidate the way libdatachannel picks it, else "IP4 0.0.0.0" and port 9; an o= line
//             address other than 127.0.0.1 or 0.0.0.0
//
// Caps keep the library's order (highest priority first). No Unity or game types: compiles into
// tests/unit/direct.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Net;
using System.Net.Sockets;
using System.Text;

namespace K2C.Mod.Net.Direct
{
    public static class OwnCandidates
    {
        /// <summary>Private IPv4 host candidates (RFC 1918) offered at most.</summary>
        public const int MaxPrivateHost = 4;

        /// <summary>Global IPv6 host candidates offered at most.</summary>
        public const int MaxGlobalV6Host = 2;

        /// <summary>What one filtering did (net_path status reads the last one of each attempt).</summary>
        public sealed class Report
        {
            public int Offered, Withheld, Rewritten;

            /// <summary>Why candidates were withheld, "reason:count" joined by commas (stable order).</summary>
            public string WithheldWhy = "";

            /// <summary>The offered candidates, "address type" joined by commas (test assertions).</summary>
            public string OfferedList = "";
        }

        /// <summary>
        /// The description to send instead of <paramref name="sdp"/>: the same lines, with only the
        /// candidates another player may see, and no withheld address anywhere else.
        /// </summary>
        public static string Filter(string sdp, bool allowLoopback, bool offerHost, out Report report)
        {
            report = new Report();
            if (string.IsNullOrEmpty(sdp)) return sdp;
            var lines = sdp.Replace("\r\n", "\n").Split('\n');
            var keep = new string[lines.Length];
            var why = new SortedDictionary<string, int>(StringComparer.Ordinal);
            var offered = new StringBuilder();
            int privateHosts = 0, v6Hosts = 0, total = 0;
            // The default candidate as libdatachannel picks it: the first host candidate with the
            // highest priority, IPv4 favoured (Description::defaultCandidate).
            IPAddress defaultAddress = null;
            var defaultPort = 9;
            var defaultPriority = -1L;

            for (var i = 0; i < lines.Length; i++)
            {
                var line = lines[i].TrimEnd('\r');
                keep[i] = line;
                if (!line.StartsWith("a=candidate:", StringComparison.Ordinal)) continue;
                var c = Candidate.Parse(line);
                var reason = Decide(c, allowLoopback, offerHost);
                if (reason == null && c.Type == "host" && c.Ip != null)
                {
                    if (c.Kind == Kind.Private && privateHosts >= MaxPrivateHost) reason = "cap_private";
                    else if (c.Kind == Kind.GlobalV6 && v6Hosts >= MaxGlobalV6Host) reason = "cap_ipv6";
                }
                if (reason == null && total >= SdpRules.MaxCandidates) reason = "cap_total";
                if (reason != null)
                {
                    keep[i] = null;
                    report.Withheld++;
                    why.TryGetValue(reason, out var n);
                    why[reason] = n + 1;
                    continue;
                }
                total++;
                if (c.Type == "host" && c.Kind == Kind.Private) privateHosts++;
                if (c.Type == "host" && c.Kind == Kind.GlobalV6) v6Hosts++;
                if (c.Type == "srflx" && !c.TailIsBlank)
                {
                    keep[i] = c.WithBlankRelated();
                    report.Rewritten++;
                }
                report.Offered++;
                if (offered.Length > 0) offered.Append(',');
                offered.Append(c.Address).Append(' ').Append(c.Type);
                if (c.Type == "host" && c.Ip != null)
                {
                    var v4 = c.Ip.AddressFamily == AddressFamily.InterNetwork;
                    var currentV4 = defaultAddress != null && defaultAddress.AddressFamily == AddressFamily.InterNetwork;
                    if (defaultAddress == null || (v4 && !currentV4) || (v4 == currentV4 && c.Priority > defaultPriority))
                    {
                        defaultAddress = c.Ip;
                        defaultPort = c.Port;
                        defaultPriority = c.Priority;
                    }
                }
            }

            var connection = defaultAddress == null ? "c=IN IP4 0.0.0.0"
                : "c=IN " + (defaultAddress.AddressFamily == AddressFamily.InterNetworkV6 ? "IP6 " : "IP4 ") + defaultAddress;
            var output = new StringBuilder(sdp.Length);
            foreach (var raw in keep)
            {
                if (raw == null) continue;
                var line = raw;
                if (line.StartsWith("c=", StringComparison.Ordinal))
                {
                    if (line != connection)
                    {
                        line = connection;
                        report.Rewritten++;
                    }
                }
                else if (line.StartsWith("m=", StringComparison.Ordinal))
                {
                    var fixedLine = WithPort(line, defaultPort);
                    if (fixedLine != line)
                    {
                        line = fixedLine;
                        report.Rewritten++;
                    }
                }
                else if (line.StartsWith("o=", StringComparison.Ordinal))
                {
                    var fixedLine = WithOriginAddress(line);
                    if (fixedLine != line)
                    {
                        line = fixedLine;
                        report.Rewritten++;
                    }
                }
                if (line.Length == 0) continue;
                output.Append(line).Append("\r\n");
            }

            var whyText = new StringBuilder();
            foreach (var pair in why)
            {
                if (whyText.Length > 0) whyText.Append(',');
                whyText.Append(pair.Key).Append(':').Append(pair.Value.ToString(CultureInfo.InvariantCulture));
            }
            report.WithheldWhy = whyText.ToString();
            report.OfferedList = offered.ToString();
            return output.ToString();
        }

        /// <summary>Why the candidate is withheld, or null when it may be offered (caps aside).</summary>
        private static string Decide(Candidate c, bool allowLoopback, bool offerHost)
        {
            if (!c.Valid) return "malformed";
            if (c.Transport != "udp") return "tcp";
            if (c.Type != "host" && c.Type != "srflx") return "type_" + c.Type;
            if (c.Type == "host" && !offerHost) return "host_off";
            return Withheld(c.Kind, allowLoopback);
        }

        /// <summary>The reason an address of this kind is never offered, or null.</summary>
        public static string Withheld(Kind kind, bool allowLoopback)
        {
            switch (kind)
            {
                case Kind.Public:
                case Kind.Private:
                case Kind.GlobalV6:
                case Kind.Mdns:
                    return null;
                case Kind.Loopback:
                    return allowLoopback ? null : "loopback";
                case Kind.LinkLocal: return "link_local";
                case Kind.Shared: return "shared";
                case Kind.UniqueLocal: return "unique_local";
                case Kind.Tunnel: return "tunnel";
                case Kind.Name: return "name";
                default: return "special";
            }
        }

        public enum Kind
        {
            Public,       // IPv4 not in any range below
            Private,      // 10/8, 172.16/12, 192.168/16
            GlobalV6,     // 2000::/3 outside Teredo and 6to4
            Mdns,         // a browser's random "<uuid>.local" name
            Loopback,     // 127/8, ::1
            LinkLocal,    // 169.254/16, fe80::/10, fec0::/10
            Shared,       // 100.64/10: carrier NAT, Tailscale and other overlays
            UniqueLocal,  // fc00::/7 (Tailscale's fd7a:115c:a1e0::/48 too)
            Tunnel,       // Teredo 2001::/32, 6to4 2002::/16
            Name,         // any other host name
            Special,      // unspecified, multicast, reserved, 192.0.0/24, 198.18/15, other IPv6
        }

        /// <summary>The kind of a candidate's address (an IP literal or a host name).</summary>
        public static Kind Classify(string address)
        {
            if (string.IsNullOrEmpty(address)) return Kind.Special;
            if (!IPAddress.TryParse(address, out var ip))
            {
                if (address.EndsWith(".local", StringComparison.OrdinalIgnoreCase) && SdpRules.AddressAllowed(address, false))
                    return Kind.Mdns;
                return Kind.Name;
            }
            return Classify(ip);
        }

        public static Kind Classify(IPAddress ip)
        {
            var b = ip.GetAddressBytes();
            if (ip.AddressFamily == AddressFamily.InterNetwork)
            {
                if (b[0] == 0) return Kind.Special;                                  // "this network"
                if (b[0] == 127) return Kind.Loopback;
                if (b[0] == 10) return Kind.Private;
                if (b[0] == 172 && (b[1] & 0xF0) == 16) return Kind.Private;
                if (b[0] == 192 && b[1] == 168) return Kind.Private;
                if (b[0] == 169 && b[1] == 254) return Kind.LinkLocal;
                if (b[0] == 100 && (b[1] & 0xC0) == 64) return Kind.Shared;
                if (b[0] == 192 && b[1] == 0 && b[2] == 0) return Kind.Special;    // 464XLAT CLAT, DS-Lite B4
                if (b[0] == 198 && (b[1] & 0xFE) == 18) return Kind.Special;       // benchmarking; fake-IP proxies
                if (b[0] >= 224) return Kind.Special;                                // multicast, reserved, broadcast
                return Kind.Public;
            }
            if (ip.AddressFamily != AddressFamily.InterNetworkV6) return Kind.Special;
            if (ip.IsIPv4MappedToIPv6) return Classify(ip.MapToIPv4());
            if (ip.Equals(IPAddress.IPv6Loopback)) return Kind.Loopback;
            if (b[0] == 0xFE && (b[1] & 0xC0) == 0x80) return Kind.LinkLocal;     // fe80::/10
            if (b[0] == 0xFE && (b[1] & 0xC0) == 0xC0) return Kind.LinkLocal;     // fec0::/10, site-local (deprecated)
            if ((b[0] & 0xFE) == 0xFC) return Kind.UniqueLocal;                  // fc00::/7
            if (b[0] == 0x20 && b[1] == 0x01 && b[2] == 0 && b[3] == 0) return Kind.Tunnel;   // Teredo
            if (b[0] == 0x20 && b[1] == 0x02) return Kind.Tunnel;                // 6to4
            if ((b[0] & 0xE0) == 0x20) return Kind.GlobalV6;                    // 2000::/3
            return Kind.Special;                                                 // ::, multicast, NAT64, ...
        }

        // ---- lines ----------------------------------------------------------------------------

        /// <summary>The m= line with its port (the second field) set to <paramref name="port"/>.</summary>
        private static string WithPort(string line, int port)
        {
            var parts = line.Split(' ');
            if (parts.Length < 2 || !int.TryParse(parts[1], NumberStyles.None, CultureInfo.InvariantCulture, out _)) return line;
            parts[1] = port.ToString(CultureInfo.InvariantCulture);
            return string.Join(" ", parts);
        }

        /// <summary>"o=&lt;user&gt; &lt;id&gt; &lt;version&gt; IN IP4 &lt;address&gt;": an address other than 127.0.0.1 or 0.0.0.0 becomes 127.0.0.1.</summary>
        private static string WithOriginAddress(string line)
        {
            var parts = line.Split(' ');
            if (parts.Length != 6) return line;
            var address = parts[5];
            if (address == "127.0.0.1" || address == "0.0.0.0") return line;
            parts[4] = "IP4";
            parts[5] = "127.0.0.1";
            return string.Join(" ", parts);
        }

        /// <summary>One "a=candidate:" line, split into its fields (RFC 8839 5.1).</summary>
        private sealed class Candidate
        {
            public bool Valid;
            public string[] Parts;
            public string Transport = "", Address = "", Type = "";
            public int Port;
            public long Priority;
            public IPAddress Ip;
            public Kind Kind = Kind.Special;
            public bool TailIsBlank;

            // a=candidate:<foundation> <component> <transport> <priority> <address> <port> typ <type> [raddr <a> rport <p>] [...]
            public static Candidate Parse(string line)
            {
                var c = new Candidate();
                var parts = line.Substring("a=candidate:".Length).Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
                c.Parts = parts;
                if (parts.Length < 8 || parts[6] != "typ") return c;
                if (!long.TryParse(parts[3], NumberStyles.None, CultureInfo.InvariantCulture, out c.Priority)) return c;
                if (!int.TryParse(parts[5], NumberStyles.None, CultureInfo.InvariantCulture, out c.Port) || c.Port > 65535) return c;
                c.Transport = parts[2].ToLowerInvariant();
                c.Address = parts[4];
                c.Type = parts[7].ToLowerInvariant();
                c.Kind = Classify(c.Address);
                if (IPAddress.TryParse(c.Address, out var ip)) c.Ip = ip;
                // Blank: "raddr 0.0.0.0 rport 0" present (Firefox wants the pair there at all).
                bool raddr = false, rport = false;
                for (var i = 8; i + 1 < parts.Length; i += 2)
                {
                    if (parts[i] == "raddr") raddr = parts[i + 1] == "0.0.0.0" || parts[i + 1] == "::";
                    if (parts[i] == "rport") rport = parts[i + 1] == "0";
                }
                c.TailIsBlank = raddr && rport;
                c.Valid = true;
                return c;
            }

            /// <summary>The line with "raddr 0.0.0.0 rport 0" in place of the related address, the rest kept.</summary>
            public string WithBlankRelated()
            {
                var text = new StringBuilder("a=candidate:");
                for (var i = 0; i < 8; i++)
                {
                    if (i > 0) text.Append(' ');
                    text.Append(Parts[i]);
                }
                text.Append(" raddr 0.0.0.0 rport 0");
                for (var i = 8; i + 1 < Parts.Length; i += 2)
                {
                    if (Parts[i] == "raddr" || Parts[i] == "rport") continue;
                    text.Append(' ').Append(Parts[i]).Append(' ').Append(Parts[i + 1]);
                }
                if ((Parts.Length - 8) % 2 == 1) text.Append(' ').Append(Parts[Parts.Length - 1]);
                return text.ToString();
            }
        }
    }
}
