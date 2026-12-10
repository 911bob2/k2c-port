// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Tests of the direct path's wiring (port/mod/K2C.Mod/Net/Direct) without Unity or the game.
//   K2C.Direct.Tests unit      everything; the native part only when k2c_rtc.dll is beside the program
//   K2C.Direct.Tests native    the native part alone (fails when the library is missing)
// Prints one line per test ("ok <name>" / "FAIL <name>: why" / "skip <name>: why") and a summary.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Text;
using System.Threading;
using K2C.Mod.Net;
using K2C.Mod.Net.Direct;
using K2C.Mod.Net.Links;

internal static class Program
{
    private static int _passed, _failed, _skipped;

    private static int Main(string[] args)
    {
        var mode = args.Length > 0 ? args[0] : "unit";
        var watch = Stopwatch.StartNew();
        if (mode == "unit")
        {
            Wire();
            Sdp();
            Own();
            Label();
            Compatibility();
            Negotiation();
            Switching();
            Hostile();
            Settings();
        }
        if (mode == "unit" || mode == "native") Native(required: mode == "native");
        Console.WriteLine($"summary: {_passed} passed, {_failed} failed, {_skipped} skipped, {watch.Elapsed.TotalSeconds:0.0} s");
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
        catch (SkipException skip)
        {
            _skipped++;
            Console.WriteLine("skip " + name + ": " + skip.Message);
        }
        catch (Exception error)
        {
            _failed++;
            Console.WriteLine("FAIL " + name + ": " + error.Message);
            Console.WriteLine(error.StackTrace);
        }
    }

    private sealed class SkipException : Exception
    {
        public SkipException(string why) : base(why) { }
    }

    private static void Check(bool condition, string what)
    {
        if (!condition) throw new Exception(what);
    }

    private static void Equal<T>(T expected, T actual, string what)
    {
        if (!EqualityComparer<T>.Default.Equals(expected, actual)) throw new Exception($"{what}: expected {expected}, got {actual}");
    }

    // ---- frames ------------------------------------------------------------------------------

    private static void Wire()
    {
        Test("wire: LINK_CAPS round trip, 0 means 65536", () =>
        {
            var caps = DirectWire.Caps(DirectWire.FlagDirect | DirectWire.FlagBrowser);
            Equal(5, caps.Length, "size");
            Check(DirectWire.ReadCaps(caps, 0, caps.Length, out var v, out var f, out var max), "read");
            Equal((byte)1, v, "version");
            Equal((byte)3, f, "flags");
            Equal(65536, max, "max");
            Check(!DirectWire.ReadCaps(caps, 0, 4, out _, out _, out _), "short accepted");
            Check(!DirectWire.ReadCaps(new byte[] { 0x20, 0, 1, 0, 0 }, 0, 5, out _, out _, out _), "version 0 accepted");
            Check(DirectWire.ReadCaps(new byte[] { 0x20, 2, 1, 0, 0, 9, 9 }, 0, 7, out v, out _, out _) && v == 2, "a later, longer version refused");
        });
        Test("wire: offer, answer and end round trip; malformed refused", () =>
        {
            var offer = DirectWire.Description(DirectWire.KindOffer, 513, "v=0\r\n");
            Equal((byte)0x28, offer[0], "kind");
            Check(DirectWire.ReadDescription(offer, 0, offer.Length, out var a, out var sdp, out _), "read");
            Equal((ushort)513, a, "attempt");
            Equal("v=0\r\n", sdp, "sdp");
            Check(!DirectWire.ReadDescription(new byte[] { 0x28, 0, 0, (byte)'v' }, 0, 4, out _, out _, out _), "attempt 0");
            Check(!DirectWire.ReadDescription(new byte[] { 0x28, 1, 0 }, 0, 3, out _, out _, out _), "empty");
            Check(!DirectWire.ReadDescription(new byte[] { 0x28, 1, 0, 0xC3, 0xA9 }, 0, 5, out _, out _, out _), "non-ASCII");
            var big = DirectWire.Description(DirectWire.KindOffer, 1, new string('a', DirectWire.MaxSdp + 1));
            Check(!DirectWire.ReadDescription(big, 0, big.Length, out _, out _, out var why) && why.Contains("16384"), "oversized");
            var end = DirectWire.End(7, DirectWire.EndRetry);
            Check(DirectWire.ReadEnd(end, 0, end.Length, out var ea, out var er) && ea == 7 && er == 4, "end");
            Check(!DirectWire.ReadEnd(end, 0, 3, out _, out _), "short end");
        });
        Test("wire: signalling kinds pass the link unnumbered", () =>
        {
            foreach (var kind in new byte[] { 0x20, 0x28, 0x29, 0x2A, 0x2B, 0x2F })
                Check(LinkWire.IsSignal(kind) && !LinkWire.IsLinkKind(kind), "kind " + kind);
        });
    }

    // ---- SDP rules -----------------------------------------------------------------------------

    private const string Head = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n";
    private const string App = "m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\nc=IN IP4 0.0.0.0\r\na=fingerprint:sha-256 AB:CD\r\n";

    private static string Cand(string address, int port = 50000, string transport = "udp") =>
        $"a=candidate:1 1 {transport} 2122260223 {address} {port} typ host\r\n";

    private static void Sdp()
    {
        Test("sdp: candidates outside the rules are dropped", () =>
        {
            var sdp = Head + App + Cand("192.168.1.20") + Cand("2001:db8::5") + Cand("abcd-1234.local") + Cand("127.0.0.1") +
                      Cand("::1") + Cand("10.0.0.1", 80) + Cand("10.0.0.2", 50000, "tcp") + Cand("224.0.0.1") + Cand("255.255.255.255") +
                      Cand("0.0.0.0") + Cand("evil.example.com") + Cand("::") + Cand("ff02::1") + Cand("::ffff:127.0.0.1") +
                      "a=candidate:broken\r\n";
            var clean = SdpRules.Clean(sdp, false, out var kept, out var dropped, out var why);
            Check(clean != null, "refused: " + why);
            Equal(3, kept, "kept");
            Equal(12, dropped, "dropped");
            Check(clean.Contains("192.168.1.20") && clean.Contains("abcd-1234.local") && !clean.Contains("127.0.0.1 ") &&
                  !clean.Contains("evil"), "wrong candidates kept");
            Check(clean.Contains("a=fingerprint:sha-256 AB:CD\r\n"), "other lines kept");
            clean = SdpRules.Clean(sdp, true, out kept, out _, out _);
            Equal(6, kept, "kept with loopback allowed");
        });
        Test("sdp: at most 16 candidates", () =>
        {
            var sdp = new StringBuilder(Head + App);
            for (var i = 0; i < 40; i++) sdp.Append(Cand("10.0.0." + (i + 1)));
            Check(SdpRules.Clean(sdp.ToString(), false, out var kept, out var dropped, out _) != null, "refused");
            Equal(16, kept, "kept");
            Equal(24, dropped, "dropped");
        });
        Test("sdp: audio, two sections, no or weak fingerprint are refused", () =>
        {
            Check(SdpRules.Clean(Head + "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=fingerprint:sha-256 AB\r\n", false, out _, out _, out _) == null, "audio");
            Check(SdpRules.Clean(Head + App + App, false, out _, out _, out _) == null, "two sections");
            Check(SdpRules.Clean(Head + App.Replace("sha-256", "sha-1"), false, out _, out _, out _) == null, "sha-1");
            Check(SdpRules.Clean(Head + "a=fingerprint:sha-256 AB\r\n", false, out _, out _, out _) == null, "no section");
            Check(SdpRules.Clean("", false, out _, out _, out _) == null, "empty");
        });
    }

