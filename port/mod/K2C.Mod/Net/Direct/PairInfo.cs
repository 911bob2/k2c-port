// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The direct path's candidate pair without its addresses (docs/port/network-overlay.md, "No
// addresses"). The native library names the pair in use as two SDP candidate lines with IP
// addresses and ports; the network overlay may show only what kind of connection it is. This
// reduces the text to the two candidate types, the address family and the address kinds, and
// nothing that came from the text itself leaves it: every output is one of a fixed set of words.
// Pure C#: compiles into tests/unit/direct and tests/unit/netinfo.

using System;
using System.Globalization;
using System.Net;
using System.Net.Sockets;

namespace K2C.Mod.Net.Direct
{
    public enum CandidateType
    {
        Unknown,
        Host,
        ServerReflexive,
        PeerReflexive,
        Relayed,
    }

    public enum PairFamily
    {
        Unknown,
        IPv4,
        IPv6,
        /// <summary>A browser's random .local name: the family is not known from the text.</summary>
        LocalName,
    }

    /// <summary>A candidate pair as kinds and types only; never an address, port or any text of the input.</summary>
    public struct PairSummary
    {
        public bool Valid;
        public CandidateType Local, Remote;
        public PairFamily Family;
        public OwnCandidates.Kind LocalKind, RemoteKind;

        /// <summary>The two types, as SDP names them ("host/srflx"); "?" for one not understood.</summary>
        public string Types => PairInfo.TypeName(Local) + "/" + PairInfo.TypeName(Remote);

        /// <summary>
        /// The connection in words, lower case: "direct, IPv4, through the router",
        /// "direct, IPv6, same network", "direct, on this device", or "direct" when the pair could
        /// not be read.
        /// </summary>
        public string Words
        {
            get
            {
                if (!Valid) return "direct";
                var family = PairInfo.FamilyName(Family);
                var how = PairInfo.Relation(this);
                return "direct" + (family.Length > 0 ? ", " + family : "") + (how.Length > 0 ? ", " + how : "");
            }
        }
    }

    public static class PairInfo
    {
        /// <summary>A pair text longer than this is not read (the library's own is two lines of about 100 characters).</summary>
        public const int MaxText = 2048;

        /// <summary>
        /// Reads the library's selected-pair text: two candidate lines (local first) separated by a
        /// line break or '|', each with or without "a=" and "candidate:" in front. Anything that does
        /// not read as two candidates gives a summary with <see cref="PairSummary.Valid"/> false.
        /// </summary>
        public static PairSummary Summarize(string pair)
        {
            var summary = new PairSummary();
            if (string.IsNullOrEmpty(pair) || pair.Length > MaxText) return summary;
            var parts = pair.Split(new[] { '\n', '\r', '|' }, StringSplitOptions.RemoveEmptyEntries);
            var found = 0;
            PairFamily localFamily = PairFamily.Unknown, remoteFamily = PairFamily.Unknown;
            foreach (var raw in parts)
            {
                var line = raw.Trim();
                if (line.Length == 0) continue;
                if (!Parse(line, out var type, out var family, out var kind)) continue;
                if (found == 0)
                {
                    summary.Local = type;
                    summary.LocalKind = kind;
                    localFamily = family;
                }
                else
                {
                    summary.Remote = type;
                    summary.RemoteKind = kind;
                    remoteFamily = family;
                }
                if (++found == 2) break;
            }
            if (found < 2) return new PairSummary();
            summary.Valid = true;
            // One side may be a .local name (a browser hides its address): the other side's family
            // is the pair's.
            summary.Family = localFamily == PairFamily.LocalName ? remoteFamily : remoteFamily == PairFamily.LocalName ? localFamily
                           : localFamily == remoteFamily ? localFamily : PairFamily.Unknown;
            if (localFamily == PairFamily.LocalName && remoteFamily == PairFamily.LocalName) summary.Family = PairFamily.LocalName;
            return summary;
        }

