// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// What a peer's session description may contain before it is handed to the native library
// (docs/research/direct-path.md 5.3 and 9.2): exactly one data section and a SHA-256
// fingerprint; at most 16 candidates, UDP, port 1024 or above, no loopback (unless a test asks),
// multicast, broadcast or unspecified address, and no host names other than a browser's
// ".local" names. A relay that rewrites descriptions can then make a peer send ICE checks to at
// most a few chosen addresses, and never to this machine's own services.
// No Unity or game types: compiles into tests/unit/direct.

using System;
using System.Net;
using System.Net.Sockets;
using System.Text;

namespace K2C.Mod.Net.Direct
{
    public static class SdpRules
    {
        public const int MaxCandidates = 16;
        public const int MinPort = 1024;

        /// <summary>
        /// Checks <paramref name="sdp"/> and returns it without the candidates that break the
        /// rules (<paramref name="dropped"/> of them), or null with <paramref name="why"/> when the
        /// description itself is refused.
        /// </summary>
        public static string Clean(string sdp, bool allowLoopback, out int kept, out int dropped, out string why)
        {
            kept = dropped = 0;
            why = null;
            if (string.IsNullOrEmpty(sdp) || sdp.Length > DirectWire.MaxSdp)
            {
                why = "empty or oversized description";
                return null;
            }
            var lines = sdp.Replace("\r\n", "\n").Split('\n');
            var media = 0;
            var application = false;
            var fingerprint = false;
            var output = new StringBuilder(sdp.Length);
            foreach (var raw in lines)
            {
                var line = raw.TrimEnd('\r');
                if (line.Length == 0) continue;
                if (line.StartsWith("m=", StringComparison.Ordinal))
                {
                    media++;
                    application = line.StartsWith("m=application ", StringComparison.Ordinal);
                }
                else if (line.StartsWith("a=fingerprint:", StringComparison.Ordinal))
                {
                    fingerprint |= line.StartsWith("a=fingerprint:sha-256 ", StringComparison.OrdinalIgnoreCase);
                }
                else if (line.StartsWith("a=candidate:", StringComparison.Ordinal))
                {
                    if (kept >= MaxCandidates || !CandidateAllowed(line, allowLoopback))
                    {
                        dropped++;
                        continue;
                    }
                    kept++;
                }
                output.Append(line).Append("\r\n");
            }
            if (media != 1 || !application)
            {
                why = media == 0 ? "no media section" : "only one data section is allowed (" + media + " sections)";
                return null;
            }
            if (!fingerprint)
            {
                why = "no sha-256 fingerprint";
                return null;
            }
            return output.ToString();
        }

        /// <summary>One <c>a=candidate:</c> line: whether it may be used.</summary>
        public static bool CandidateAllowed(string line, bool allowLoopback)
        {
            // a=candidate:<foundation> <component> <transport> <priority> <address> <port> typ <type> ...
            var parts = line.Substring("a=candidate:".Length).Split(' ');
            if (parts.Length < 8 || parts[6] != "typ") return false;
            if (!string.Equals(parts[2], "udp", StringComparison.OrdinalIgnoreCase)) return false;
            if (!int.TryParse(parts[5], out var port) || port < MinPort || port > 65535) return false;
            return AddressAllowed(parts[4], allowLoopback);
        }

        public static bool AddressAllowed(string address, bool allowLoopback)
        {
            if (string.IsNullOrEmpty(address) || address.Length > 253) return false;
            if (IPAddress.TryParse(address, out var ip))
            {
                if (ip.AddressFamily == AddressFamily.InterNetwork)
                {
                    var b = ip.GetAddressBytes();
                    if (b[0] == 0) return false;                                   // unspecified, "this network"
                    if (b[0] == 127) return allowLoopback;
                    if (b[0] >= 224) return false;                                 // multicast, reserved, broadcast
                    return true;
                }
                if (ip.AddressFamily == AddressFamily.InterNetworkV6)
                {
                    if (ip.Equals(IPAddress.IPv6Loopback)) return allowLoopback;
                    if (ip.Equals(IPAddress.IPv6Any) || ip.IsIPv6Multicast) return false;
                    if (ip.IsIPv4MappedToIPv6) return AddressAllowed(ip.MapToIPv4().ToString(), allowLoopback);
                    return true;
                }
                return false;
            }
            // A browser hides its local address behind a random mDNS name; nothing else by name.
            if (!address.EndsWith(".local", StringComparison.OrdinalIgnoreCase)) return false;
            foreach (var c in address)
                if (!(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '-' || c == '.')) return false;
            return true;
        }
    }
}