    // ---- what this side offers (OwnCandidates) ---------------------------------------------------

    private static string Line(string type, string address, int port = 50000, string tail = "", string transport = "UDP") =>
        $"a=candidate:1 1 {transport} 2114977791 {address} {port} typ {type}{(tail.Length > 0 ? " " + tail : "")}";

    /// <summary>
    /// A description shaped like libdatachannel's with libjuice (as gathered on a Windows PC with a
    /// LAN, virtual switches and a VPN; addresses replaced by documentation and example ones).
    /// </summary>
    private const string Library =
        "v=0\r\no=rtc 1669259384 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\na=group:BUNDLE 0\r\na=msid-semantic:WMS *\r\n" +
        "a=ice-options:ice2 trickle\r\na=fingerprint:sha-256 0F:BD:12:34\r\n" +
        "m=application 49974 UDP/DTLS/SCTP webrtc-datachannel\r\nc=IN IP4 192.168.1.20\r\na=mid:0\r\na=sendrecv\r\n" +
        "a=sctp-port:5000\r\na=max-message-size:65537\r\na=setup:actpass\r\na=ice-ufrag:sZKV\r\na=ice-pwd:gTnbnF3EYEjOF1kafWgbm6\r\n" +
        "a=candidate:3 1 UDP 2116025855 fd7a:115c:a1e0::1 49974 typ host\r\n" +
        "a=candidate:1 1 UDP 2114977791 192.168.1.20 49974 typ host\r\n" +
        "a=candidate:2 1 UDP 2114977535 192.168.56.1 49974 typ host\r\n" +
        "a=candidate:4 1 UDP 2114977023 100.101.102.103 49974 typ host\r\n" +
        "a=candidate:5 1 UDP 2114976767 192.168.200.1 49974 typ host\r\n" +
        "a=candidate:6 1 UDP 2114976511 172.27.0.1 49974 typ host\r\n" +
        "a=candidate:7 1 UDP 1678768639 203.0.113.7 49974 typ srflx raddr 0.0.0.0 rport 0\r\n" +
        "a=end-of-candidates\r\n";