        // <foundation> <component> <transport> <priority> <address> <port> typ <type> [...]
        private static bool Parse(string line, out CandidateType type, out PairFamily family, out OwnCandidates.Kind kind)
        {
            type = CandidateType.Unknown;
            family = PairFamily.Unknown;
            kind = OwnCandidates.Kind.Special;
            if (line.StartsWith("a=", StringComparison.Ordinal)) line = line.Substring(2);
            if (line.StartsWith("candidate:", StringComparison.OrdinalIgnoreCase)) line = line.Substring("candidate:".Length);
            var fields = line.Split(new[] { ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries);
            if (fields.Length < 8 || !string.Equals(fields[6], "typ", StringComparison.OrdinalIgnoreCase)) return false;
            if (!int.TryParse(fields[5], NumberStyles.None, CultureInfo.InvariantCulture, out var port) || port > 65535) return false;
            type = TypeOf(fields[7]);
            var address = fields[4];
            var zone = address.IndexOf('%');
            if (zone > 0) address = address.Substring(0, zone);
            if (IPAddress.TryParse(address, out var ip))
            {
                if (ip.AddressFamily == AddressFamily.InterNetwork) family = PairFamily.IPv4;
                else if (ip.AddressFamily == AddressFamily.InterNetworkV6) family = ip.IsIPv4MappedToIPv6 ? PairFamily.IPv4 : PairFamily.IPv6;
                kind = OwnCandidates.Classify(ip);
            }
            else
            {
                kind = OwnCandidates.Classify(address);
                family = kind == OwnCandidates.Kind.Mdns ? PairFamily.LocalName : PairFamily.Unknown;
            }
            return true;
        }

        private static CandidateType TypeOf(string text)
        {
            switch ((text ?? "").ToLowerInvariant())
            {
                case "host": return CandidateType.Host;
                case "srflx": return CandidateType.ServerReflexive;
                case "prflx": return CandidateType.PeerReflexive;
                case "relay": return CandidateType.Relayed;
                default: return CandidateType.Unknown;
            }
        }

        public static string TypeName(CandidateType type)
        {
            switch (type)
            {
                case CandidateType.Host: return "host";
                case CandidateType.ServerReflexive: return "srflx";
                case CandidateType.PeerReflexive: return "prflx";
                case CandidateType.Relayed: return "relay";
                default: return "?";
            }
        }

        public static string FamilyName(PairFamily family)
        {
            switch (family)
            {
                case PairFamily.IPv4: return "IPv4";
                case PairFamily.IPv6: return "IPv6";
                case PairFamily.LocalName: return "local name";
                default: return "";
            }
        }

        /// <summary>How the two ends reach each other, in words (lower case); "" when not known.</summary>
        public static string Relation(PairSummary pair)
        {
            if (!pair.Valid) return "";
            if (pair.Local == CandidateType.Relayed || pair.Remote == CandidateType.Relayed) return "through a TURN server";
            if (pair.Local == CandidateType.ServerReflexive || pair.Remote == CandidateType.ServerReflexive ||
                pair.Local == CandidateType.PeerReflexive || pair.Remote == CandidateType.PeerReflexive)
                return "through the router";
            if (pair.Local != CandidateType.Host || pair.Remote != CandidateType.Host) return "";
            if (pair.LocalKind == OwnCandidates.Kind.Loopback && pair.RemoteKind == OwnCandidates.Kind.Loopback) return "on this device";
            if (Nearby(pair.LocalKind) && Nearby(pair.RemoteKind)) return "same network";
            return "open internet";
        }

        // Addresses that only reach as far as the local network (or an overlay such as a VPN).
        private static bool Nearby(OwnCandidates.Kind kind) =>
            kind == OwnCandidates.Kind.Private || kind == OwnCandidates.Kind.LinkLocal || kind == OwnCandidates.Kind.UniqueLocal ||
            kind == OwnCandidates.Kind.Mdns || kind == OwnCandidates.Kind.Loopback || kind == OwnCandidates.Kind.Shared;
    }
}
