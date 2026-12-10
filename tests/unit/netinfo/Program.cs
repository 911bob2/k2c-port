// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Tests of the network overlay's pure parts without Unity or the game (docs/port/network-overlay.md):
// rings and statistics, the sampler, the candidate pair summary (no address may come out), the
// link's received-byte counters, the overlay's words and its graph.
//   K2C.NetInfo.Tests unit
// Prints one line per test ("ok <name>" / "FAIL <name>: why") and a summary; exit code 1 on failure.

using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.RegularExpressions;
using K2C.Mod.Hud;
using K2C.Mod.Net.Direct;
using K2C.Mod.Net.Links;

internal static class Program
{
    private static int _passed, _failed;

    private static int Main(string[] args)
    {
        Rings();
        Sampler();
        Pairs();
        Counters();
        Overlay();
        Console.WriteLine($"summary: {_passed} passed, {_failed} failed");
        return _failed == 0 ? 0 : 1;
    }

    private static void Test(string name, Action body)
    {
        try
        {
            body();
            _passed++;
            Console.WriteLine("ok " + name);
        }
        catch (Exception error)
        {
            _failed++;
            Console.WriteLine("FAIL " + name + ": " + error.GetType().Name + ": " + error.Message);
        }
    }

    private static void Check(bool condition, string what)
    {
        if (!condition) throw new Exception(what);
    }

    private static void Equal<T>(T expected, T actual, string what)
    {
        if (!EqualityComparer<T>.Default.Equals(expected, actual))
            throw new Exception($"{what}: expected '{expected}', got '{actual}'");
    }

    private static void Near(double expected, double actual, string what, double tolerance = 1e-9)
    {
        if (double.IsNaN(expected) ? !double.IsNaN(actual) : Math.Abs(expected - actual) > tolerance)
            throw new Exception($"{what}: expected {expected}, got {actual}");
    }

    // ---- rings ---------------------------------------------------------------------------------

    private static void Rings()
    {
        Test("ring: empty and partial windows", () =>
        {
            var ring = new Ring(60);
            Equal(0, ring.Count, "empty");
            var empty = ring.Stats();
            Equal(0, empty.Valid, "no values");
            Check(double.IsNaN(empty.Min) && double.IsNaN(empty.Average) && double.IsNaN(empty.Max) && double.IsNaN(empty.Variation), "NaN when empty");
            Check(double.IsNaN(ring.Last), "no last");
            ring.Add(20);
            var one = ring.Stats();
            Equal(1, one.Valid, "one value");
            Near(20, one.Min, "min");
            Near(20, one.Max, "max");
            Near(20, one.Average, "avg");
            Check(double.IsNaN(one.Variation), "no variation with one value");
            ring.Add(30);
            ring.Add(10);
            var three = ring.Stats();
            Near(10, three.Min, "min of three");
            Near(30, three.Max, "max of three");
            Near(20, three.Average, "avg of three");
            Near(15, three.Variation, "variation: (10 + 20) / 2");
            Near(10, ring.Last, "last");
            Near(20, ring[0], "oldest first");
            Near(10, ring.Back(0), "newest back");
        });

        Test("ring: wraps at its capacity", () =>
        {
            var ring = new Ring(60);
            for (var i = 0; i < 150; i++) ring.Add(i);
            Equal(60, ring.Count, "count stays at 60");
            Near(90, ring[0], "oldest kept");
            Near(149, ring[59], "newest");
            Near(149, ring.Last, "last");
            var stats = ring.Stats();
            Near(90, stats.Min, "min over the window");
            Near(149, stats.Max, "max over the window");
            Near(119.5, stats.Average, "average over the window");
            Near(1, stats.Variation, "steps of one");
            ring.Clear();
            Equal(0, ring.Count, "cleared");
        });

        Test("ring: unknown seconds are skipped", () =>
        {
            var ring = new Ring(10);
            foreach (var v in new double[] { 10, -1, 50, 52, -1, -1, 12 }) ring.Add(v);
            var stats = ring.Stats();
            Equal(4, stats.Valid, "known values");
            Near(10, stats.Min, "min");
            Near(52, stats.Max, "max");
            Near(31, stats.Average, "avg");
            Near(2, stats.Variation, "variation only between neighbouring known seconds (50, 52)");
        });
    }