    private static void Own()
    {
        // (line, loopback test knob, host candidates offered, expected: kept | rewritten | withheld:<reason>)
        var rows = new (string line, bool loopback, bool host, string expect)[]
        {
            (Line("host", "203.0.113.7"), false, true, "kept"),
            (Line("host", "192.168.1.20"), false, true, "kept"),
            (Line("host", "10.1.2.3"), false, true, "kept"),
            (Line("host", "172.16.0.5"), false, true, "kept"),
            (Line("host", "172.32.0.1"), false, true, "kept"),             // outside 172.16/12: public
            (Line("host", "100.101.102.103"), false, true, "withheld:shared"),
            (Line("host", "100.64.0.1"), false, true, "withheld:shared"),
            (Line("host", "100.127.255.254"), false, true, "withheld:shared"),
            (Line("host", "100.63.255.255"), false, true, "kept"),         // just outside 100.64/10
            (Line("host", "100.128.0.1"), false, true, "kept"),
            (Line("host", "::ffff:100.101.102.103"), false, true, "withheld:shared"),
            (Line("host", "169.254.10.20"), false, true, "withheld:link_local"),
            (Line("host", "127.0.0.1"), false, true, "withheld:loopback"),
            (Line("host", "127.0.0.1"), true, true, "kept"),
            (Line("host", "::1"), false, true, "withheld:loopback"),
            (Line("host", "fe80::1"), false, true, "withheld:link_local"),
            (Line("host", "fec0::1"), false, true, "withheld:link_local"),
            (Line("host", "fd7a:115c:a1e0::1"), false, true, "withheld:unique_local"),
            (Line("host", "fc00::1"), false, true, "withheld:unique_local"),
            (Line("host", "2001:db8::1"), false, true, "kept"),
            (Line("host", "2001::1"), false, true, "withheld:tunnel"),       // Teredo
            (Line("host", "2002:cb00:7107::1"), false, true, "withheld:tunnel"), // 6to4
            (Line("host", "64:ff9b::cb00:7107"), false, true, "withheld:special"),
            (Line("host", "ff02::1"), false, true, "withheld:special"),
            (Line("host", "::"), false, true, "withheld:special"),
            (Line("host", "0.0.0.0"), false, true, "withheld:special"),
            (Line("host", "224.0.0.1"), false, true, "withheld:special"),
            (Line("host", "240.0.0.1"), false, true, "withheld:special"),
            (Line("host", "255.255.255.255"), false, true, "withheld:special"),
            (Line("host", "192.0.0.4"), false, true, "withheld:special"),     // 464XLAT on Android
            (Line("host", "198.18.0.1"), false, true, "withheld:special"),
            (Line("host", "0f1e2d3c-aaaa-bbbb-cccc-0123456789ab.local"), false, true, "kept"),
            (Line("host", "evil.example.com"), false, true, "withheld:name"),
            (Line("host", "192.168.1.20"), false, false, "withheld:host_off"),
            (Line("host", "203.0.113.7"), false, false, "withheld:host_off"),
            (Line("srflx", "203.0.113.7", tail: "raddr 0.0.0.0 rport 0"), false, true, "kept"),
            (Line("srflx", "203.0.113.7", tail: "raddr 0.0.0.0 rport 0"), false, false, "kept"),
            (Line("srflx", "203.0.113.7", tail: "raddr 192.168.1.20 rport 50000 generation 0"), false, true, "rewritten"),
            (Line("srflx", "203.0.113.7"), false, true, "rewritten"),        // the pair added
            (Line("srflx", "2001:db8::1", tail: "raddr 2001:db8::2 rport 50000"), false, true, "rewritten"),
            (Line("srflx", "100.101.102.103", tail: "raddr 0.0.0.0 rport 0"), false, true, "withheld:shared"),
            (Line("srflx", "127.0.0.1", tail: "raddr 0.0.0.0 rport 0"), true, false, "kept"),
            (Line("srflx", "127.0.0.1", tail: "raddr 0.0.0.0 rport 0"), false, false, "withheld:loopback"),
            (Line("relay", "203.0.113.7", tail: "raddr 0.0.0.0 rport 0"), false, true, "withheld:type_relay"),
            (Line("prflx", "203.0.113.7"), false, true, "withheld:type_prflx"),
            (Line("host", "192.168.1.20", 9, "tcptype active", "TCP"), false, true, "withheld:tcp"),
            ("a=candidate:broken", false, true, "withheld:malformed"),
            ("a=candidate:1 1 UDP x 192.168.1.20 50000 typ host", false, true, "withheld:malformed"),
        };
        Test("own: the rule, line by line (kept, withheld, rewritten)", () =>
        {
            var failures = new List<string>();
            foreach (var row in rows)
            {
                var sdp = Head + App + row.line + "\r\n";
                var output = OwnCandidates.Filter(sdp, row.loopback, row.host, out var report);
                var candidate = output.Split(new[] { "\r\n" }, StringSplitOptions.None).FirstOrDefault(l => l.StartsWith("a=candidate:"));
                string got;
                if (report.Withheld == 1 && report.Offered == 0 && candidate == null) got = "withheld:" + report.WithheldWhy.Split(':')[0];
                else if (report.Offered == 1 && candidate == row.line) got = "kept";
                else if (report.Offered == 1 && candidate != null && candidate.Contains(" raddr 0.0.0.0 rport 0") &&
                         candidate.StartsWith(row.line.Substring(0, row.line.IndexOf(" typ ", StringComparison.Ordinal))))
                    got = "rewritten";
                else got = $"offered {report.Offered}, withheld {report.Withheld} ({report.WithheldWhy}), line '{candidate}'";
                if (got != row.expect) failures.Add($"{row.line} (loopback {row.loopback}, host {row.host}): expected {row.expect}, got {got}");
            }
            Check(failures.Count == 0, failures.Count + " rows wrong:\n  " + string.Join("\n  ", failures));
        });
        Test("own: a rewritten server-reflexive line keeps its other fields and still passes the receiving side's rules", () =>
        {
            var line = Line("srflx", "203.0.113.7", tail: "raddr 192.168.1.20 rport 50000 generation 0 network-id 1");
            var output = OwnCandidates.Filter(Head + App + line + "\r\n", false, true, out _);
            Check(output.Contains("a=candidate:1 1 UDP 2114977791 203.0.113.7 50000 typ srflx raddr 0.0.0.0 rport 0 generation 0 network-id 1\r\n"),
                  "rewritten line: " + output);
            Check(!output.Contains("192.168.1.20"), "the private base address is still there");
            Check(SdpRules.Clean(output, false, out var kept, out _, out var why) != null && kept == 1, "refused by SdpRules: " + why);
        });
        Test("own: a library-shaped description loses the VPN addresses and nothing else; c= stays the default", () =>
        {
            var output = OwnCandidates.Filter(Library, false, true, out var report);
            Equal(5, report.Offered, "offered");
            Equal(2, report.Withheld, "withheld");
            Equal("shared:1,unique_local:1", report.WithheldWhy, "why");
            Equal(0, report.Rewritten, "rewritten");
            Check(!output.Contains("100.101.102.103") && !output.Contains("fd7a:"), "a VPN address is still in it");
            Check(output.Contains("c=IN IP4 192.168.1.20\r\n") && output.Contains("m=application 49974 "), "c= or m= changed");
            Check(output.Contains("a=candidate:7 1 UDP 1678768639 203.0.113.7 49974 typ srflx raddr 0.0.0.0 rport 0\r\n"), "srflx changed");
            Check(output.Contains("a=end-of-candidates\r\n") && output.Contains("a=ice-pwd:gTnbnF3EYEjOF1kafWgbm6\r\n"), "other lines lost");
            Equal("192.168.1.20 host,192.168.56.1 host,192.168.200.1 host,172.27.0.1 host,203.0.113.7 srflx", report.OfferedList, "offered list");
            // Every other line is unchanged, in order.
            var before = Library.Split(new[] { "\r\n" }, StringSplitOptions.RemoveEmptyEntries).Where(l => !l.Contains("100.101.102.103") && !l.Contains("fd7a:"));
            Check(before.SequenceEqual(output.Split(new[] { "\r\n" }, StringSplitOptions.RemoveEmptyEntries)), "lines changed or reordered");
            Check(SdpRules.Clean(output, false, out var kept, out _, out var why) != null && kept == 5, "the peer would refuse it: " + why);
        });
        Test("own: when the default address is withheld, c= and m= name the next one, or 0.0.0.0 and port 9", () =>
        {
            var sdp = Library.Replace("c=IN IP4 192.168.1.20", "c=IN IP4 100.101.102.103")
                             .Replace("2114977023 100.101.102.103", "2114977999 100.101.102.103");
            var output = OwnCandidates.Filter(sdp, false, true, out var report);
            Check(output.Contains("c=IN IP4 192.168.1.20\r\n"), "c=: " + output);
            Equal(1, report.Rewritten, "rewritten");
            // Server-reflexive only (the NAT emulator's knob): no host address anywhere.
            output = OwnCandidates.Filter(Library, false, false, out report);
            Equal(1, report.Offered, "offered");
            Equal(6, report.Withheld, "withheld");
            Equal("host_off:6", report.WithheldWhy, "why");
            Check(output.Contains("c=IN IP4 0.0.0.0\r\n") && output.Contains("m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n"), "c=/m=: " + output);
            Check(!output.Contains("192.168.") && !output.Contains("172.27."), "a host address is still in it");
            // An IPv6-only host list names IP6 in c=.
            output = OwnCandidates.Filter(Head + App + Line("host", "2001:db8::1", 40000) + "\r\n", false, true, out _);
            Check(output.Contains("c=IN IP6 2001:db8::1\r\n") && output.Contains("m=application 40000 "), "IPv6 default: " + output);
            // An o= line naming a real address is set back to 127.0.0.1.
            output = OwnCandidates.Filter(Library.Replace("IN IP4 127.0.0.1", "IN IP4 192.168.1.20"), false, true, out _);
            Check(output.Contains("o=rtc 1669259384 0 IN IP4 127.0.0.1\r\n"), "o=: " + output);
        });
        Test("own: at most 4 private IPv4 hosts, 2 global IPv6 hosts and 16 candidates, in the library's order", () =>
        {
            var sdp = new StringBuilder(Head + App);
            for (var i = 1; i <= 6; i++) sdp.Append(Line("host", "192.168.1." + i, 50000 + i)).Append("\r\n");
            for (var i = 1; i <= 3; i++) sdp.Append(Line("host", "2001:db8::" + i, 50000 + i)).Append("\r\n");
            var output = OwnCandidates.Filter(sdp.ToString(), false, true, out var report);
            Equal(6, report.Offered, "offered");
            Equal("cap_ipv6:1,cap_private:2", report.WithheldWhy, "why");
            Check(output.Contains("192.168.1.4 ") && !output.Contains("192.168.1.5 ") && output.Contains("2001:db8::2 ") && !output.Contains("2001:db8::3 "),
                  "the wrong ones kept: " + report.OfferedList);
            sdp = new StringBuilder(Head + App);
            for (var i = 1; i <= 20; i++) sdp.Append(Line("host", "203.0.113." + i)).Append("\r\n");
            OwnCandidates.Filter(sdp.ToString(), false, true, out report);
            Equal(16, report.Offered, "offered of 20 public");
            Equal("cap_total:4", report.WithheldWhy, "why");
        });
        Test("own: net_path status counts what each side offered and withheld", () =>
        {
            var rtc = new FakeRtc();
            rtc.MakeSdp = id => "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n" +
                                "c=IN IP4 0.0.0.0\r\na=fingerprint:sha-256 AA:BB\r\na=x-fake-id:" + id + "\r\n" +
                                "a=candidate:1 1 udp 2122260223 127.0.0.1 " + (40000 + id) + " typ host\r\n" +
                                "a=candidate:2 1 udp 2122260000 100.101.102.103 " + (40000 + id) + " typ host\r\n" +
                                "a=candidate:3 1 udp 2122259999 fe80::1 " + (40000 + id) + " typ host\r\n";
            var p = Connected(rtc);
            var host = p.Host.Describe();
            var joiner = p.Joiner.Describe();
            foreach (var json in new[] { host, joiner })
            {
                Check(json.Contains("\"descriptions_sent\":1,\"candidates_offered\":1,\"candidates_withheld\":2,"), "counters: " + json);
                Check(json.Contains("\"withheld_why\":\"link_local:1,shared:1\""), "why: " + json);
                Check(json.Contains("\"offered_candidates\":\"127.0.0.1 host\""), "list: " + json);
                Check(json.Contains("\"offer_host\":true"), "offer_host: " + json);
            }
            // What went over the relay holds none of the withheld addresses.
            foreach (var frame in p.RelayToJoiner.Concat(p.RelayToHost))
            {
                if (frame[0] != DirectWire.KindOffer && frame[0] != DirectWire.KindAnswer) continue;
                Check(DirectWire.ReadDescription(frame, 0, frame.Length, out _, out var sdp, out _), "unreadable description");
                Check(!sdp.Contains("100.101.102.103") && !sdp.Contains("fe80::1"), "a withheld address went out: " + sdp);
            }
        });
    }

    // ---- the label ---------------------------------------------------------------------------

    private static void Label()
    {
        Test("label: a steady direct path shows after 3 s; flapping reads relay", () =>
        {
            var label = new PathLabel();
            long t = 0;
            for (; t < 2900; t += 100) Check(!label.Update(true, t), "direct too early at " + t);
            for (; t < 3200; t += 100) label.Update(true, t);
            Check(label.Direct, "direct not shown after 3 s");
            var flap = new PathLabel();
            var changes = 0;
            for (t = 0; t < 120000; t += 100)
            {
                var before = flap.Direct;
                flap.Update(t / 2000 % 2 == 0, t); // changes every 2 s
                if (flap.Direct != before) changes++;
            }
            Equal(0, changes, "label changes while flapping every 2 s");
            var slow = new PathLabel();
            var times = new List<long>();
            for (t = 0; t < 120000; t += 100)
            {
                var before = slow.Direct;
                slow.Update(t / 4000 % 2 == 0, t); // changes every 4 s
                if (slow.Direct != before) times.Add(t);
            }
            for (var i = 1; i < times.Count; i++) Check(times[i] - times[i - 1] >= PathLabel.MinGapMs, "changes closer than 10 s");
        });
    }

    // ---- two sides over the fake relay -------------------------------------------------------------

    private static DirectOptions Opts(bool announce = true, bool allow = true) => new DirectOptions
    {
        Announce = announce, AllowDirect = allow, AllowLoopback = true, Bind = "127.0.0.1",
    };

    private static byte[] Frame(int n, int size = 40)
    {
        var frame = new byte[size];
        frame[0] = 0x01;
        BitConverter.GetBytes(n).CopyTo(frame, 1);
        for (var i = 5; i < size; i++) frame[i] = (byte)(n + i);
        return frame;
    }

    private static void ExpectFrames(List<byte[]> got, int count, int size, string side)
    {
        Equal(count, got.Count, side + " frames");
        for (var i = 0; i < count; i++)
        {
            var want = Frame(i, size);
            Check(got[i].Length == want.Length && got[i].SequenceEqual(want), side + " frame " + i + " differs");
        }
    }