    // ---- sampler -------------------------------------------------------------------------------

    private static void Sampler()
    {
        Test("sampler: once a second", () =>
        {
            var sampler = new LinkSampler();
            Check(sampler.Due(0), "the first");
            Check(!sampler.Due(500), "not before a second");
            Check(sampler.Due(1000), "a second later");
            Check(!sampler.Due(1999), "the next");
            Check(sampler.Due(2001), "two seconds");
            Check(sampler.Due(9000), "after a long frame");
            Check(!sampler.Due(9500), "then on the new beat");
            Check(sampler.Due(10000), "the new beat");
        });

        Test("sampler: rates from totals, resets and resends", () =>
        {
            var sampler = new LinkSampler();
            sampler.Add(1, new LinkCounters { RttMs = 30, Path = 1, BytesOut = 1000, BytesIn = 500 }, 0);
            var h = sampler.Get(1);
            Near(-1, h.OutRate.Last, "no rate at the first sample");
            sampler.Add(1, new LinkCounters { RttMs = 40, Path = 2, BytesOut = 5100, BytesIn = 4300, Resent = 2 }, 1000);
            Near(4100, h.OutRate.Last, "out per second");
            Near(3800, h.InRate.Last, "in per second");
            Near(2, h.Resent.Last, "resends");
            sampler.Add(1, new LinkCounters { RttMs = -5, Path = 2, BytesOut = 7100, BytesIn = 4300, Resent = 2 }, 2000);
            Near(-1, h.Rtt.Last, "no round trip known");
            Near(2000, h.OutRate.Last, "out");
            Near(0, h.InRate.Last, "nothing in");
            Near(0, h.Resent.Last, "no new resends");
            // A new link starts its totals at zero again.
            sampler.Add(1, new LinkCounters { RttMs = 35, Path = 1, BytesOut = 300, BytesIn = 200 }, 3000);
            Near(300, h.OutRate.Last, "a total that went down counts from zero");
            Near(200, h.InRate.Last, "in after the reset");
            // Half a second apart: per second.
            sampler.Add(1, new LinkCounters { RttMs = 35, Path = 1, BytesOut = 800, BytesIn = 200 }, 3500);
            Near(1000, h.OutRate.Last, "scaled to a second");
            Equal(5, h.Samples, "samples");
            Equal(2L, h.ResentInWindow, "resends in the window");
            Near(2, h.Path[1], "path ring");
            Near(-1, h.Rtt[2], "unknown round trip kept as unknown");
            var stats = h.Rtt.Stats();
            Near(30, stats.Min, "rtt min");
            Near(40, stats.Max, "rtt max");
        });

        Test("sampler: peers come and go", () =>
        {
            var sampler = new LinkSampler();
            sampler.Add(1, new LinkCounters { RttMs = 1 }, 0);
            sampler.Add(2, new LinkCounters { RttMs = 1 }, 0);
            sampler.Add(3, new LinkCounters { RttMs = 1 }, 0);
            sampler.Keep(new HashSet<int> { 2, 3 });
            Check(sampler.Get(1) == null, "1 forgotten");
            sampler.Remove(3);
            Equal(1, sampler.Peers.Count(), "one left");
            for (var i = 0; i < 200; i++) sampler.Add(2, new LinkCounters { RttMs = i, BytesOut = i * 100 }, i * 1000L);
            Equal(PeerHistory.Window, sampler.Get(2).Samples, "a minute kept");
            sampler.Clear();
            Check(sampler.Get(2) == null, "cleared");
        });
    }

    // ---- the candidate pair --------------------------------------------------------------------