    private static void Compatibility()
    {
        Test("compatibility: a joiner without the link layer gets exactly today's frames, and so does the host", () =>
        {
            var rtc = new FakeRtc();
            var p = new Pair(Opts(), Opts(announce: false), rtc, rtc);
            p.Step();
            p.Host.OfferCaps(Pair.JoinerId);
            for (var i = 0; i < 200; i++)
            {
                p.Host.Send(Pair.JoinerId, Frame(i));
                p.Joiner.Send(0, Frame(i));
                p.Step();
            }
            p.Run(3000);
            ExpectFrames(p.JoinerGot, 200, 40, "joiner");
            ExpectFrames(p.HostGot, 200, 40, "host");
            // What the joiner sent on the relay is exactly its frames: no CAPS, no ACK, no keepalive.
            Equal(200, p.RelayToHost.Count, "joiner's relay frames");
            Check(p.RelayToHost.Select((f, i) => f.SequenceEqual(Frame(i))).All(x => x), "joiner's relay bytes changed");
            // The host sent its one LINK_CAPS and nothing else of the link layer.
            Equal(201, p.RelayToJoiner.Count, "host's relay frames");
            Equal((byte)0x20, p.RelayToJoiner[0][0], "the first is LINK_CAPS");
            Check(!p.Host.Link(Pair.JoinerId).Numbering && !p.Joiner.Link(0).Numbering, "numbering started");
            Equal(0, rtc.Created, "connections");
            Check(p.HostBad.Count == 0 && p.JoinerBad.Count == 0 && p.Ended.Count == 0, "errors");
        });
        Test("compatibility: a host without the link layer never sends LINK_CAPS; a joiner with it stays plain", () =>
        {
            var rtc = new FakeRtc();
            var p = new Pair(Opts(announce: false), Opts(), rtc, rtc);
            p.Host.OfferCaps(Pair.JoinerId);
            for (var i = 0; i < 200; i++)
            {
                p.Host.Send(Pair.JoinerId, Frame(i));
                p.Joiner.Send(0, Frame(i));
                p.Step();
            }
            p.Run(3000);
            ExpectFrames(p.JoinerGot, 200, 40, "joiner");
            ExpectFrames(p.HostGot, 200, 40, "host");
            Equal(200, p.RelayToHost.Count, "joiner's relay frames");
            Equal(200, p.RelayToJoiner.Count, "host's relay frames");
            Equal(0, rtc.Created, "connections");
        });
        Test("compatibility: without the library both number, announce no direct path and never attempt one", () =>
        {
            var p = new Pair(Opts(), Opts(), null, null);
            p.Host.OfferCaps(Pair.JoinerId);
            p.Run(1000);
            Check(p.Host.Link(Pair.JoinerId).Numbering && p.Joiner.Link(0).Numbering, "no numbering");
            Equal((byte)0, p.Host.Direct(Pair.JoinerId).PeerFlags, "joiner announced direct");
            for (var i = 0; i < 100; i++)
            {
                p.Host.Send(Pair.JoinerId, Frame(i));
                p.Joiner.Send(0, Frame(i));
                p.Step();
            }
            p.Run(120000);
            ExpectFrames(p.JoinerGot, 100, 40, "joiner");
            ExpectFrames(p.HostGot, 100, 40, "host");
            Equal(0, p.Host.Direct(Pair.JoinerId).AttemptsStarted, "attempts");
        });
    }

    private static Pair Connected(FakeRtc rtc, DirectOptions host = null, DirectOptions joiner = null)
    {
        var p = new Pair(host ?? Opts(), joiner ?? Opts(), rtc, rtc);
        p.Host.OfferCaps(Pair.JoinerId);
        Check(p.RunUntil(() => p.Host.SendsDirect(Pair.JoinerId) && p.Joiner.SendsDirect(0), 5000), "direct never came up: " + p.Host.Describe());
        return p;
    }

    private static void Negotiation()
    {
        Test("negotiation: CAPS, offer, answer, PROBE round trip, both sides direct", () =>
        {
            var rtc = new FakeRtc();
            var p = Connected(rtc);
            var h = p.Host.Direct(Pair.JoinerId);
            Equal(1, h.AttemptsStarted, "attempts");
            Equal((ushort)1, p.Joiner.Direct(0).Attempt, "joiner's attempt");
            Equal(2, rtc.Live, "live connections");
            for (var i = 0; i < 300; i++)
            {
                p.Host.Send(Pair.JoinerId, Frame(i, 3000));
                p.Joiner.Send(0, Frame(i, 3000));
                p.Step();
            }
            p.Run(2000);
            ExpectFrames(p.JoinerGot, 300, 3000, "joiner");
            ExpectFrames(p.HostGot, 300, 3000, "host");
            Check(p.Host.Link(Pair.JoinerId).Stats.DirectDataFrames >= 300, "host's data not on the direct path");
            Check(p.Joiner.Link(0).Stats.DirectDataReceived >= 300, "joiner received no direct data");
            Check(p.HostBad.Count == 0 && p.JoinerBad.Count == 0, "bad frames: " + string.Join(", ", p.HostBad.Concat(p.JoinerBad)));
        });
        Test("negotiation: the joiner never offers; offers go one way", () =>
        {
            var rtc = new FakeRtc();
            var p = Connected(rtc);
            Check(p.RelayToHost.All(f => f[0] != DirectWire.KindOffer), "the joiner offered");
            Check(p.RelayToJoiner.All(f => f[0] != DirectWire.KindAnswer), "the host answered");
        });
    }