    private static readonly Regex DigitDotDigit = new Regex(@"\d\s*\.\s*\d");
    private static readonly Regex ColonHex = new Regex(@"[0-9A-Fa-f]\s*:\s*[0-9A-Fa-f]|::");

    private static void NoAddress(string text, string what)
    {
        Check(!DigitDotDigit.IsMatch(text ?? ""), what + ": digit-dot-digit in '" + text + "'");
        Check(!ColonHex.IsMatch(text ?? ""), what + ": colon-hex in '" + text + "'");
    }

    private static void Pairs()
    {
        var table = new (string pair, bool valid, string types, PairFamily family, string words)[]
        {
            ("a=candidate:1 1 UDP 2122317823 192.168.1.20 50123 typ host\na=candidate:2 1 UDP 2122317823 192.168.1.31 61000 typ host",
             true, "host/host", PairFamily.IPv4, "direct, IPv4, same network"),
            ("candidate:1 1 UDP 1686052607 203.0.113.7 40000 typ srflx raddr 10.0.0.2 rport 40000|candidate:9 1 UDP 1686052607 198.51.100.9 41000 typ srflx raddr 0.0.0.0 rport 0",
             true, "srflx/srflx", PairFamily.IPv4, "direct, IPv4, through the router"),
            ("1 1 UDP 2122317823 10.0.0.2 50000 typ host\n5 1 UDP 1845501695 198.51.100.9 41000 typ prflx",
             true, "host/prflx", PairFamily.IPv4, "direct, IPv4, through the router"),
            ("a=candidate:1 1 UDP 2122262783 2001:db8:85a3::8a2e:370:7334 50123 typ host\na=candidate:2 1 UDP 2122262783 2001:db8::1 50124 typ host",
             true, "host/host", PairFamily.IPv6, "direct, IPv6, open internet"),
            ("a=candidate:1 1 UDP 2122262783 fe80::1%eth0 50123 typ host\na=candidate:2 1 UDP 2122262783 fd7a:115c:a1e0::2 50124 typ host",
             true, "host/host", PairFamily.IPv6, "direct, IPv6, same network"),
            ("a=candidate:1 1 UDP 2122317823 127.0.0.1 50123 typ host\na=candidate:2 1 UDP 2122317823 127.0.0.1 50124 typ host",
             true, "host/host", PairFamily.IPv4, "direct, IPv4, on this device"),
            ("a=candidate:1 1 UDP 2122317823 ::ffff:127.0.0.1 50123 typ host\na=candidate:2 1 UDP 2122317823 ::1 50124 typ host",
             true, "host/host", PairFamily.Unknown, "direct, on this device"),
            ("a=candidate:1 1 UDP 41885439 203.0.113.50 3478 typ relay raddr 203.0.113.7 rport 40000\na=candidate:2 1 UDP 2122317823 198.51.100.9 41000 typ host",
             true, "relay/host", PairFamily.IPv4, "direct, IPv4, through a TURN server"),
            ("a=candidate:1 1 UDP 2122317823 3f2504e0-4f89-11d3-9a0c-0305e82c3301.local 50123 typ host\na=candidate:2 1 UDP 2122317823 192.168.0.4 50124 typ host",
             true, "host/host", PairFamily.IPv4, "direct, IPv4, same network"),
            ("a=candidate:1 1 UDP 2122317823 8.8.8.8 50123 typ host\na=candidate:2 1 UDP 2122317823 1.1.1.1 50124 typ host",
             true, "host/host", PairFamily.IPv4, "direct, IPv4, open internet"),
            ("a=candidate:1 1 UDP 2122317823 192.168.1.20 50123 typ host", false, "?/?", PairFamily.Unknown, "direct"),
            ("192.168.1.20:50123 -> 10.0.0.1:443", false, "?/?", PairFamily.Unknown, "direct"),
            ("a=candidate:1 1 UDP 2122317823 192.168.1.20 99999 typ host\na=candidate:2 1 UDP 1 10.0.0.1 1 typ host", false, "?/?", PairFamily.Unknown, "direct"),
            ("", false, "?/?", PairFamily.Unknown, "direct"),
            (null, false, "?/?", PairFamily.Unknown, "direct"),
            ("garbage 1.2.3.4 fe80::1 typ host x y z w v\nmore 5.6.7.8 ::1 typ srflx", false, "?/?", PairFamily.Unknown, "direct"),
            ("a=candidate:1 1 UDP 1 10.0.0.1 50000 typ weird\na=candidate:2 1 UDP 1 10.0.0.2 50001 typ host",
             true, "?/host", PairFamily.IPv4, "direct, IPv4"),
            (new string('9', 5000), false, "?/?", PairFamily.Unknown, "direct"),
        };
        Test("pair summary: types, family and words", () =>
        {
            foreach (var row in table)
            {
                var summary = PairInfo.Summarize(row.pair);
                var label = row.pair == null ? "null" : row.pair.Length > 60 ? row.pair.Substring(0, 60) : row.pair;
                Equal(row.valid, summary.Valid, label + ": valid");
                Equal(row.types, summary.Types, label + ": types");
                Equal(row.family, summary.Family, label + ": family");
                Equal(row.words, summary.Words, label + ": words");
            }
        });

        Test("pair summary: no address can come out", () =>
        {
            foreach (var row in table)
            {
                var s = PairInfo.Summarize(row.pair);
                foreach (var text in new[] { s.Words, s.Types, PairInfo.FamilyName(s.Family), PairInfo.Relation(s), s.LocalKind.ToString(), s.RemoteKind.ToString() })
                {
                    NoAddress(text, "summary");
                    NoAddress(NetOverlayText.Words(text), "overlay words");
                }
            }
            // The overlay's own words for a direct peer, from every row.
            foreach (var row in table)
            {
                var snapshot = new OverlaySnapshot { GamePeer = true, ShowsDirect = true };
                var peer = new OverlayPeer { Path = 2, DirectWords = PairInfo.Summarize(row.pair).Words };
                NoAddress(NetOverlayText.Connection(snapshot, peer), "connection line");
            }
        });
    }

    // ---- link counters -------------------------------------------------------------------------

    private static void Counters()
    {
        Test("link: received bytes per path and the last receive", () =>
        {
            var sent = new List<byte[]>();
            var relay = new QueuedPath((b, o, c) => { sent.Add(new byte[c]); return true; }, () => true);
            var link = new PeerLink(relay, new LinkConfig(), 0);
            Equal(-1L, link.LastReceiveAgeMs, "nothing yet");
            relay.Enqueue(new byte[] { 0x10, 1, (byte)'A' });
            relay.Enqueue(new byte[] { 0x01, 0, 0, 0, 0, 0, 0, 0 });
            link.Tick(100);
            Equal(11L, link.Stats.RelayWireBytesIn, "relay bytes in");
            Equal(0L, link.Stats.DirectWireBytesIn, "nothing direct");
            link.Tick(350);
            Equal(250L, link.LastReceiveAgeMs, "age since the last frame");
            relay.Enqueue(new byte[] { 0x10, 1 });
            link.Tick(400);
            Equal(13L, link.Stats.RelayWireBytesIn, "counted on");
            Equal(0L, link.LastReceiveAgeMs, "fresh");
            Equal(0L, link.Stats.ProbesSent, "no probe without a direct path");
        });
    }

    // ---- the overlay's words -------------------------------------------------------------------

    private const string MissingFromMenuFont = "%$&{}~'\"";