    private static void Switching()
    {
        Test("switching: closed, swallowed one way and both ways, retried; every frame once, in order", () =>
        {
            var rtc = new FakeRtc();
            var host = Opts();
            host.RetryWaitsMs = new[] { 2000 };
            host.MaxAttempts = 1000;
            var joiner = Opts();
            joiner.OfferMinGapMs = 1000;
            joiner.MaxOffers = 1000;
            var p = Connected(rtc, host, joiner);
            var n = 0;
            var rng = new Random(7);
            var actions = new[] { "close", "blackhole-out", "blackhole-in", "blackhole-both", "joiner-close" };
            for (var round = 0; round < 25; round++)
            {
                var action = actions[round % actions.Length];
                var attempt = p.Host.Direct(Pair.JoinerId).Attempt;
                var target = action.StartsWith("joiner") ? p.Joiner : p.Host;
                var peer = target == p.Host ? Pair.JoinerId : 0;
                string error;
                if (action.EndsWith("close")) target.Control(peer, "close", null, 0, out error);
                else target.Control(peer, "blackhole", action.Substring("blackhole-".Length), 0, out error);
                Check(error == null, action + ": " + error);
                // Traffic until a new attempt carries both directions again (the old one died first).
                var back = false;
                for (var t = 0; t < 2000 && !back; t++)
                {
                    var size = rng.Next(1, 6) == 1 ? 60000 : rng.Next(10, 400);
                    p.Host.Send(Pair.JoinerId, Frame(n, size));
                    p.Joiner.Send(0, Frame(n, size));
                    n++;
                    p.Step();
                    back = p.Host.Direct(Pair.JoinerId).Attempt > attempt && p.Host.SendsDirect(Pair.JoinerId) && p.Joiner.SendsDirect(0);
                }
                Check(back, "direct did not come back after " + action + ": " + p.Host.Describe());
            }
            p.Run(10000);
            var sizes = new List<int>();
            Equal(n, p.JoinerGot.Count, "joiner frames");
            Equal(n, p.HostGot.Count, "host frames");
            for (var i = 0; i < n; i++)
            {
                Check(BitConverter.ToInt32(p.JoinerGot[i], 1) == i, "joiner order at " + i);
                Check(BitConverter.ToInt32(p.HostGot[i], 1) == i, "host order at " + i);
            }
            var hs = p.Host.Link(Pair.JoinerId).Stats;
            var js = p.Joiner.Link(0).Stats;
            Check(hs.SwitchesToDirect >= 20 && hs.SwitchesToRelay >= 20, "host switches " + hs.SwitchesToDirect + "/" + hs.SwitchesToRelay);
            Check(js.SwitchesToDirect >= 20 && js.SwitchesToRelay >= 20, "joiner switches " + js.SwitchesToDirect + "/" + js.SwitchesToRelay);
            Check(hs.DirectDataFrames > 0 && js.DirectDataFrames > 0, "nothing went directly");
            Check(p.Ended.Count == 0, "a link ended: " + string.Join(", ", p.Ended));
            Check(rtc.Live <= 2, "connections leak: " + rtc.Live);
        });
        Test("switching: an attempt that never opens ends after 15 s and the next one waits", () =>
        {
            var rtc = new FakeRtc { NeverOpen = true };
            var p = new Pair(Opts(), Opts(), rtc, rtc);
            p.Host.OfferCaps(Pair.JoinerId);
            p.Run(14000);
            Equal(1, p.Host.Direct(Pair.JoinerId).AttemptsStarted, "attempts before the timeout");
            p.Run(2000);
            Equal(DirectState.Dead, p.Host.Link(Pair.JoinerId).DirectState, "state");
            Equal("open_timeout", p.Host.Link(Pair.JoinerId).DirectEndReason, "reason");
            Equal(0, rtc.Live, "connections left");
            p.Run(25000);
            Equal(1, p.Host.Direct(Pair.JoinerId).AttemptsStarted, "retried before 30 s");
            p.Run(8000);
            Equal(2, p.Host.Direct(Pair.JoinerId).AttemptsStarted, "no retry after 30 s");
            // Two in a row never opened: the next one only after 10 minutes.
            p.Run(60000);
            Equal(2, p.Host.Direct(Pair.JoinerId).AttemptsStarted, "retried within 10 minutes after two failures");
        });
        Test("switching: a direct path closed under a burst; the rest goes on the relay inside its window", () =>
        {
            var rtc = new FakeRtc();
            var p = Connected(rtc);
            var done = p.Host.Control(-1, "close_on_burst", null, 100000, out var error);
            Check(done != null, "close_on_burst: " + error);
            for (var i = 0; i < 40; i++) p.Host.Send(Pair.JoinerId, Frame(i, 60000));
            p.Run(20000);
            ExpectFrames(p.JoinerGot, 40, 60000, "joiner");
            var direct = p.Host.Direct(Pair.JoinerId);
            Check(direct.BurstClosedAt >= 0 && direct.BurstClosedUnacked >= 100000, "not closed under the burst: " + direct.BurstClosedUnacked);
            var s = p.Host.Link(Pair.JoinerId).Stats;
            Check(s.DirectDeaths >= 1, "no direct death");
            Check(s.MaxRelayInflightBytes <= LinkConfig.ForHost().RelayWindowBytes + 65536,
                  "relay in flight " + s.MaxRelayInflightBytes + " beyond the window");
            Check(p.Ended.Count == 0, "a link ended: " + string.Join(", ", p.Ended));
        });
        Test("switching: the peer leaving frees the connections", () =>
        {
            var rtc = new FakeRtc();
            var p = Connected(rtc);
            p.Host.RemovePeer(Pair.JoinerId);
            p.Joiner.Shutdown(false);
            p.Run(500);
            Equal(0, rtc.Live, "connections left");
        });
    }

    // ---- a hostile peer on the new frame kinds --------------------------------------------------