    private static OverlaySnapshot Sample()
    {
        var s = new OverlaySnapshot
        {
            Role = "HOST", GamePeer = true, Players = 1, Watchers = 1, RelayHost = "RELAY.EXAMPLE.ORG", RelayRttMs = 24.4,
            ShowsDirect = true, RttMs = 23.4, ModVersion = "0.1.0", NetVersion = 1, Platform = 3,
        };
        s.Peers.Add(new OverlayPeer
        {
            Peer = 1, Role = "PLAYER", Name = "Anna", Path = 2, PeerOnDirect = true, RttMs = 23,
            Rtt = new RingStats { Valid = 3, Min = 19, Max = 61, Average = 24.4, Variation = 4.2 },
            OutRate = 4100, InRate = 3800, Resent = 0, ToDirect = 2, ToRelay = 1, LastReceiveSeconds = 0.1,
            NetVersion = 1, Patch = "0.1.0", Platform = 1, HasInfo = true,
            DirectWords = "direct, IPv4, through the router",
            Graph = new double[] { 20, 30, -1, 61 }, GraphPath = new[] { 1, 2, 2, 2 },
        });
        s.Peers.Add(new OverlayPeer
        {
            Peer = 2, Role = "WATCHER", Name = "Ben", Path = 1, PeerOnDirect = false, RttMs = -1,
            Rtt = new RingStats { Min = double.NaN, Max = double.NaN, Average = double.NaN, Variation = double.NaN },
            OutRate = 900, InRate = -1, NetVersion = 1, HasInfo = false, State = "direct_ended silent",
        });
        return s;
    }