    private static void Hostile()
    {
        Test("hostile: malformed and misdirected signalling are framing errors", () =>
        {
            var rtc = new FakeRtc();
            var p = new Pair(Opts(), Opts(), rtc, rtc);
            Check(p.Host.OnSignal(Pair.JoinerId, DirectWire.Caps(1)) != null, "CAPS before the host's accepted");
            p.Host.OfferCaps(Pair.JoinerId);
            p.Run(500);
            Check(p.Host.OnSignal(Pair.JoinerId, new byte[] { 0x20, 1 }) != null, "short CAPS accepted");
            Check(p.Host.OnSignal(Pair.JoinerId, DirectWire.Description(DirectWire.KindOffer, 9, Head + App)) != null, "an offer to the host accepted");
            Check(p.Joiner.OnSignal(0, DirectWire.Description(DirectWire.KindAnswer, 9, Head + App)) != null, "an answer to the joiner accepted");
            var big = DirectWire.Description(DirectWire.KindOffer, 9, Head + App + new string('x', 17000));
            Check(p.Joiner.OnSignal(0, big) != null, "an oversized offer accepted");
            Check(p.Joiner.OnSignal(0, new byte[] { 0x2B, 1 }) != null, "a short END accepted");
            Check(p.Joiner.OnSignal(0, new byte[] { 0x2A, 1, 2, 3 }) == null, "a reserved kind is not ignored");
            Check(p.Joiner.OnSignal(5, DirectWire.Caps(1)) == null, "a joiner took signals from another peer");
        });
        Test("hostile: offers past the rate and count limits, and bad descriptions, are refused with RTC_END", () =>
        {
            var rtc = new FakeRtc();
            var p = new Pair(Opts(), Opts(), rtc, rtc);
            p.Host.OfferCaps(Pair.JoinerId);
            p.Run(1000);
            var joiner = p.Joiner.Direct(0);
            var refusedBefore = joiner.OffersRefused;
            // Fake offers from the "host" in quick succession (the real host's first attempt is attempt 1).
            for (ushort a = 100; a < 105; a++) p.Joiner.OnSignal(0, DirectWire.Description(DirectWire.KindOffer, a, rtc.MakeSdp(999)));
            Check(joiner.OffersRefused - refusedBefore >= 4, "rate limit: refused " + (joiner.OffersRefused - refusedBefore));
            p.Run(11000);
            p.Joiner.OnSignal(0, DirectWire.Description(DirectWire.KindOffer, 200, Head + "m=audio 9 RTP 0\r\na=fingerprint:sha-256 AB\r\n"));
            Check(joiner.LastError.Contains("offer refused"), "audio offer taken: " + joiner.LastError);
            Check(p.RelayToHost.Any(f => f[0] == DirectWire.KindEnd && f[3] == DirectWire.EndLimit), "no RTC_END limit");
            // Ten offers per session at most.
            var opts = Opts();
            opts.OfferMinGapMs = 0;
            var q = new Pair(Opts(), opts, rtc, rtc);
            q.Host.OfferCaps(Pair.JoinerId);
            q.Run(500);
            for (ushort a = 50; a < 70; a++) q.Joiner.OnSignal(0, DirectWire.Description(DirectWire.KindOffer, a, rtc.MakeSdp(999)));
            Check(q.Joiner.Direct(0).OffersTaken <= 10, "offers taken " + q.Joiner.Direct(0).OffersTaken);
            Check(q.Joiner.Direct(0).OffersRefused >= 10, "offers refused " + q.Joiner.Direct(0).OffersRefused);
        });
        Test("hostile: retry-please floods are heard once per 30 s; stale answers ignored", () =>
        {
            var rtc = new FakeRtc();
            var host = Opts();
            host.RetryWaitsMs = new[] { 600000 };
            var p = Connected(rtc, host);
            var h = p.Host.Direct(Pair.JoinerId);
            p.Host.Control(Pair.JoinerId, "close", null, 0, out _);
            p.Run(1000);
            var started = h.AttemptsStarted;
            for (var i = 0; i < 50; i++) p.Host.OnSignal(Pair.JoinerId, DirectWire.End(0, DirectWire.EndRetry));
            p.Run(1000);
            Equal(started + 1, h.AttemptsStarted, "attempts after a flood of retry requests");
            var ignored = h.SignalsIgnored;
            p.Host.OnSignal(Pair.JoinerId, DirectWire.Description(DirectWire.KindAnswer, 999, rtc.MakeSdp(1)));
            Equal(ignored + 1, h.SignalsIgnored, "a stale answer not ignored");
        });
        Test("hostile: frames of kinds the link and the game do not know never reach the game as numbered", () =>
        {
            var rtc = new FakeRtc();
            var p = Connected(rtc);
            // An LDATA carrying a signalling kind is delivered as data, not taken as signalling: harmless
            // for the session, which only reads 0x01-0x18. (The link checks the rest: tests/unit/links.)
            p.Run(100);
            Check(p.HostBad.Count == 0, "bad frames");
        });
    }

    private static void Settings()
    {
        Test("setting: switching it off on the joiner ends the direct path and stops the attempts", () =>
        {
            var rtc = new FakeRtc();
            var host = Opts();
            host.RetryWaitsMs = new[] { 1000 };
            var p = Connected(rtc, host);
            p.Joiner.SetAllowDirect(false, null);
            Check(p.RunUntil(() => !p.Host.SendsDirect(Pair.JoinerId) && !p.Joiner.SendsDirect(0), 6000), "still direct");
            var started = p.Host.Direct(Pair.JoinerId).AttemptsStarted;
            p.Run(10000);
            Equal(started, p.Host.Direct(Pair.JoinerId).AttemptsStarted, "attempts after the joiner said no");
            Equal(0, rtc.Live, "connections left");
            p.Joiner.SetAllowDirect(true, null);
            Check(p.RunUntil(() => p.Host.SendsDirect(Pair.JoinerId) && p.Joiner.SendsDirect(0), 8000), "not direct again after switching it on");
        });
        Test("setting: switching it off on the host stops it as well", () =>
        {
            var rtc = new FakeRtc();
            var p = Connected(rtc);
            p.Host.SetAllowDirect(false, null);
            Check(p.RunUntil(() => !p.Host.SendsDirect(Pair.JoinerId) && !p.Joiner.SendsDirect(0), 6000), "still direct");
            p.Run(70000);
            Equal(0, rtc.Live, "connections left");
        });
    }

    // ---- the real library ---------------------------------------------------------------------

    private static void Native(bool required)
    {
        Test("native: two sessions over the real library on loopback: direct, 8 MiB, close, retry", () =>
        {
            if (!NativeRtcFactory.TryLoad())
            {
                if (required) throw new Exception("library: " + NativeRtcFactory.LoadError);
                throw new SkipException("the native library is not built (python -m k2c rtc build): " + NativeRtcFactory.LoadError);
            }
            var clock = Stopwatch.StartNew();
            var rtc = new NativeRtcFactory();
            var host = Opts();
            host.RetryWaitsMs = new[] { 500 };
            var joiner = Opts();
            joiner.OfferMinGapMs = 0;
            var p = new Pair(host, joiner, rtc, rtc, () => clock.ElapsedMilliseconds) { RelayDelayMs = 5 };
            void Step()
            {
                Thread.Sleep(2);
                p.Step(2);
            }
            bool Until(Func<bool> condition, int ms)
            {
                var end = clock.ElapsedMilliseconds + ms;
                while (clock.ElapsedMilliseconds < end)
                {
                    if (condition()) return true;
                    Step();
                }
                return condition();
            }
            p.Host.OfferCaps(Pair.JoinerId);
            Check(Until(() => p.Host.SendsDirect(Pair.JoinerId) && p.Joiner.SendsDirect(0), 15000), "not direct: " + p.Host.Describe());
            var pair = p.Host.Direct(Pair.JoinerId).LastPair;
            Check(pair.Contains("127.0.0.1"), "selected pair " + pair);
            var n = 0;
            for (var round = 0; round < 3; round++)
            {
                for (var i = 0; i < 64; i++, n++)
                {
                    p.Host.Send(Pair.JoinerId, Frame(n, 65531));
                    p.Joiner.Send(0, Frame(n, 65531));
                    Step();
                }
                if (round == 0) p.Host.Control(Pair.JoinerId, "close", null, 0, out _);
                if (round == 1) p.Joiner.Control(0, "blackhole", "both", 0, out _);
                Check(Until(() => p.JoinerGot.Count == n && p.HostGot.Count == n, 30000), $"round {round}: {p.JoinerGot.Count}/{p.HostGot.Count} of {n}");
                Check(Until(() => p.Host.SendsDirect(Pair.JoinerId) && p.Joiner.SendsDirect(0), 30000), $"round {round}: not direct again: " + p.Host.Describe());
            }
            for (var i = 0; i < n; i++)
            {
                Check(p.JoinerGot[i].SequenceEqual(Frame(i, 65531)), "joiner frame " + i);
                Check(p.HostGot[i].SequenceEqual(Frame(i, 65531)), "host frame " + i);
            }
            var hs = p.Host.Link(Pair.JoinerId).Stats;
            Check(hs.SwitchesToDirect >= 3 && hs.SwitchesToRelay >= 2, $"switches {hs.SwitchesToDirect}/{hs.SwitchesToRelay}");
            Check(hs.DirectDataBytes > 4 * 1024 * 1024, "direct bytes " + hs.DirectDataBytes);
            Console.WriteLine($"  native: {n} frames of 64 KiB each way, switches {hs.SwitchesToDirect}/{hs.SwitchesToRelay}, " +
                              $"direct {hs.DirectDataBytes} B, relay {hs.RelayWireBytes} B, open {p.Host.Direct(Pair.JoinerId).LastOpenMs} ms, pair {pair}");
            p.Host.Shutdown(true);
            p.Joiner.Shutdown(false);
        });
        Test("native: server-reflexive candidates only (K2C_DIRECT_SRFLX_ONLY): no host candidate goes out and the path opens", () =>
        {
            if (!NativeRtcFactory.TryLoad())
            {
                if (required) throw new Exception("library: " + NativeRtcFactory.LoadError);
                throw new SkipException("the native library is not built (python -m k2c rtc build): " + NativeRtcFactory.LoadError);
            }
            using var stun = new StunServer();
            var clock = Stopwatch.StartNew();
            var rtc = new NativeRtcFactory();
            DirectOptions Side()
            {
                var o = Opts();
                o.Stun = "stun:127.0.0.1:" + stun.Port;
                o.OfferHost = false;
                return o;
            }
            var p = new Pair(Side(), Side(), rtc, rtc, () => clock.ElapsedMilliseconds) { RelayDelayMs = 5 };
            p.Host.OfferCaps(Pair.JoinerId);
            var end = clock.ElapsedMilliseconds + 20000;
            while (clock.ElapsedMilliseconds < end && !(p.Host.SendsDirect(Pair.JoinerId) && p.Joiner.SendsDirect(0)))
            {
                Thread.Sleep(2);
                p.Step(2);
            }
            Check(p.Host.SendsDirect(Pair.JoinerId) && p.Joiner.SendsDirect(0), "not direct: " + p.Host.Describe());
            var descriptions = 0;
            foreach (var frame in p.RelayToJoiner.Concat(p.RelayToHost))
            {
                if (frame[0] != DirectWire.KindOffer && frame[0] != DirectWire.KindAnswer) continue;
                Check(DirectWire.ReadDescription(frame, 0, frame.Length, out _, out var sdp, out _), "unreadable description");
                descriptions++;
                var candidates = sdp.Split(new[] { "\r\n" }, StringSplitOptions.RemoveEmptyEntries).Where(l => l.StartsWith("a=candidate:")).ToList();
                Check(candidates.Count >= 1, "no candidate: " + sdp);
                Check(candidates.All(l => l.Contains(" typ srflx raddr 0.0.0.0 rport 0")), "not server-reflexive only: " + sdp);
                Check(sdp.Contains("\r\nc=IN IP4 0.0.0.0\r\n") && sdp.Contains("\r\nm=application 9 "), "c=/m= name a host address: " + sdp);
            }
            Equal(2, descriptions, "offer and answer");
            Check(stun.Answered >= 2, "STUN answered " + stun.Answered);
            Check(p.Host.Describe().Contains("\"withheld_why\":\"host_off:1\"") && p.Joiner.Describe().Contains("\"withheld_why\":\"host_off:1\""),
                  "counters: " + p.Host.Describe());
            Console.WriteLine($"  native srflx-only: open {p.Host.Direct(Pair.JoinerId).LastOpenMs} ms, pair {p.Host.Direct(Pair.JoinerId).LastPair}, STUN answers {stun.Answered}");
            p.Host.Shutdown(true);
            p.Joiner.Shutdown(false);
        });
        Test("native: this machine's description from every interface offers no address of a withheld range", () =>
        {
            if (!NativeRtcFactory.TryLoad())
            {
                if (required) throw new Exception("library: " + NativeRtcFactory.LoadError);
                throw new SkipException("the native library is not built (python -m k2c rtc build): " + NativeRtcFactory.LoadError);
            }
            var channel = new NativeRtcFactory().Create("", null, out var error);
            Check(channel != null, "create: " + error);
            var path = new DirectPath(channel, 1, true, 0);
            Equal(RtcNative.Ok, path.Offer(), "offer");
            var clock = Stopwatch.StartNew();
            while (path.LocalDescription == null && clock.ElapsedMilliseconds < 8000)
            {
                Thread.Sleep(10);
                if (clock.ElapsedMilliseconds > 5000) path.FlushDescription();
                path.Poll(clock.ElapsedMilliseconds);
            }
            var raw = path.LocalDescription;
            path.Close();
            Check(raw != null, "no description");
            var output = OwnCandidates.Filter(raw, false, true, out var report);
            var gathered = raw.Split('\n').Count(l => l.StartsWith("a=candidate:"));
            Equal(gathered, report.Offered + report.Withheld, "gathered");
            // Checked here without OwnCandidates' own classification.
            foreach (var line in output.Split(new[] { "\r\n" }, StringSplitOptions.RemoveEmptyEntries))
            {
                string address = null;
                if (line.StartsWith("a=candidate:")) address = line.Split(' ')[4];
                else if (line.StartsWith("c=IN ")) address = line.Split(' ')[2];
                if (address == null || !System.Net.IPAddress.TryParse(address, out var ip)) continue;
                var b = ip.GetAddressBytes();
                var bad = ip.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork
                    ? b[0] == 127 || (b[0] == 169 && b[1] == 254) || (b[0] == 100 && b[1] >= 64 && b[1] <= 127)
                    : System.Net.IPAddress.IsLoopback(ip) || ip.IsIPv6LinkLocal || (b[0] & 0xFE) == 0xFC;
                Check(!bad, "a withheld range offered (" + line.Substring(0, Math.Min(line.Length, 12)) + "...)");
            }
            // No address in the output: only the numbers, so a log never holds this machine's addresses.
            Console.WriteLine($"  native own description: {gathered} gathered, {report.Offered} offered, {report.Withheld} withheld ({report.WithheldWhy}), {report.Rewritten} lines rewritten");
        });
    }
}