    private static void Overlay()
    {
        Test("overlay: compact line", () =>
        {
            var s = Sample();
            Equal("P2P 23 MS", NetOverlayText.Compact(s), "direct");
            Check(NetOverlayText.CompactDirect(s), "direct mark");
            s.ShowsDirect = false;
            s.RttMs = 48.6;
            Equal("RELAY 49 MS", NetOverlayText.Compact(s), "relay");
            Check(!NetOverlayText.CompactDirect(s), "relay mark");
            s.Stale = true;
            Equal("RELAY --- MS", NetOverlayText.Compact(s), "no answer for 3 s");
            s.Stale = false;
            s.GamePeer = false;
            Equal("RELAY SERVER 24 MS", NetOverlayText.Compact(s), "hosting, no player yet");
            s.RelayRttMs = -1;
            Equal("RELAY SERVER --- MS", NetOverlayText.Compact(s), "no relay round trip yet");
            s = Sample();
            s.Role = "WATCHER";
            Equal("WATCH P2P 23 MS", NetOverlayText.Compact(s), "a watcher");
            s = Sample();
            s.DirectAvailable = false;
            Equal("RELAY 23 MS", NetOverlayText.Compact(s), "a browser always says RELAY");
            Check(!NetOverlayText.CompactDirect(s), "no direct mark in a browser");
        });

        Test("overlay: numbers", () =>
        {
            Equal("---", NetOverlayText.Ms(-1), "unknown ms");
            Equal("---", NetOverlayText.Ms(double.NaN), "NaN ms");
            Equal("0", NetOverlayText.Ms(0.2), "zero");
            Equal("1235", NetOverlayText.Ms(1234.6), "rounded");
            Equal("99999", NetOverlayText.Ms(1e9), "capped");
            Equal("---", NetOverlayText.Rate(-1), "unknown rate");
            Equal("0 B/S", NetOverlayText.Rate(0), "nothing");
            Equal("820 B/S", NetOverlayText.Rate(820.4), "bytes");
            Equal("4.1 KB/S", NetOverlayText.Rate(4100), "kilobytes");
            Equal("38 KB/S", NetOverlayText.Rate(38200), "tens of kilobytes");
            Equal("1.2 MB/S", NetOverlayText.Rate(1200000), "megabytes");
            Equal("0.1", NetOverlayText.Seconds(0.12), "seconds");
            Equal("12", NetOverlayText.Seconds(12.4), "whole seconds");
            Equal("---", NetOverlayText.Seconds(-1), "unknown seconds");
        });

        Test("overlay: the relay by its host name only", () =>
        {
            Equal("RELAY.EXAMPLE.ORG", NetOverlayText.RelayHostOf("wss://relay.example.org/ws"), "host name");
            Equal("RELAY.EXAMPLE.ORG", NetOverlayText.RelayHostOf("wss://SECRETKEY1234567@relay.example.org:8443/x?y=1"), "no key, port or path");
            Equal("IPV4 SERVER", NetOverlayText.RelayHostOf("ws://192.168.1.5:8080"), "an IPv4 address");
            Equal("IPV4 SERVER", NetOverlayText.RelayHostOf("ws://127.0.0.1:41234/"), "loopback");
            Equal("IPV6 SERVER", NetOverlayText.RelayHostOf("ws://[2001:db8::1]:80/"), "an IPv6 address");
            Equal("SERVER", NetOverlayText.RelayHostOf("not a url"), "unreadable");
            Equal("SERVER", NetOverlayText.RelayHostOf(""), "empty");
            Equal("SERVER", NetOverlayText.RelayHostOf("wss://1.2.3.4.nip.io/"), "an address inside a host name");
            var longHost = NetOverlayText.RelayHostOf("wss://a-very-long-relay-host-name.of.some.example.org/");
            Check(longHost.Length <= 28 && longHost.StartsWith("...") && longHost.EndsWith("EXAMPLE.ORG"), longHost);
        });

        Test("overlay: addresses are scrubbed from free text", () =>
        {
            foreach (var bad in new[] { "10.0.0.1", "name 192.168.1.20", "fe80::1", "2001:db8::1", "::1", "host:8080", "a 1 . 2 . 3 . 4" })
            {
                Check(NetOverlayText.HasAddress(bad), "found in " + bad);
                Check(!NetOverlayText.HasAddress(NetOverlayText.Scrub(bad)), "scrubbed " + bad);
            }
            foreach (var good in new[] { "ANNA", "MOD 0.1.0  NET M1", "OUT 4.1 KB/S  IN 3.8 KB/S", "HOST  2 PEERS: 1 PLAYING, 1 WATCHING", "LAST 0.1 S" })
                Check(!NetOverlayText.HasAddress(good), "not an address: " + good);
            Equal("#", NetOverlayText.Name("10.0.0.1"), "a name that is an address");
            Equal("ANNA", NetOverlayText.Name("Anna"), "a name");
            Equal("PLAYER", NetOverlayText.Name(""), "no name");
        });

        Test("overlay: detailed lines", () =>
        {
            var lines = NetOverlayText.Detailed(Sample());
            var texts = lines.Where(l => !l.IsGraph).Select(l => l.Text).ToList();
            Equal("HOST  2 PEERS: 1 PLAYING, 1 WATCHING", texts[0], "role and peers");
            Equal("SERVER RELAY.EXAMPLE.ORG  24 MS", texts[1], "relay host");
            Equal("MOD 0.1.0  NET M1  PC", texts[2], "this build");
            Check(texts.Contains("PLAYER ANNA  P2P  23 MS"), "the player: " + string.Join(" | ", texts));
            Check(texts.Contains("  MIN 19  AVG 24  MAX 61  VAR 4"), "statistics");
            Check(texts.Contains("  OUT 4.1 KB/S  IN 3.8 KB/S  RESENT 0"), "rates");
            Check(texts.Contains("  DIRECT, IPV4, THROUGH THE ROUTER"), "connection in words");
            Check(texts.Contains("  SWITCHES 2/1  LAST 0.1 S"), "switches and last receive");
            Check(texts.Contains("  MOD 0.1.0  NET M1  ANDROID"), "the peer's patch and platform");
            Check(texts.Contains("WATCHER BEN  RELAY  --- MS"), "the watcher");
            Check(texts.Contains("  THROUGH THE RELAY"), "relay in words");
            Check(texts.Contains("  DIRECT ENDED SILENT"), "the attempt's end");
            Check(texts.Contains("  MOD OLDER BUILD  NET M1"), "a peer without INFO");
            var graphs = lines.Where(l => l.IsGraph).Select(l => l.Graph).ToList();
            Equal(2, graphs.Count, "a graph per peer");
            Equal(0, graphs[0], "the first peer's graph");
            foreach (var text in texts)
            {
                NoMissingLetters(text);
                Check(!NetOverlayText.HasAddress(text), "no address in " + text);
                Check(text.Length <= 44, "short enough for a third of the screen: " + text);
            }
            var s = Sample();
            s.Peers[0].PeerOnDirect = false;
            Check(NetOverlayText.Detailed(s).Any(l => l.Text == "PLAYER ANNA  P2P IN RELAY  23 MS"), "the peer still on the relay");
            s.DirectAvailable = false;
            var browser = NetOverlayText.Detailed(s).Select(l => l.Text).ToList();
            Check(browser.Contains("PLAYER ANNA  RELAY  23 MS") && browser.Contains("MOD 0.1.0  NET M1  PC  SERVER ONLY"), "browser: " + string.Join(" | ", browser));
            var guest = new OverlaySnapshot { Role = "PLAYER", GamePeer = true, RelayHost = "IPV4 SERVER", NetVersion = 1 };
            Equal("PLAYER  0 PEERS", NetOverlayText.Detailed(guest)[0].Text, "a joiner's head line");
            Equal(0, NetOverlayText.Scrubbed, "nothing had to be scrubbed at the end");
        });

        Test("overlay: graph cells", () =>
        {
            Equal(50, NetOverlayText.GraphTop(12), "top 50");
            Equal(100, NetOverlayText.GraphTop(50.5), "top 100");
            Equal(3200, NetOverlayText.GraphTop(99999), "largest top");
            Equal(50, NetOverlayText.GraphTop(double.NaN), "no values");
            var cells = NetOverlayText.GraphCells(new double[] { 100, 25, -1, 200 }, new[] { 1, 2, 2, 2 }, out var top);
            Equal(200, top, "scale");
            var w = NetOverlayText.GraphWidth;
            Equal(w * NetOverlayText.GraphHeight, cells.Length, "size");
            // Four samples, newest at the right: columns w-4 .. w-1.
            Equal(NetOverlayText.CellEmpty, cells[w - 5], "nothing before the first sample");
            Equal(NetOverlayText.CellRelay, cells[w - 4], "relay second at the bottom");
            Equal(NetOverlayText.CellRelay, cells[7 * w + (w - 4)], "100 of 200: 8 cells high");
            Equal(NetOverlayText.CellEmpty, cells[8 * w + (w - 4)], "and no higher");
            Equal(NetOverlayText.CellDirect, cells[w - 3], "direct second");
            Equal(NetOverlayText.CellDirect, cells[1 * w + (w - 3)], "25 of 200: 2 cells");
            Equal(NetOverlayText.CellEmpty, cells[2 * w + (w - 3)], "2 cells only");
            Equal(NetOverlayText.CellUnknown, cells[w - 2], "a second without a round trip");
            Equal(NetOverlayText.CellEmpty, cells[w + (w - 2)], "one cell for it");
            Equal(NetOverlayText.CellDirect, cells[15 * w + (w - 1)], "the largest fills the column");
            var tiny = NetOverlayText.GraphCells(new double[] { 0.1 }, new[] { 1 }, out _);
            Equal(NetOverlayText.CellRelay, tiny[w - 1], "a known second is at least one cell");
            var many = NetOverlayText.GraphCells(Enumerable.Range(0, 200).Select(i => (double)i).ToArray(), null, out top);
            Equal(200, top, "the last minute's largest decides");
            Equal(NetOverlayText.CellRelay, many[0], "the window is full");
        });
    }

    private static void NoMissingLetters(string text)
    {
        foreach (var c in text)
            Check(MissingFromMenuFont.IndexOf(c) < 0 && c < 128, "a letter the menu font lacks in '" + text + "'");
    }
}
