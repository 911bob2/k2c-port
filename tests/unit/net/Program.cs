// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Tests of port/mod/K2C.Mod/Net/{RelayProtocol,Framing,WatchRules,RelayClient}.cs without Unity or the game.
//   K2C.Net.Tests unit            pure logic, and the browser transport on a fake socket (PolledTests.cs)
//   K2C.Net.Tests live <ws-url>   RelayClient against a running relay (k2c/relaydev.py)
// Prints one line per test ("ok <name>" / "FAIL <name>: why") and a summary; exit code 1 on failure.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using K2C.Mod.Cheats;
using K2C.Mod.Net;

internal static partial class Program
{
    private static int _passed, _failed;

    private static int Main(string[] args)
    {
        var mode = args.Length > 0 ? args[0] : "unit";
        if (mode == "unit")
        {
            Unit();
            PolledUnit();
        }
        else if (mode == "live" && args.Length > 1) Live(args[1]);
        else if (mode == "hostile" && args.Length > 4) return Hostile(args[1], args[2], args[3], args[4]);
        else
        {
            Console.WriteLine("usage: K2C.Net.Tests unit | live <ws-url> | hostile <ws-url> <code> <net> <scenario>");
            return 2;
        }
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

    private static void Throws<TException>(Action body, string what) where TException : Exception
    {
        try
        {
            body();
        }
        catch (TException)
        {
            return;
        }
        throw new Exception(what + ": no " + typeof(TException).Name);
    }

    // ---- pure logic ------------------------------------------------------------------------------

    private static void Unit()
    {
        CheatUnit();
        ContinuityUnit();
        VersionUnit();
        NamesUnit();
        Test("code normalisation", () =>
        {
            Equal("K7MP3Q", RelayProtocol.NormalizeCode("k7m-p3q"), "dash and case");
            Equal("K7MP3Q", RelayProtocol.NormalizeCode(" K7M P3Q\t"), "spaces and tabs");
            Equal("", RelayProtocol.NormalizeCode(null), "null");
            Check(RelayProtocol.IsWellFormedCode("K7MP3Q"), "valid code");
            Check(!RelayProtocol.IsWellFormedCode("K7MP3"), "too short");
            Check(!RelayProtocol.IsWellFormedCode("K7MP3QQ"), "too long");
            Check(!RelayProtocol.IsWellFormedCode("K7MP0Q"), "0 is not in the alphabet");
            Check(!RelayProtocol.IsWellFormedCode("K7MPIQ"), "I is not in the alphabet");
            foreach (var letter in "BSZGOILU")
                Check(RelayProtocol.CodeAlphabet.IndexOf(letter) < 0, letter + " is never in a code");
            Equal("K8M52Q", RelayProtocol.NormalizeCode("kbm-szq"), "B, S and Z are read as 8, 5 and 2");
            Equal("666666", RelayProtocol.NormalizeCode("G6g6G6"), "G is read as 6");
            Check(RelayProtocol.IsWellFormedCode(RelayProtocol.NormalizeCode("ZZZZZZ")), "a misread code is still a code");
            Check(!RelayProtocol.IsWellFormedCode(RelayProtocol.NormalizeCode("K7MPOQ")), "O stands for nothing");
            Check(!RelayProtocol.IsWellFormedCode("k7mp3q"), "not normalised");
            Equal("K7M-P3Q", RelayProtocol.DisplayCode("k7mp3q"), "display");
        });

        Test("compatibility tag", () =>
        {
            Equal("2.5.0/p9/m1", RelayProtocol.NetTag("2.5.0", 9, 1), "plain");
            Equal("2.5.0b/p9/m1", RelayProtocol.NetTag("2.5.0 b", 9, 1), "spaces dropped");
            Equal("unknown/p9/m1", RelayProtocol.NetTag("", 9, 1), "empty version");
            var tag = RelayProtocol.NetTag(new string('9', 40), 9, 1);
            Check(tag.Length <= 32 && tag.EndsWith("/p9/m1"), "long version truncated: " + tag);
            Check(tag.All(c => c >= 0x20 && c <= 0x7E), "printable");
        });

        Test("error mapping", () =>
        {
            Equal("room_not_found", RelayProtocol.MapRelayError("room_not_found"), "relay code kept");
            Equal("protocol_error", RelayProtocol.MapRelayError("something_new"), "unknown code");
            Equal("room_full", RelayProtocol.MapClose(4000, "room_full"), "4000 + reason");
            Equal("host_left", RelayProtocol.MapClose(4001, "host_left"), "4001");
            Equal("idle_timeout", RelayProtocol.MapClose(4001, "idle_timeout"), "4001 idle");
            Equal("payload_too_large", RelayProtocol.MapClose(1009, ""), "1009");
            Equal("shutdown", RelayProtocol.MapClose(1001, "shutdown"), "1001");
            Equal("connection_lost", RelayProtocol.MapClose(1006, null), "1006");
            Equal(429, RelayProtocol.FindHttpStatus("The server returned status code '429' when status code '101' was expected."), "429");
            Equal(0, RelayProtocol.FindHttpStatus("No connection could be made"), "none");
            Equal("rate_limited", RelayProtocol.MapHttpStatus(429), "http 429");
            Equal("server_busy", RelayProtocol.MapHttpStatus(503), "http 503");
        });

        Test("control frame JSON", () =>
        {
            var joined = RelayProtocol.ParseObject("{\"op\":\"joined\",\"peer\":2,\"host\":0,\"peers\":[0,1,2]}");
            Equal("joined", RelayProtocol.GetString(joined, "op"), "op");
            Equal(2.0, RelayProtocol.GetNumber(joined, "peer", -1), "peer");
            Equal(3, ((List<object>)joined["peers"]).Count, "peers");
            var error = RelayProtocol.ParseObject(" {\"op\" : \"error\", \"code\":\"room_full\", \"message\":\"a \\\"quoted\\\" \\u00e9\", \"x\":{\"y\":1}} ");
            Equal("a \"quoted\" \u00e9", RelayProtocol.GetString(error, "message"), "escapes");
            Check(error.ContainsKey("x") && error["x"] == null, "nested object skipped");
            var pong = RelayProtocol.ParseObject("{\"op\":\"pong\",\"t\":12345.5}");
            Equal(12345.5, RelayProtocol.GetNumber(pong, "t", 0), "t");
            Check(RelayProtocol.GetBool(RelayProtocol.ParseObject("{\"locked\":true}"), "locked", false), "bool");
            // The deployment's STUN servers (hosted/joined "ice", PROTOCOL.md 3.1).
            var hosted = RelayProtocol.ParseObject("{\"op\":\"hosted\",\"code\":\"K7MP3Q\",\"ice\":{\"stun\":[\"stun:stun.example.org:3478\",\"stun:192.0.2.7\"]}}");
            var stun = RelayProtocol.GetStun(hosted);
            Check(stun != null && stun.Length == 2 && stun[0] == "stun:stun.example.org:3478" && stun[1] == "stun:192.0.2.7", "stun list read");
            Check(RelayProtocol.GetStun(RelayProtocol.ParseObject("{\"op\":\"hosted\",\"code\":\"K7MP3Q\"}")) == null, "no ice, no stun");
            Check(RelayProtocol.GetStun(RelayProtocol.ParseObject("{\"op\":\"joined\",\"ice\":{\"stun\":[]}}")) == null, "empty list");
            var odd = RelayProtocol.GetStun(RelayProtocol.ParseObject(
                "{\"ice\":{\"stun\":[\"turn:a.example\",\"stun:\",\"stun:a b\",\"stun:h:0\",\"stun:h:65536\",\"stun:1.2.3.256\",3,\"stun:ok.example\",\"stun:b.example\",\"stun:c.example\"]}}"));
            Check(odd != null && odd.Length == 2 && odd[0] == "stun:ok.example" && odd[1] == "stun:b.example", "bad entries dropped, at most two kept");
            Check(RelayProtocol.ParseObject("{\"x\":{\"ice\":{\"stun\":[\"stun:a.example\"]}}}")["x"] == null, "only the top level's ice is kept");
            Check(RelayProtocol.ParseObject("not json") == null, "garbage");
            Check(RelayProtocol.ParseObject("{\"op\":") == null, "truncated");
            Check(RelayProtocol.ParseObject("[1,2]") == null, "array is not an object");
            var host = RelayProtocol.ParseObject(RelayProtocol.HostFrame("2.5.0/p9/m1", 2));
            Equal("host", RelayProtocol.GetString(host, "op"), "host frame op");
            Equal(2.0, RelayProtocol.GetNumber(host, "max_peers", 0), "host frame max_peers");
            var join = RelayProtocol.ParseObject(RelayProtocol.JoinFrame("n\"et", "K7MP3Q"));
            Equal("n\"et", RelayProtocol.GetString(join, "net"), "join frame escaping");
        });

        Test("split sizes at the boundary", () =>
        {
            foreach (var size in new[] { 0, 1, 2, 65534, 65535 })
            {
                var frames = Framing.Split(new byte[size], 0, size);
                Equal(1, frames.Count, "one frame for " + size);
                Equal(size + 1, frames[0].Length, "frame length for " + size);
                Equal(Framing.KindData, frames[0][0], "kind for " + size);
            }
            var big = Framing.Split(new byte[65536], 0, 65536);
            Equal(2, big.Count, "65536 bytes need two frames");
            Check(big.All(f => f.Length <= RelayProtocol.MaxPayload), "frames within the relay limit");
        });

        Test("split and reassemble round trip", () =>
        {
            var random = new Random(1234);
            foreach (var size in new[] { 0, 2, 100, 65535, 65536, 65537, 131072, 200000, 512018, 1048576 })
            {
                foreach (var limit in new[] { 16, 1000, 65536 })
                {
                    if (size > 300000 && limit < 1000) continue;
                    var packet = new byte[size + 7];
                    random.NextBytes(packet);
                    var frames = Framing.Split(packet, 7, size, limit);
                    Check(frames.All(f => f.Length <= limit), $"frame over {limit} for {size}");
                    var reassembler = new Reassembler();
                    byte[] result = null;
                    int offset = 0, length = 0, completions = 0;
                    for (var i = 0; i < frames.Count; i++)
                    {
                        if (reassembler.Feed(frames[i], 0, frames[i].Length, out var p, out var o, out var l))
                        {
                            completions++;
                            result = p;
                            offset = o;
                            length = l;
                            Equal(frames.Count - 1, i, "completes on the last frame");
                        }
                    }
                    Equal(1, completions, "one packet");
                    Equal(size, length, "length");
                    for (var i = 0; i < size; i++)
                        if (result[offset + i] != packet[7 + i]) throw new Exception($"byte {i} differs ({size}/{limit})");
                    Check(!reassembler.Pending, "nothing pending");
                }
            }
        });

        Test("reassembly of a sequence of mixed packets", () =>
        {
            var random = new Random(99);
            var sent = new List<byte[]>();
            var frames = new List<byte[]>();
            for (var n = 0; n < 50; n++)
            {
                var packet = new byte[random.Next(2) == 0 ? random.Next(0, 300) : random.Next(60000, 140000)];
                random.NextBytes(packet);
                sent.Add(packet);
                frames.AddRange(Framing.Split(packet, 0, packet.Length));
            }
            var reassembler = new Reassembler();
            var received = new List<byte[]>();
            foreach (var frame in frames)
                if (reassembler.Feed(frame, 0, frame.Length, out var p, out var o, out var l))
                    received.Add(p.Skip(o).Take(l).ToArray());
            Equal(sent.Count, received.Count, "packet count");
            for (var i = 0; i < sent.Count; i++) Check(sent[i].SequenceEqual(received[i]), "packet " + i);
        });

        Test("framing violations", () =>
        {
            var reassembler = new Reassembler();
            Throws<FormatException>(() => reassembler.Feed(new byte[] { Framing.KindFragMore, 1 }, 0, 2, out _, out _, out _), "continuation first");
            var frames = Framing.Split(new byte[100000], 0, 100000);
            reassembler.Feed(frames[0], 0, frames[0].Length, out _, out _, out _);
            Check(reassembler.Pending, "pending after first fragment");
            Throws<FormatException>(() => reassembler.Feed(new byte[] { Framing.KindData, 1, 2 }, 0, 3, out _, out _, out _), "whole packet inside");
            Check(!reassembler.Pending, "reset after violation");
            var bad = new byte[10];
            bad[0] = Framing.KindFragFirst;
            Framing.WriteU32(bad, 1, 3); // total smaller than the data in the first piece
            Throws<FormatException>(() => reassembler.Feed(bad, 0, bad.Length, out _, out _, out _), "bad total");
            Throws<FormatException>(() => reassembler.Feed(new byte[] { 0x7F }, 0, 1, out _, out _, out _), "unknown kind");
            Throws<FormatException>(() => reassembler.Feed(new byte[1], 0, 0, out _, out _, out _), "empty");
        });

        Test("hello and sample frames", () =>
        {
            var hello = Framing.Hello(1, "Zoë");
            Check(Framing.ReadHello(hello, 0, hello.Length, out var version, out var name), "read hello");
            Equal(1, version, "version");
            Equal("Zoë", name, "name");
            var key = new Framing.SampleKey { Seq = 4000000000u, Day = 37, Night = true, HostTime = 1234.5f };
            var sample = Framing.Sample(key);
            Check(Framing.ReadSample(sample, 0, sample.Length, out var back), "read sample");
            Equal(key.Seq, back.Seq, "seq");
            Equal(key.Day, back.Day, "day");
            Equal(key.Night, back.Night, "night");
            Equal(key.HostTime, back.HostTime, "time");
            Check(!Framing.ReadSample(hello, 0, hello.Length, out _), "hello is not a sample");
            Equal(0u, back.PeerPoolOps, "no pool ops handled");
        });

        Test("sample with the client's pool ops", () =>
        {
            var key = new Framing.SampleKey { Seq = 9, Day = 2, HostTime = 1f, PeerPoolOps = 70000u };
            var sample = Framing.Sample(key);
            Equal(18, sample.Length, "size");
            Equal(Framing.SampleSize, sample.Length, "SampleSize");
            Check(Framing.ReadSample(sample, 0, sample.Length, out var back), "read");
            Equal(70000u, back.PeerPoolOps, "count");
            Equal(9u, back.Seq, "seq");
            // Every sample carries the count: a shorter frame (the 14-byte form without it) is refused.
            Check(!Framing.ReadSample(sample, 0, 14, out _), "14 bytes refused");
            Check(!Framing.ReadSample(sample, 0, Framing.SampleSize - 1, out _), "one byte short refused");

            var ledger = new PoolOpLedger();
            Equal(0, ledger.Pending(0).Count, "empty");
            ledger.Record(5, 1);   // #0 spawn in pool 5
            ledger.Record(5, -1);  // #1 despawn in pool 5
            ledger.Record(7, -1);  // #2 despawn in pool 7
            ledger.Record(-1, 0);  // #3 unknown pool
            ledger.Record(5, -1);  // #4
            var pending = ledger.Pending(1);
            Equal(-2, pending[5], "pool 5 after one handled");
            Equal(-1, pending[7], "pool 7");
            Equal(2, pending.Count, "unknown pool left out");
            pending = ledger.Pending(4);
            Equal(-1, pending[5], "only #4 left");
            Equal(1, pending.Count, "one pool");
            Equal(5u, ledger.Sent, "sent");
            Equal(0, ledger.Pending(5).Count, "all handled");
            Equal(0, ledger.Pending(9).Count, "host counted more");
            ledger.Record(5, 1);
            Equal(1, ledger.Pending(9)[5], "numbering continues after the host's count");
        });

        Test("watch control frames", () =>
        {
            var role = Framing.Small(Framing.KindRole, Framing.RoleWatch);
            Check(Framing.ReadSmall(role, 0, role.Length, Framing.KindRole, out var a, out var b), "read role");
            Equal(Framing.RoleWatch, a, "role");
            Equal((byte)0, b, "missing second byte");
            var end = Framing.Small(Framing.KindWatch, Framing.WatchEnd, Framing.EndPlayerLeft);
            Check(Framing.ReadSmall(end, 0, end.Length, Framing.KindWatch, out a, out b), "read watch");
            Equal(Framing.WatchEnd, a, "event");
            Equal(Framing.EndPlayerLeft, b, "reason");
            Check(!Framing.ReadSmall(end, 0, end.Length, Framing.KindRole, out _, out _), "kind checked");
            Check(!Framing.ReadSmall(new[] { Framing.KindRole }, 0, 1, Framing.KindRole, out _, out _), "too short");
            foreach (var kind in new[] { Framing.KindHello, Framing.KindRole, Framing.KindRoleReply, Framing.KindWatch, Framing.KindWatching })
                Check(Framing.IsControl(kind), "control kind " + kind);
            foreach (var kind in new[] { Framing.KindData, Framing.KindFragFirst, Framing.KindFragMore, Framing.KindSample, (byte)0x1A })
                Check(!Framing.IsControl(kind), "not control " + kind);
            Equal("player_left", Framing.EndError(Framing.EndPlayerLeft), "player left");
            Equal("land_changed", Framing.EndError(Framing.EndLandChanged), "land changed");
            Equal("host_left", Framing.EndError(Framing.EndHostStopped), "host stopped");
            Equal("watch_failed", Framing.EndError(Framing.EndFailed), "failed");
            Equal<string>(null, Framing.EndError(Framing.EndNone), "none");
        });

        Test("watch roles", () =>
        {
            Equal(Framing.AnswerPlayer, WatchRules.Decide(false, false, Framing.RolePlay), "empty room, play");
            Equal(Framing.AnswerPlayer, WatchRules.Decide(false, true, Framing.RolePlay), "watcher waiting, play");
            Equal(Framing.AnswerOfferWatch, WatchRules.Decide(true, false, Framing.RolePlay), "player there, play");
            Equal(Framing.AnswerFull, WatchRules.Decide(true, true, Framing.RolePlay), "both there, play");
            Equal(Framing.AnswerWatcher, WatchRules.Decide(false, false, Framing.RoleWatch), "empty room, watch");
            Equal(Framing.AnswerWatcher, WatchRules.Decide(true, false, Framing.RoleWatch), "player there, watch");
            Equal(Framing.AnswerFull, WatchRules.Decide(true, true, Framing.RoleWatch), "watcher there, watch");
            Equal(Framing.AnswerPlayer, WatchRules.Decide(false, false, 0), "unknown request is play");
            foreach (byte code in new byte[] { 22, 30, 31, 41, 45, 50, 60, 80, 81, 82, 83, 85, 110 })
                Check(!WatchRules.FansOut(code), "join/heartbeat code not copied: " + code);
            foreach (byte code in new byte[] { 43, 44, 51, 70, 87, 90, 100, 111, 112, 120, 130 })
                Check(WatchRules.FansOut(code), "live code copied: " + code);
            foreach (byte code in new byte[] { 70, 90, 100, 111, 112 }) Check(WatchRules.Forwards(code), "forwarded " + code);
            foreach (byte code in new byte[] { 30, 40, 42, 46, 61, 62, 84, 86, 130 }) Check(!WatchRules.Forwards(code), "not forwarded " + code);
            foreach (byte code in new byte[] { 30, 31, 40, 42, 46, 70, 84, 86 }) Check(WatchRules.WatcherMaySend(code), "watcher sends " + code);
            foreach (byte code in new byte[] { 61, 62, 90, 100, 111, 112, 130 }) Check(!WatchRules.WatcherMaySend(code), "watcher withholds " + code);
            Check(WatchRules.IsStaticRequest(1028) && WatchRules.IsStaticRequest(1056), "static requests");
            Check(!WatchRules.IsStaticRequest(1003) && !WatchRules.IsStaticRequest(1016), "other static calls");
        });

        Test("relay URL forms", () =>
        {
            // A bare host is encrypted; ws:// only when written out (local relays, the tests).
            Equal("wss://127.0.0.1:8080/v1/ws", RelayClient.ParseUrl("127.0.0.1:8080").ToString(), "bare host");
            Equal("wss://relay.example/v1/ws", RelayClient.ParseUrl("relay.example").ToString(), "bare name");
            Equal("ws://127.0.0.1:8080/v1/ws", RelayClient.ParseUrl("ws://127.0.0.1:8080").ToString(), "explicit ws");
            Equal("wss://relay.example/v1/ws", RelayClient.ParseUrl("https://relay.example").ToString(), "https");
            Equal("ws://h:1/custom", RelayClient.ParseUrl("ws://h:1/custom").ToString(), "path kept");
            Throws<ArgumentException>(() => RelayClient.ParseUrl(" "), "empty");
        });

        Test("relay addresses are logged without credentials", () =>
        {
            Equal("wss://relay.example/v1/ws", RelayClient.SafeUrl("wss://alice:s3cret@relay.example"), "user and password");
            Equal("ws://relay.example:81/v1/ws", RelayClient.SafeUrl("ws://token@relay.example:81"), "user only");
            Equal("wss://relay.example/v1/ws", RelayClient.SafeUrl("wss://relay.example"), "nothing to remove");
            Equal("wss://relay.example/v1/ws", new RelayClient("alice:s3cret@relay.example").Url, "client's own address");
            Check(!new RelayClient("wss://alice:s3cret@relay.example").Url.Contains("s3cret"), "no password in Url");
            Equal("", RelayClient.SafeUrl(""), "empty");
        });

        Test("JSON from the relay is bounded", () =>
        {
            // The parser recurses: deep nesting is refused instead of exhausting the stack.
            var depth = RelayProtocol.MaxJsonDepth;
            Check(RelayProtocol.ParseObject("{\"a\":" + new string('[', depth - 1) + new string(']', depth - 1) + "}") != null, "allowed depth");
            Check(RelayProtocol.ParseObject("{\"a\":" + new string('[', depth) + new string(']', depth) + "}") == null, "one level too deep");
            Check(RelayProtocol.ParseObject("{\"a\":" + new string('[', 65000) + "}") == null, "the reviewer's 65,000 brackets");
            Check(RelayProtocol.ParseObject("{\"a\":" + new string('[', 3000) + new string(']', 3000) + "}") == null, "deep but short");
            // Longer than a control frame may be (the receive loop refuses those before parsing).
            Check(RelayProtocol.ParseObject("{\"op\":\"pong\",\"pad\":\"" + new string('x', RelayProtocol.MaxTextFrame) + "\"}") == null, "too long");
            RelayProtocol.ParseObject("{\"op\":\"pong\",\"t\":1e999}"); // out of range: null or infinity, never an exception
            Equal("hosted", RelayProtocol.GetString(RelayProtocol.ParseObject("{\"op\":\"hosted\",\"x\":[[1],{\"y\":2}]}"), "op"), "normal frame");
        });

        Test("reassembly is bounded and grows as pieces arrive", () =>
        {
            var reassembler = new Reassembler();
            var first = new byte[10];
            first[0] = Framing.KindFragFirst;
            Framing.WriteU32(first, 1, (uint)Framing.MaxPacket + 1);
            Throws<FormatException>(() => reassembler.Feed(first, 0, first.Length, out _, out _, out _), "longer than MaxPacket");
            Equal(1, reassembler.Errors, "errors counted");
            Check(Framing.MaxPacket >= 512000 + 1024 && Framing.MaxPacket <= 4 * 1024 * 1024, "MaxPacket fits the game's largest message");
            // Announcing the maximum and sending little: no full-size reservation up front.
            Framing.WriteU32(first, 1, (uint)Framing.MaxPacket);
            var before = GC.GetAllocatedBytesForCurrentThread();
            reassembler.Feed(first, 0, first.Length, out _, out _, out _);
            var reserved = GC.GetAllocatedBytesForCurrentThread() - before;
            Check(reserved < Framing.MaxPacket / 4, "reserved " + reserved + " bytes for 5 received");
            Throws<FormatException>(() => reassembler.Feed(new byte[] { Framing.KindData, 1, 2 }, 0, 3, out _, out _, out _), "whole packet inside");
            Equal(2, reassembler.Errors, "second error");
            // A full-size packet still arrives intact through the growing buffer.
            var packet = new byte[Framing.MaxPacket];
            new Random(5).NextBytes(packet);
            var done = 0;
            foreach (var frame in Framing.Split(packet, 0, packet.Length))
                if (reassembler.Feed(frame, 0, frame.Length, out var p, out var o, out var l))
                {
                    done++;
                    Equal(packet.Length, l, "length");
                    Check(p.Skip(o).Take(l).SequenceEqual(packet), "content");
                }
            Equal(1, done, "one packet");
            Throws<ArgumentException>(() => Framing.Split(new byte[Framing.MaxPacket + 1], 0, Framing.MaxPacket + 1), "sender refuses too");
        });

        Test("player names are limited and cleaned on receipt", () =>
        {
            var raw = Encoding.UTF8.GetBytes("<color=red>Evil</color>\nName‮\u0007" + new string('x', 5000));
            var frame = new byte[2 + raw.Length];
            frame[0] = Framing.KindHello;
            frame[1] = 1;
            Buffer.BlockCopy(raw, 0, frame, 2, raw.Length);
            Check(Framing.ReadHello(frame, 0, frame.Length, out _, out var name), "read");
            Check(Encoding.UTF8.GetByteCount(name) <= Framing.MaxNameBytes, "at most 64 bytes: " + name.Length);
            Check(name.IndexOfAny(new[] { '<', '>', '\n', '‮', '\u0007' }) < 0, "cleaned: " + name);
            // Tags go whole (PlayerNames.Clean), and a name keeps 16 visible characters.
            Equal("EvilName" + new string('x', 8), name, "tags, controls and length");
            // A cut through a two-byte character leaves no replacement character behind.
            var cut = Framing.Hello(1, new string('a', 63) + "é");
            Check(Framing.ReadHello(cut, 0, cut.Length, out _, out var cutName), "read cut");
            Equal(new string('a', 16), cutName, "cut name");
            var cutAt = Framing.Hello(1, new string('a', 15) + new string('é', 30));
            Check(Framing.ReadHello(cutAt, 0, cutAt.Length, out _, out var cutAtName), "read cut 2");
            Equal(new string('a', 15) + "é", cutAtName, "cut at 16 visible characters");
            Equal("Zoë", Framing.CleanName(" Zoë "), "ordinary name");
        });

        Test("a relay sending an oversized text frame is dropped", () =>
        {
            using (var relay = FakeRelay.Start(stream =>
                       FakeRelay.WriteFrame(stream, 1, Encoding.UTF8.GetBytes("{\"op\":\"pong\",\"t\":1,\"pad\":\"" + new string('[', 60000) + "\"}"))))
            {
                var peer = new Peer(relay.Url, raw: true);
                peer.Client.Start(RelayProtocol.HostFrame("x", 2));
                Equal("protocol_error", peer.WaitFor(i => i.Kind == RelayClient.ItemKind.Closed, "closed").Error, "error");
            }
        });

        Test("received data the game does not take is bounded", () =>
        {
            var chunk = new byte[RelayProtocol.MaxPayload + 1];
            using (var relay = FakeRelay.Start(stream =>
                   {
                       for (long sent = 0; sent <= RelayClient.MaxPendingBytes + chunk.Length; sent += chunk.Length - 1)
                           FakeRelay.WriteFrame(stream, 2, chunk);
                   }))
            {
                var client = new RelayClient(relay.Url, message => Console.WriteLine("  log: " + message));
                client.Start(RelayProtocol.HostFrame("x", 2));
                var clock = Stopwatch.StartNew();
                while (!client.Closed && clock.ElapsedMilliseconds < 30000) Thread.Sleep(20); // nobody dequeues
                Check(client.Closed, "closed itself");
                RelayClient.Item last = null;
                while (client.TryDequeue(out var item)) last = item;
                Equal(RelayClient.ItemKind.Closed, last?.Kind, "last item");
                Equal("protocol_error", last?.Error, "error");
                Equal(0L, client.PendingBytes, "pending bytes after draining");
            }
        });
    }

    // ---- the debug console's switch across a campaign (port/mod/K2C.Mod/Cheats/CampaignContinuity.cs) ----

    private static void ContinuityUnit()
    {
        Test("debug console switch across a campaign", () =>
        {
            // Decide(present, sameObject, lossReloadPending, sameSlot, isNew)
            Equal(CampaignStep.Gap, CampaignContinuity.Decide(false, false, false, false, false), "loading between lands: held");
            Equal(CampaignStep.Gap, CampaignContinuity.Decide(false, false, true, true, false), "a loss reload still loading: held");
            Equal(CampaignStep.Same, CampaignContinuity.Decide(true, true, false, false, false), "a lost crown, sailing, an island restarted");
            Equal(CampaignStep.Same, CampaignContinuity.Decide(true, true, true, true, false), "the same object wins over a pending reload");
            Equal(CampaignStep.Carried, CampaignContinuity.Decide(true, false, true, true, false), "a loss that reloaded the last save of the slot");
            Equal(CampaignStep.Other, CampaignContinuity.Decide(true, false, true, false, false), "a reload that came back in another slot");
            Equal(CampaignStep.Other, CampaignContinuity.Decide(true, false, true, true, true), "a new campaign in the slot is another one");
            Equal(CampaignStep.Other, CampaignContinuity.Decide(true, false, false, true, false), "a reload without a loss (another copy of the save)");
            Equal(CampaignStep.Other, CampaignContinuity.Decide(true, false, false, false, false), "another campaign, or the first one played");
        });
    }

    // ---- the cheat console's language and frames (port/mod/K2C.Mod/Cheats/CheatCommand.cs) ----------

    private static CheatCommand Parsed(string line)
    {
        if (!CheatCommand.Parse(line, out var command, out var error)) throw new Exception("'" + line + "' refused: " + error);
        return command;
    }

    private static string Refusal(string line)
    {
        if (CheatCommand.Parse(line, out var command, out var error)) throw new Exception("'" + line + "' accepted as " + command);
        Check(!string.IsNullOrEmpty(error), "'" + line + "' refused without a reason");
        return error;
    }

    private static void CheatUnit()
    {
        Test("cheat commands", () =>
        {
            Equal(CheatKind.Help, Parsed("help").Kind, "help");
            Equal(CheatKind.Help, Parsed("  HELP ").Kind, "case and blanks");
            Equal(CheatKind.Help, Parsed("/help").Kind, "leading slash");
            var coins = Parsed("coins 25");
            Equal(CheatKind.Coins, coins.Kind, "coins");
            Equal(25, coins.Amount, "coins amount");
            Equal(25, Parsed("give coins 25").Amount, "give coins");
            Equal(CheatKind.Gems, Parsed("Gems 3").Kind, "gems");
            Equal(999, Parsed("coins 999").Amount, "largest amount");
            Check(Parsed("invulnerable on").On, "invulnerable on");
            Check(!Parsed("invulnerable off").On, "invulnerable off");
            Equal(CheatKind.InfiniteMoney, Parsed("infinite_money on").Kind, "infinite money");
            Check(!Parsed("infinite_money OFF").On, "infinite money off");
            Equal(CheatKind.SkipToDawn, Parsed("skip dawn").Kind, "dawn");
            Equal(CheatKind.SkipToDusk, Parsed("skip dusk").Kind, "dusk");
            Equal(CheatKind.SkipToDusk, Parsed("skip night").Kind, "night");
            Check(!Parsed("help").IsCheat, "help changes nothing");
            Check(Parsed("coins 1").IsCheat, "coins is a cheat");
        });

        Test("cheat commands written back read the same", () =>
        {
            foreach (var line in new[] { "help", "coins 7", "gems 999", "invulnerable on", "invulnerable off",
                                         "infinite_money on", "infinite_money off", "skip dawn", "skip dusk" })
            {
                var command = Parsed(line);
                Equal(line, command.ToString(), "written");
                var again = Parsed(command.ToString());
                Equal(command.Kind, again.Kind, line + " kind");
                Equal(command.Amount, again.Amount, line + " amount");
                Equal(command.On, again.On, line + " switch");
            }
        });

        Test("cheat commands refused", () =>
        {
            Refusal("");
            Refusal("   ");
            Refusal("/");
            Refusal("coins");
            Refusal("coins 0");
            Refusal("coins -5");
            Refusal("coins 1000");
            Refusal("coins 99999999999999999999");
            Refusal("coins 1.5");
            Refusal("coins 1e3");
            Refusal("coins 5 6");
            Refusal("coins ten");
            Refusal("invulnerable");
            Refusal("invulnerable maybe");
            Refusal("skip");
            Refusal("skip lunch");
            Refusal("help me");
            Refusal("give");
            Refusal(new string('a', CheatCommand.MaxLineLength + 1));
            Check(Refusal("<b>x</b>").IndexOf('<') < 0, "no markup echoed back");
            // A number after a switch is someone after coins: the answer says how, not "on or off".
            var money = Refusal("money 500");
            Check(money.IndexOf("coins 500", StringComparison.Ordinal) >= 0, "money 500 points to coins: " + money);
            Check(money.IndexOf("Say on or off", StringComparison.Ordinal) < 0, "money 500 is not a switch typo");
            Check(Refusal("god 3").IndexOf("coins 3", StringComparison.Ordinal) >= 0, "god 3 points to coins");
            Check(Refusal("invulnerable maybe").StartsWith("Usage: invulnerable on/off", StringComparison.Ordinal), "switch usage");
        });

        // The aliases docs/port/debug-console.md lists, each read as its command.
        Test("cheat command aliases", () =>
        {
            Equal(CheatKind.Help, Parsed("?").Kind, "?");
            Equal(CheatKind.Coins, Parsed("coin 2").Kind, "coin");
            Equal(CheatKind.Gems, Parsed("gem 2").Kind, "gem");
            Equal(CheatKind.Invulnerable, Parsed("god on").Kind, "god");
            Equal(CheatKind.InfiniteMoney, Parsed("infinitemoney on").Kind, "infinitemoney");
            Equal(CheatKind.InfiniteMoney, Parsed("money on").Kind, "money");
            foreach (var word in new[] { "on", "1", "true", "yes" }) Check(Parsed("god " + word).On, word);
            foreach (var word in new[] { "off", "0", "false", "no" }) Check(!Parsed("god " + word).On, word);
            foreach (var word in new[] { "dawn", "day", "morning" }) Equal(CheatKind.SkipToDawn, Parsed("skip " + word).Kind, word);
            foreach (var word in new[] { "dusk", "night", "evening" }) Equal(CheatKind.SkipToDusk, Parsed("skip " + word).Kind, word);
            Equal(4, Parsed("give gems 4").Amount, "give");
        });

        Test("cheat frames", () =>
        {
            var request = Framing.CheatRequest(77, "coins 5");
            Equal(Framing.KindCheat, request[0], "kind");
            Check(Framing.IsControl(request[0]) && Framing.IsCheat(request[0]), "control and cheat");
            Check(Framing.ReadCheatRequest(request, 0, request.Length, out var id, out var line), "read");
            Equal(77u, id, "id");
            Equal("coins 5", line, "line");
            Throws<ArgumentException>(() => Framing.CheatRequest(1, new string('x', Framing.MaxCheatLineBytes + 1)), "long line");
            var tooLong = new byte[5 + Framing.MaxCheatLineBytes + 1];
            tooLong[0] = Framing.KindCheat;
            Check(!Framing.ReadCheatRequest(tooLong, 0, tooLong.Length, out _, out _), "long frame refused");
            Check(!Framing.ReadCheatRequest(new byte[] { Framing.KindCheat, 1, 2 }, 0, 3, out _, out _), "short frame");

            var result = Framing.CheatResult(77, 1, "+5 coins\n<color=red>x</color>‮");
            Check(Framing.ReadCheatResult(result, 0, result.Length, out id, out var status, out var text), "read result");
            Equal(77u, id, "result id");
            Equal((byte)1, status, "status");
            Equal("+5 coins\ncolor=redx/color", text, "cleaned, lines kept");
            var huge = Framing.CheatResult(1, 0, new string('y', 5000));
            Equal(6 + Framing.MaxCheatTextBytes, huge.Length, "result text cut");

            var state = Framing.Small(Framing.KindCheats, Framing.CheatAllowed | Framing.CheatMarked);
            Check(Framing.ReadSmall(state, 0, state.Length, Framing.KindCheats, out var flags, out _), "state");
            Equal((byte)(Framing.CheatAllowed | Framing.CheatMarked), flags, "flags");
            Check(Framing.IsControl(Framing.KindCheats) && Framing.IsControl(Framing.KindCheatResult), "all three are control");
            Check(!Framing.IsControl(0x1A) && !Framing.IsCheat(Framing.KindWatching) && !Framing.IsCheat(Framing.KindInfo), "neighbours");
        });
    }

    // ---- a misbehaving peer against a hosting game (tests/integration/test_multiplayer_hostile.py) --

    // Prints "STEP <what>" as it goes and "RESULT ok <detail>" or "RESULT fail <why>" at the end.
    // RelayConnection's limits (that file needs the game, so it is not compiled in here).
    private const int HostFramingErrors = 3;
    private const int HostHeldBytes = 1024 * 1024;

    private static int Hostile(string url, string code, string net, string scenario)
    {
        var peer = new Peer(url, raw: true);
        peer.Client.Start(RelayProtocol.JoinFrame(net, code));
        try
        {
            peer.WaitFor(i => i.Kind == RelayClient.ItemKind.Joined, "joined", 20000);
            // "<scenario>-stays": after the refusal the peer stays connected; the host should have
            // the relay remove it (op kick), which frees its place in the room.
            var stays = scenario.EndsWith("-stays", StringComparison.Ordinal);
            var detail = RunHostile(peer, stays ? scenario.Substring(0, scenario.Length - 6) : scenario);
            if (stays)
            {
                Console.WriteLine("STEP refused");
                try
                {
                    peer.WaitFor(i => i.Kind == RelayClient.ItemKind.Error && i.Code == RelayProtocol.Errors.Kicked, "removal by the relay", 15000);
                }
                catch (Exception)
                {
                    Thread.Sleep(45000); // keeps the place, as a peer that does not go would
                    throw new Exception("still in the room 15 s after the refusal");
                }
                detail += "; removed by the relay";
            }
            Console.WriteLine("RESULT ok " + detail);
            return 0;
        }
        catch (Exception error)
        {
            Console.WriteLine("RESULT fail " + error.Message);
            return 1;
        }
        finally
        {
            peer.Client.Close();
            Thread.Sleep(500);
        }
    }

    private static string RunHostile(Peer peer, string scenario)
    {
        bool IsFrame(RelayClient.Item i, byte kind) =>
            i.Kind == RelayClient.ItemKind.Binary && i.Peer == 0 && i.Data.Length >= 2 && i.Data[0] == kind;
        byte AskRole(byte role)
        {
            peer.Client.SendBinary(0, Framing.Small(Framing.KindRole, role));
            return peer.WaitFor(i => IsFrame(i, Framing.KindRoleReply), "role reply").Data[1];
        }
        void Expect(byte expected, byte actual, string what)
        {
            if (expected != actual) throw new Exception(what + ": answer " + actual + ", expected " + expected);
        }
        var clock = Stopwatch.StartNew();
        switch (scenario)
        {
            case "watcher-asks-play":
            {
                Expect(Framing.AnswerWatcher, AskRole(Framing.RoleWatch), "watch");
                Console.WriteLine("STEP watcher");
                peer.Client.SendBinary(0, Framing.Small(Framing.KindRole, Framing.RolePlay));
                Thread.Sleep(4000);
                peer.Drain();
                if (peer.Items.Count(i => IsFrame(i, Framing.KindRoleReply)) != 1)
                    throw new Exception("the host answered a watcher's request to play");
                return "a watcher's request to play was not answered";
            }
            case "framing-watcher":
            {
                Expect(Framing.AnswerWatcher, AskRole(Framing.RoleWatch), "watch");
                Console.WriteLine("STEP watcher");
                for (var n = 0; n < HostFramingErrors; n++)
                    peer.Client.SendBinary(0, new byte[] { Framing.KindFragMore, 1, 2, 3 }); // continuation without a start
                var end = peer.WaitFor(i => IsFrame(i, Framing.KindWatch), "WATCH end", 10000).Data;
                if (end[1] != Framing.WatchEnd || end.Length < 3 || end[2] != Framing.EndFailed)
                    throw new Exception("not a WATCH end/failed: " + string.Join(",", end));
                return "sent home after " + HostFramingErrors + " framing errors";
            }
            case "flood-player":
            {
                Expect(Framing.AnswerPlayer, AskRole(Framing.RolePlay), "play");
                Console.WriteLine("STEP player");
                // Game data before the hello is held for the player-to-be; more than the limit frees the place.
                var junk = new byte[60000];
                junk[0] = Framing.KindData;
                for (var sent = 0; sent <= HostHeldBytes + junk.Length; sent += junk.Length) peer.Client.SendBinary(0, junk);
                var answer = peer.WaitFor(i => IsFrame(i, Framing.KindRoleReply) && i.Data[1] == Framing.AnswerFull, "refusal", 20000);
                return "refused after holding over " + HostHeldBytes + " bytes";
            }
            case "silent-player":
            {
                Expect(Framing.AnswerPlayer, AskRole(Framing.RolePlay), "play");
                Console.WriteLine("STEP player");
                peer.WaitFor(i => IsFrame(i, Framing.KindRoleReply) && i.Data[1] == Framing.AnswerFull, "refusal", 180000);
                return "refused after " + (clock.ElapsedMilliseconds / 1000.0).ToString("0.0", System.Globalization.CultureInfo.InvariantCulture) + " s";
            }
            case "nasty-name":
            {
                Expect(Framing.AnswerPlayer, AskRole(Framing.RolePlay), "play");
                var raw = Encoding.UTF8.GetBytes("<b>Bad</b>\nName‮" + new string('x', 3000));
                var hello = new byte[2 + raw.Length];
                hello[0] = Framing.KindHello;
                hello[1] = 1;
                Buffer.BlockCopy(raw, 0, hello, 2, raw.Length);
                peer.Client.SendBinary(0, hello);
                Console.WriteLine("STEP hello");
                Thread.Sleep(8000); // the test reads the host's state meanwhile
                return "sent";
            }
            case "cheat-player":
                return CheatPlayer(peer, IsFrame, AskRole, Expect);
            case "cheat-watcher":
            {
                Expect(Framing.AnswerWatcher, AskRole(Framing.RoleWatch), "watch");
                peer.Client.SendBinary(0, Framing.Hello(1, "Watchy"));
                var flags = peer.WaitFor(i => IsFrame(i, Framing.KindCheats), "CHEATS after the hello", 15000).Data[1];
                if ((flags & Framing.CheatAllowed) == 0) throw new Exception("the host should allow cheats here; flags " + flags);
                Console.WriteLine("STEP watcher");
                peer.Client.SendBinary(0, Framing.CheatRequest(41, "coins 5"));
                var answer = CheatAnswer(peer, 41, 10000);
                if (answer.Status != 0 || !answer.Text.StartsWith("Only the monarchs", StringComparison.Ordinal))
                    throw new Exception("a watcher's command: status " + answer.Status + " '" + answer.Text + "'");
                // CHEATS is the host's to send: three of them send the watcher home.
                for (var n = 0; n < HostFramingErrors; n++) peer.Client.SendBinary(0, Framing.Small(Framing.KindCheats, 0xff));
                var end = peer.WaitFor(i => IsFrame(i, Framing.KindWatch) && i.Data[1] == Framing.WatchEnd, "WATCH end", 10000).Data;
                if (end.Length < 3 || end[2] != Framing.EndFailed) throw new Exception("not a WATCH end/failed: " + string.Join(",", end));
                return "watcher refused ('" + answer.Text + "'); sent home after " + HostFramingErrors + " CHEATS frames";
            }
            default:
                throw new Exception("unknown scenario " + scenario);
        }
    }

    private struct CheatReply
    {
        public uint Id;
        public byte Status;
        public string Text;
    }

    private static List<CheatReply> CheatReplies(Peer peer)
    {
        peer.Drain();
        var replies = new List<CheatReply>();
        foreach (var item in peer.Items)
            if (item.Kind == RelayClient.ItemKind.Binary && item.Peer == 0 && item.Data.Length > 0 && item.Data[0] == Framing.KindCheatResult &&
                Framing.ReadCheatResult(item.Data, 0, item.Data.Length, out var id, out var status, out var text))
                replies.Add(new CheatReply { Id = id, Status = status, Text = text });
        return replies;
    }

    private static CheatReply CheatAnswer(Peer peer, uint id, int timeoutMs)
    {
        var clock = Stopwatch.StartNew();
        while (clock.ElapsedMilliseconds < timeoutMs)
        {
            foreach (var reply in CheatReplies(peer))
                if (reply.Id == id) return reply;
            Thread.Sleep(20);
        }
        throw new Exception("no answer to cheat " + id);
    }

    // A player that speaks CHEAT on its own (the console never sends it before CHEATS says
    // "allowed"). The host must: answer nothing before the peer has the player's place; refuse
    // while cheats are off; answer at most 5 per 2 s plus one "slow down"; count oversized,
    // truncated and misdirected cheat frames as framing errors (three: the place is lost).
    // Between "STEP off" and its CHEATS "allowed" the test turns the host's switch on.
    private static string CheatPlayer(Peer peer, Func<RelayClient.Item, byte, bool> isFrame, Func<byte, byte> askRole,
                                      Action<byte, byte, string> expect)
    {
        peer.Client.SendBinary(0, Framing.CheatRequest(1, "coins 5"));              // no place yet
        expect(Framing.AnswerPlayer, askRole(Framing.RolePlay), "play");
        peer.Client.SendBinary(0, Framing.CheatRequest(2, "coins 5"));              // pending
        Thread.Sleep(1500);
        if (CheatReplies(peer).Count != 0) throw new Exception("the host answered a peer that had no place in the game");
        peer.Client.SendBinary(0, Framing.Hello(1, "Cheaty"));
        var flags = peer.WaitFor(i => isFrame(i, Framing.KindCheats), "CHEATS when handed to the game", 20000).Data[1];
        if ((flags & Framing.CheatAllowed) != 0) throw new Exception("cheats should be off at first; flags " + flags);
        peer.Client.SendBinary(0, Framing.CheatRequest(3, "coins 5"));
        var off = CheatAnswer(peer, 3, 10000);
        if (off.Status != 0) throw new Exception("a command while the host does not allow cheats: status " + off.Status + " '" + off.Text + "'");
        Console.WriteLine("STEP off");
        peer.WaitFor(i => isFrame(i, Framing.KindCheats) && (i.Data[1] & Framing.CheatAllowed) != 0, "CHEATS allowed", 60000);
        Console.WriteLine("STEP allowed");

        // The flood: 12 at once, "help" (it changes nothing). The refused command above counts
        // against the limit too, so first a full window of quiet.
        Thread.Sleep(2500);
        const int Flood = 12;
        for (uint n = 0; n < Flood; n++) peer.Client.SendBinary(0, Framing.CheatRequest(100 + n, "help"));
        Thread.Sleep(1500);
        var flood = CheatReplies(peer).Where(r => r.Id >= 100 && r.Id < 100 + Flood).ToList();
        var helped = flood.Count(r => r.Status == 3);
        var slowed = flood.Count(r => r.Status == 0 && r.Text.StartsWith("Too many", StringComparison.Ordinal));
        if (helped != 5 || slowed != 1 || flood.Count != 6)
            throw new Exception("flood of " + Flood + ": " + helped + " answered, " + slowed + " slow-down, " + flood.Count + " replies (expected 5, 1, 6)");
        Thread.Sleep(2500);
        peer.Client.SendBinary(0, Framing.CheatRequest(200, "help"));
        if (CheatAnswer(peer, 200, 10000).Status != 3) throw new Exception("not answered once the window passed");
        Console.WriteLine("STEP flood");

        // Three broken cheat frames: oversized, truncated, and an answer sent to the host.
        var oversized = new byte[5 + Framing.MaxCheatLineBytes + 1];
        oversized[0] = Framing.KindCheat;
        oversized[1] = 44;
        for (var i = 5; i < oversized.Length; i++) oversized[i] = (byte)'a';
        peer.Client.SendBinary(0, oversized);
        peer.Client.SendBinary(0, new byte[] { Framing.KindCheat, 45, 0 });
        peer.Client.SendBinary(0, Framing.CheatResult(46, 1, "done"));
        peer.WaitFor(i => isFrame(i, Framing.KindRoleReply) && i.Data[1] == Framing.AnswerFull, "the place lost after three broken cheat frames", 15000);
        if (CheatReplies(peer).Any(r => r.Id >= 44 && r.Id <= 46)) throw new Exception("a broken cheat frame was answered");
        return "unplaced and pending not answered; refused while off ('" + off.Text + "'); flood " + helped + "+" + slowed +
               "; place lost after three broken cheat frames";
    }

    // ---- a minimal WebSocket server standing in for a misbehaving relay --------------------------

    private sealed class FakeRelay : IDisposable
    {
        private readonly TcpListener _listener;
        private readonly Thread _thread;
        public string Url { get; }

        private FakeRelay(Action<NetworkStream> script)
        {
            _listener = new TcpListener(IPAddress.Loopback, 0);
            _listener.Start();
            Url = "ws://127.0.0.1:" + ((IPEndPoint)_listener.LocalEndpoint).Port + "/v1/ws";
            _thread = new Thread(() => Serve(script)) { IsBackground = true };
            _thread.Start();
        }

        public static FakeRelay Start(Action<NetworkStream> script) => new FakeRelay(script);

        private void Serve(Action<NetworkStream> script)
        {
            try
            {
                using (var socket = _listener.AcceptTcpClient())
                using (var stream = socket.GetStream())
                {
                    var request = new StringBuilder();
                    var one = new byte[1];
                    while (!request.ToString().EndsWith("\r\n\r\n") && stream.Read(one, 0, 1) == 1) request.Append((char)one[0]);
                    var key = request.ToString().Split("\r\n").First(l => l.StartsWith("Sec-WebSocket-Key:", StringComparison.OrdinalIgnoreCase))
                        .Substring(18).Trim();
                    var accept = Convert.ToBase64String(System.Security.Cryptography.SHA1.HashData(
                        Encoding.ASCII.GetBytes(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")));
                    var response = Encoding.ASCII.GetBytes("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
                                                           "Sec-WebSocket-Accept: " + accept + "\r\n\r\n");
                    stream.Write(response, 0, response.Length);
                    script(stream);
                    Thread.Sleep(2000);
                }
            }
            catch (Exception)
            {
                // the client went away: expected in these tests
            }
        }

        /// <summary>One unmasked server frame: opcode 1 text, 2 binary.</summary>
        public static void WriteFrame(NetworkStream stream, int opcode, byte[] payload)
        {
            var header = new List<byte> { (byte)(0x80 | opcode) };
            if (payload.Length < 126) header.Add((byte)payload.Length);
            else if (payload.Length < 65536) header.AddRange(new[] { (byte)126, (byte)(payload.Length >> 8), (byte)payload.Length });
            else
            {
                header.Add(127);
                for (var shift = 56; shift >= 0; shift -= 8) header.Add((byte)((long)payload.Length >> shift));
            }
            stream.Write(header.ToArray(), 0, header.Count);
            stream.Write(payload, 0, payload.Length);
        }

        public void Dispose()
        {
            _listener.Stop();
        }
    }

    // ---- against a relay -------------------------------------------------------------------------

    private sealed class Peer
    {
        public readonly RelayClient Client;
        public readonly List<RelayClient.Item> Items = new List<RelayClient.Item>();
        public readonly Reassembler Reassembler = new Reassembler();
        public readonly List<byte[]> Packets = new List<byte[]>();

        private readonly bool _raw;

        /// <summary>With <paramref name="raw"/> binary items are only collected, not reassembled.</summary>
        public Peer(string url, bool raw = false)
        {
            _raw = raw;
            Client = new RelayClient(url, message => Console.WriteLine("  log: " + message));
        }

        public RelayClient.Item WaitFor(Func<RelayClient.Item, bool> predicate, string what, int timeoutMs = 10000)
        {
            var clock = Stopwatch.StartNew();
            var seen = 0;
            while (clock.ElapsedMilliseconds < timeoutMs)
            {
                Drain();
                for (; seen < Items.Count; seen++)
                    if (predicate(Items[seen])) return Items[seen++];
                Thread.Sleep(5);
            }
            throw new Exception("timed out waiting for " + what + "; got " + string.Join(", ", Items.Select(i => i.Kind + ":" + i.Error)));
        }

        public void Drain()
        {
            while (Client.TryDequeue(out var item))
            {
                Items.Add(item);
                if (!_raw && item.Kind == RelayClient.ItemKind.Binary &&
                    Reassembler.Feed(item.Data, 0, item.Data.Length, out var p, out var o, out var l))
                    Packets.Add(p.Skip(o).Take(l).ToArray());
            }
        }

        public void SendPacket(int destination, byte[] packet)
        {
            foreach (var frame in Framing.Split(packet, 0, packet.Length)) Client.SendBinary(destination, frame);
        }

        public void WaitPackets(int count, int timeoutMs = 20000)
        {
            var clock = Stopwatch.StartNew();
            while (Packets.Count < count && clock.ElapsedMilliseconds < timeoutMs)
            {
                Drain();
                Thread.Sleep(5);
            }
            if (Packets.Count < count) throw new Exception($"got {Packets.Count} of {count} packets");
        }
    }

    private static string Host(Peer host, string net = "test/p9/m1", int maxPeers = 2)
    {
        host.Client.Start(RelayProtocol.HostFrame(net, maxPeers));
        return host.WaitFor(i => i.Kind == RelayClient.ItemKind.Hosted, "hosted").Code;
    }

    private static void Live(string url)
    {
        Test("host, join with a sloppy code, exchange packets of every size", () =>
        {
            var host = new Peer(url);
            var code = Host(host);
            Check(RelayProtocol.IsWellFormedCode(code), "code " + code);
            var client = new Peer(url);
            client.Client.Start(RelayProtocol.JoinFrame("test/p9/m1", " " + code.Substring(0, 3).ToLowerInvariant() + "-" + code.Substring(3)));
            Equal(1, client.WaitFor(i => i.Kind == RelayClient.ItemKind.Joined, "joined").Peer, "client id");
            Equal(1, host.WaitFor(i => i.Kind == RelayClient.ItemKind.PeerJoined, "peer_joined").Peer, "peer_joined id");

            var random = new Random(7);
            var up = new List<byte[]>();
            var down = new List<byte[]>();
            foreach (var size in new[] { 0, 10, 65535, 65536, 300000, 512018, 20, 1048576 })
            {
                var a = new byte[size];
                random.NextBytes(a);
                up.Add(a);
                client.SendPacket(0, a);
                var b = new byte[size];
                random.NextBytes(b);
                down.Add(b);
                host.SendPacket(1, b);
                // The relay has no flow control and drops a receiver more than 1 MiB behind;
                // like the game (which acknowledges its big chunks), wait for each pair.
                host.WaitPackets(up.Count);
                client.WaitPackets(down.Count);
            }
            for (var n = 0; n < 300; n++)
            {
                var small = BitConverter.GetBytes(n);
                up.Add(small);
                client.SendPacket(0, small);
            }
            host.WaitPackets(up.Count);
            client.WaitPackets(down.Count);
            for (var i = 0; i < up.Count; i++) Check(up[i].SequenceEqual(host.Packets[i]), "upstream packet " + i);
            for (var i = 0; i < down.Count; i++) Check(down[i].SequenceEqual(client.Packets[i]), "downstream packet " + i);
            Check(host.Items.Where(i => i.Kind == RelayClient.ItemKind.Binary).All(i => i.Peer == 1), "host sees source 1");
            Check(client.Items.Where(i => i.Kind == RelayClient.ItemKind.Binary).All(i => i.Peer == 0), "client sees source 0");
            Check(host.Client.BytesReceived > 1_990_000 && client.Client.BytesSent > 1_990_000,
                  $"byte counters {host.Client.BytesReceived}/{client.Client.BytesSent}");

            Thread.Sleep(RelayClient.PingIntervalMs + 700);
            host.Drain();
            Check(host.Client.RttMs >= 0 && host.Client.RttMs < 1000, "relay RTT measured: " + host.Client.RttMs);

            // A second client: the room holds two peers.
            var third = new Peer(url);
            third.Client.Start(RelayProtocol.JoinFrame("test/p9/m1", code));
            Equal("room_full", third.WaitFor(i => i.Kind == RelayClient.ItemKind.Closed, "closed").Error, "third peer");

            client.Client.Close();
            Equal(null, client.WaitFor(i => i.Kind == RelayClient.ItemKind.Closed, "client closed").Error, "a requested close has no error");
            Equal(1, host.WaitFor(i => i.Kind == RelayClient.ItemKind.PeerLeft, "peer_left").Peer, "peer_left id");

            var again = new Peer(url);
            again.Client.Start(RelayProtocol.JoinFrame("test/p9/m1", code));
            Equal(2, again.WaitFor(i => i.Kind == RelayClient.ItemKind.Joined, "rejoin").Peer, "new id after a leave");
            host.Client.Close();
            Equal("host_left", again.WaitFor(i => i.Kind == RelayClient.ItemKind.Closed, "room closed").Error, "client after the host left");
        });

        Test("refusals map to stable identifiers", () =>
        {
            var host = new Peer(url);
            var code = Host(host, "net-a");
            var wrongNet = new Peer(url);
            wrongNet.Client.Start(RelayProtocol.JoinFrame("net-b", code));
            Equal("net_mismatch", wrongNet.WaitFor(i => i.Kind == RelayClient.ItemKind.Closed, "closed").Error, "net");
            var wrongCode = new Peer(url);
            var other = code == "222222" ? "333333" : "222222";
            wrongCode.Client.Start(RelayProtocol.JoinFrame("net-a", other));
            Equal("room_not_found", wrongCode.WaitFor(i => i.Kind == RelayClient.ItemKind.Closed, "closed").Error, "code");
            host.Client.Close();
            host.WaitFor(i => i.Kind == RelayClient.ItemKind.Closed, "host closed");
        });

        Test("a join refused for its version tells both sides the other's tag and patch (docs/services/relay-protocol-changes.md 4)", () =>
        {
            var host = new Peer(url);
            host.Client.Start(RelayProtocol.HostFrame("2.5.0/p9/m2", 2, "0.2.0", null));
            var code = host.WaitFor(i => i.Kind == RelayClient.ItemKind.Hosted, "hosted").Code;
            var joiner = new Peer(url);
            joiner.Client.Start(RelayProtocol.JoinFrame("2.5.0/p9/m1", code, "0.1.0", null));
            var error = joiner.WaitFor(i => i.Kind == RelayClient.ItemKind.Error, "error");
            Equal("net_mismatch", error.Error, "joiner's error");
            Equal("2.5.0/p9/m2", error.PeerNet, "the host's tag");
            Equal("0.2.0", error.PeerPatch, "the host's patch");
            Equal("net_mismatch", joiner.WaitFor(i => i.Kind == RelayClient.ItemKind.Closed, "closed").Error, "closed");
            var told = host.WaitFor(i => i.Kind == RelayClient.ItemKind.JoinRefused, "join_refused");
            Equal("net_mismatch", told.Code, "code");
            Equal("2.5.0/p9/m1", told.PeerNet, "the joiner's tag");
            Equal("0.1.0", told.PeerPatch, "the joiner's patch");
            Equal(RelayProtocol.Mismatch.JoinerOlder, RelayProtocol.WhoUpdates("2.5.0/p9/m1", error.PeerNet), "who updates");

            // A joiner of an older build (no patch member) gets the error as before, and the host hears nothing.
            var old = new Peer(url);
            old.Client.Start(RelayProtocol.JoinFrame("2.5.0/p9/m1", code));
            var plain = old.WaitFor(i => i.Kind == RelayClient.ItemKind.Error, "plain error");
            Equal("net_mismatch", plain.Error, "old joiner's error");
            Equal(null, plain.PeerNet, "no host tag for a joiner that sent no patch");
            Equal(null, plain.PeerPatch, "no host patch either");
            Thread.Sleep(500);
            host.Drain();
            Equal(1, host.Items.Count(i => i.Kind == RelayClient.ItemKind.JoinRefused), "one notice only");
            host.Client.Close();
            host.WaitFor(i => i.Kind == RelayClient.ItemKind.Closed, "host closed");
        });

        Test("the host has the relay remove a member, whose place is then free", () =>
        {
            var host = new Peer(url);
            var code = Host(host);
            var member = new Peer(url);
            member.Client.Start(RelayProtocol.JoinFrame("test/p9/m1", code));
            var id = member.WaitFor(i => i.Kind == RelayClient.ItemKind.Joined, "joined").Peer;
            host.WaitFor(i => i.Kind == RelayClient.ItemKind.PeerJoined, "peer_joined");
            host.Client.Kick(id);
            Equal("kicked", member.WaitFor(i => i.Kind == RelayClient.ItemKind.Closed, "closed").Error, "the removed member's error");
            Equal(id, host.WaitFor(i => i.Kind == RelayClient.ItemKind.PeerLeft, "peer_left").Peer, "peer_left id");
            Equal(1, host.Client.KicksConfirmed, "kicks confirmed");
            var next = new Peer(url);
            next.Client.Start(RelayProtocol.JoinFrame("test/p9/m1", code));
            Check(next.WaitFor(i => i.Kind == RelayClient.ItemKind.Joined, "joined").Peer > id, "the next joiner gets the place");
            // A member that is gone already is no error; the host's link stays.
            host.Client.Kick(id);
            Thread.Sleep(300);
            Check(host.Client.Open, "host still connected");
            host.Client.Close();
        });

        Test("unreachable relay", () =>
        {
            var listener = new TcpListener(IPAddress.Loopback, 0);
            listener.Start();
            var port = ((IPEndPoint)listener.LocalEndpoint).Port;
            listener.Stop();
            var peer = new Peer("ws://127.0.0.1:" + port + "/v1/ws");
            peer.Client.Start(RelayProtocol.HostFrame("x", 2));
            Equal("unreachable", peer.WaitFor(i => i.Kind == RelayClient.ItemKind.Closed, "closed", 20000).Error, "error");
        });
    }

    // ---- versions, keys and the release file (port/mod/K2C.Mod/Net/VersionRules.cs, RelayProtocol.cs) ----

    private static void VersionUnit()
    {
        Test("the handshake carries the patch and a key only when given, and old relays can ignore both", () =>
        {
            Equal(RelayProtocol.HostFrame("2.5.0/p3/m1", 3), RelayProtocol.HostFrame("2.5.0/p3/m1", 3, null, null), "nothing extra by default");
            Check(RelayProtocol.HostFrame("2.5.0/p3/m1", 3).IndexOf("patch", StringComparison.Ordinal) < 0, "no patch member without a patch");
            var host = RelayProtocol.ParseObject(RelayProtocol.HostFrame("2.5.0/p3/m1", 3, "0.1.0", "open-sesame-12345"));
            Equal("host", RelayProtocol.GetString(host, "op"), "host op");
            Equal("0.1.0", RelayProtocol.GetString(host, "patch"), "host patch");
            Equal("open-sesame-12345", RelayProtocol.GetString(host, "key"), "host key");
            Equal(3.0, RelayProtocol.GetNumber(host, "max_peers", 0), "the old members are still there");
            var join = RelayProtocol.ParseObject(RelayProtocol.JoinFrame("2.5.0/p3/m1", "K7MP3Q", "0.1.1-dev", ""));
            Equal("0.1.1-dev", RelayProtocol.GetString(join, "patch"), "join patch");
            Check(!join.ContainsKey("key"), "an empty key is not sent");
            Equal("K7MP3Q", RelayProtocol.GetString(join, "code"), "join code");
            var odd = RelayProtocol.ParseObject(RelayProtocol.JoinFrame("n", "K7MP3Q", "0.1 \"x\"\n\u00e9" + new string('9', 60), null));
            var sent = RelayProtocol.GetString(odd, "patch");
            Check(sent != null && sent.Length == RelayProtocol.MaxTag && sent.StartsWith("0.1x9"), "a patch is cut to printable ASCII, 32 letters: " + sent);
            Equal(null, RelayProtocol.CleanTag(" \t\n"), "nothing printable: no tag");
        });

        Test("a version text from the relay is taken only when it is clean", () =>
        {
            var error = RelayProtocol.ParseObject("{\"op\":\"error\",\"code\":\"net_mismatch\",\"host_net\":\"2.5.0/p3/m2\",\"host_patch\":\"0.2.0\"}");
            Equal("2.5.0/p3/m2", RelayProtocol.GetTag(error, "host_net"), "host_net");
            Equal("0.2.0", RelayProtocol.GetTag(error, "host_patch"), "host_patch");
            var bad = RelayProtocol.ParseObject("{\"host_net\":\"a b\",\"host_patch\":7,\"net\":\"" + new string('x', 33) + "\",\"patch\":\"\"}");
            Equal(null, RelayProtocol.GetTag(bad, "host_net"), "a blank inside");
            Equal(null, RelayProtocol.GetTag(bad, "host_patch"), "not a string");
            Equal(null, RelayProtocol.GetTag(bad, "net"), "too long");
            Equal(null, RelayProtocol.GetTag(bad, "patch"), "empty");
            Equal(null, RelayProtocol.GetTag(bad, "missing"), "absent");
        });

        Test("who has to update follows the game version first, then the patch protocol", () =>
        {
            Equal(RelayProtocol.Mismatch.HostOlder, RelayProtocol.WhoUpdates("2.5.0/p3/m2", "2.5.0/p3/m1"), "host older");
            Equal(RelayProtocol.Mismatch.JoinerOlder, RelayProtocol.WhoUpdates("2.5.0/p3/m1", "2.5.0/p3/m2"), "joiner older");
            Equal(RelayProtocol.Mismatch.JoinerOlder, RelayProtocol.WhoUpdates("2.5.0/p3/m9", "2.5.0/p3/m10"), "numbers, not letters");
            Equal(RelayProtocol.Mismatch.GameDiffers, RelayProtocol.WhoUpdates("2.5.0/p3/m1", "2.5.1/p3/m1"), "game version");
            Equal(RelayProtocol.Mismatch.GameDiffers, RelayProtocol.WhoUpdates("2.5.0/p3/m1", "2.5.0/p4/m5"), "the game's own protocol");
            foreach (var hostNet in new[] { null, "", "net-b", "2.5.0/p3", "2.5.0/px/m1", "2.5.0/p3/m", "2.5.0/p3/m1/x", "/p3/m1" })
                Equal(RelayProtocol.Mismatch.Unknown, RelayProtocol.WhoUpdates("2.5.0/p3/m1", hostNet), "unknown for '" + hostNet + "'");
            Equal(RelayProtocol.Mismatch.Unknown, RelayProtocol.WhoUpdates("2.5.0/p3/m1", "2.5.0/p3/m1"), "equal tags are no mismatch");
            Equal("2.5.0", RelayProtocol.GameOf(RelayProtocol.NetTag("2.5.0", 3, 1)), "the tag the game makes is one the rule reads");
        });

        Test("the refusal says who updates, to the joiner and to the host", () =>
        {
            var hostOlder = VersionTexts.Joiner("2.5.0/p3/m2", "2.5.0/p3/m1", "0.1.0");
            Check(hostOlder.Contains("host has an older version") && hostOlder.Contains("(patch 0.1.0)") && hostOlder.Contains("The host has to update"),
                  "host older: " + hostOlder);
            var joinerOlder = VersionTexts.Joiner("2.5.0/p3/m1", "2.5.0/p3/m2", "0.2.0");
            Check(joinerOlder.StartsWith("Your version of the port is older") && joinerOlder.Contains("(patch 0.2.0)") &&
                  joinerOlder.EndsWith("Update with the K2C Port patcher."), "joiner older: " + joinerOlder);
            var game = VersionTexts.Joiner("2.5.0/p3/m1", "2.5.1/p3/m1", "0.1.0");
            Check(game.Contains("game version 2.5.1") && game.Contains("you play 2.5.0"), "game differs: " + game);
            Equal(VersionTexts.JoinerPlain("2.5.0/p3/m1"), VersionTexts.Joiner("2.5.0/p3/m1", null, null), "an old relay: the line as before");
            Check(VersionTexts.JoinerPlain("2.5.0/p3/m1").Contains("yours: 2.5.0/p3/m1"), "the plain line names the own tag");
            Check(!VersionTexts.Joiner("2.5.0/p3/m2", "2.5.0/p3/m1", null).Contains("(patch"), "no patch known: none named");
            Check(!VersionTexts.Joiner("2.5.0/p3/m2", "2.5.0/p3/m1", "unknown").Contains("(patch"), "an unknown patch is not named");
            foreach (var text in new[] { hostOlder, joinerOlder, game, VersionTexts.JoinerPlain("2.5.0/p3/m1") })
                Check(text.Length <= 130 && text.IndexOf('\'') < 0 && text.IndexOf('"') < 0 && text.IndexOf('%') < 0, "fits the box and the font: " + text);

            // The host's side: the same rule seen from the other end.
            Equal("YOUR PATCH IS OLDER THAN THEIRS", VersionTexts.Host("2.5.0/p3/m1", "2.5.0/p3/m2")[1], "host older");
            Equal("THEIR PATCH IS OLDER THAN YOURS", VersionTexts.Host("2.5.0/p3/m2", "2.5.0/p3/m1")[1], "joiner older");
            Equal("THEY HAVE ANOTHER GAME VERSION", VersionTexts.Host("2.5.0/p3/m1", "2.5.1/p3/m1")[1], "game differs");
            Equal(null, VersionTexts.Host("2.5.0/p3/m1", null), "nothing told: nothing shown");
            foreach (var joiner in new[] { "2.5.0/p3/m2", "2.5.0/p3/m0", "2.5.1/p3/m1" })
            {
                var lines = VersionTexts.Host("2.5.0/p3/m1", joiner);
                Check(lines[0].Length <= VersionTexts.NoticeLine1 && lines[1].Length <= VersionTexts.NoticeLine2,
                      "the popup's lines fit: " + lines[0] + " / " + lines[1]);
            }
        });

        Test("version numbers compare by their parts", () =>
        {
            Check(VersionOrder.IsNewer("0.1.1", "0.1.0"), "a later patch");
            Check(VersionOrder.IsNewer("v0.2", "0.1.9"), "v optional, a missing part is 0");
            Check(VersionOrder.IsNewer("0.10.0", "0.9.0"), "numbers, not letters");
            Check(VersionOrder.IsNewer("1", "0.9.9"), "one part");
            Check(!VersionOrder.IsNewer("0.1.0", "0.1.0"), "the same");
            Check(!VersionOrder.IsNewer("0.1", "0.1.0"), "the same with a missing part");
            Check(!VersionOrder.IsNewer("0.1.0", "0.1.1"), "an older release");
            Check(VersionOrder.IsNewer("0.1.1", "0.1.1-dev"), "a build with a suffix comes before its release");
            Check(VersionOrder.IsNewer("0.1.1", "0.1.1+local"), "also with a plus");
            Check(!VersionOrder.IsNewer("0.1.0", "0.1.1-dev"), "but not before an older release");
            foreach (var offered in new[] { "0.1.1-beta", "", null, "latest", "0..1", "1.2.x", "0.1.12345678901", "-1" })
                Check(!VersionOrder.IsNewer(offered, "0.1.0"), "not a release to offer: '" + offered + "'");
            foreach (var own in new[] { "", null, "-dev", "abc" })
                Check(!VersionOrder.IsNewer("9.9.9", own), "an own version that does not parse offers nothing: '" + own + "'");
            Equal("0.1.1", VersionOrder.Shown(" v0.1.1 "), "shown without the v");
        });

        Test("the release file gives this game version's patch, and nothing for anything else", () =>
        {
            const string file =
                "{\n \"version\": 1,\n \"patcher\": {\"version\": \"0.1.0\", \"page\": \"\"},\n \"games\": {\n" +
                "  \"2.5.0\": {\"patch\": \"0.1.1\", \"url\": \"http://127.0.0.1:1/k2c-patch-2.5.0-0.1.1.zip\", \"size\": 2989539,\n" +
                "   \"sha256\": \"1eb7\", \"signature\": \"MEYC\", \"min_patcher\": \"0.1.0\", \"protocol\": 2, \"notes\": \"A \\\"note\\\".\"},\n" +
                "  \"2.5.1\": {\"patch\": \"v0.3\", \"files\": [1, [2, {\"deep\": null}]], \"protocol\": 3}\n }\n}\n";
            var entry = ReleaseEntry.Find(file, "2.5.0");
            Check(entry != null, "found");
            Equal("0.1.1", entry.Patch, "patch");
            Equal(2, entry.Protocol, "protocol");
            Equal("0.3", ReleaseEntry.Find(file, "2.5.1").Patch, "another game version, v dropped");
            Equal(null, ReleaseEntry.Find(file, "2.4.9"), "a game version the file does not have");
            Equal(null, ReleaseEntry.Find(file, ""), "no game version");
            foreach (var text in new[] { null, "", "not json", "[1,2]", "{\"games\":3}", "{\"games\":{\"2.5.0\":\"0.1.1\"}}",
                                         "{\"games\":{\"2.5.0\":{\"patch\":7}}}", "{\"games\":{\"2.5.0\":{\"patch\":\"0.1.1-beta\"}}}",
                                         "{\"games\":{\"2.5.0\":{\"patch\":\"0.1.1\"", "{\"games\":{\"2.5.0\":{\"patch\":\"\\u12\"}}}",
                                         new string('[', 40) })
                Equal(null, ReleaseEntry.Find(text, "2.5.0"), "no entry from: " + (text == null ? "null" : text.Length > 40 ? text.Substring(0, 40) : text));
            Equal(null, ReleaseEntry.Find("{\"games\":{\"2.5.0\":{\"patch\":\"0.1.1\"}},\"pad\":\"" + new string('x', ReleaseEntry.MaxLength) + "\"}", "2.5.0"),
                  "a file past the size limit is not read");
            Equal(0, ReleaseEntry.Find("{\"games\":{\"2.5.0\":{\"patch\":\"0.1.1\",\"protocol\":\"x\"}}}", "2.5.0").Protocol, "an odd protocol is 0");
            Check(ReleaseEntry.Readable(file), "a release file");
            Check(ReleaseEntry.Readable("{\"games\":{}}"), "a release file without any game version is still one (a good answer)");
            foreach (var text in new[] { null, "", "<html>", "{}", "{\"games\":[]}", "{\"games\":{", new string('{', 40) })
                Check(!ReleaseEntry.Readable(text), "not a release file: " + (text ?? "null"));
        });

        Test("the patch notice names the patch and what to do, per platform", () =>
        {
            Equal("Patch 0.1.1 is available. Update with the K2C Port patcher.", VersionTexts.PatchAvailable("v0.1.1", false), "Android and desktop");
            Equal("Patch 0.1.1 is available. Make a new browser file with the patcher.", VersionTexts.PatchAvailable("0.1.1", true), "browser");
        });

        Test("the patch notice asks at most once a day, the built-in address first, then the server's host", () =>
        {
            const long day = UpdateRules.Interval;
            Check(UpdateRules.Due(1000000, null), "never asked");
            Check(UpdateRules.Due(1000000, "garbage"), "an unreadable stored time");
            Check(!UpdateRules.Due(1000000, "999000"), "asked a quarter of an hour ago");
            Check(!UpdateRules.Due(1000000 + day - 1, "1000000"), "a second short of a day");
            Check(UpdateRules.Due(1000000 + day, "1000000"), "a day later");
            Check(UpdateRules.Due(1000000, "2000000"), "a stored time after now: the clock was set back");
            Equal("https://example.org/k2c/release.json|https://relay.example.org/release.json",
                  string.Join("|", UpdateRules.Addresses("https://example.org/k2c/release.json", "wss://relay.example.org/v1/ws")), "both, in order");
            Equal("https://relay.example.org/release.json", string.Join("|", UpdateRules.Addresses("", "relay.example.org")),
                  "no built-in address: the server's host (a bare host is wss)");
            Equal("http://127.0.0.1:8080/release.json", string.Join("|", UpdateRules.Addresses(null, "ws://127.0.0.1:8080/v1/ws")),
                  "ws becomes http, the port is kept");
            Equal("https://relay.example.org/release.json", string.Join("|", UpdateRules.Addresses(null, "open-sesame-12345@relay.example.org")),
                  "a closed server's key is not part of the address asked");
            Equal("https://relay.example.org/release.json", string.Join("|", UpdateRules.Addresses("https://relay.example.org/release.json", "wss://relay.example.org")),
                  "the same address once");
            Equal("", string.Join("|", UpdateRules.Addresses("ftp://example.org/x", "")), "nothing that can be asked");
            Equal("", string.Join("|", UpdateRules.Addresses("https://user@example.org/release.json", null)), "no address with a user part");
            const string file = "{\"games\":{\"2.5.0\":{\"patch\":\"0.1.1\",\"protocol\":1}}}";
            Equal("0.1.1", UpdateRules.ToShow(file, "2.5.0", "0.1.0", null), "a newer patch is shown");
            Equal("0.1.1", UpdateRules.ToShow(file, "2.5.0", "0.1.1-dev", ""), "also to a build of the same number with a suffix");
            Equal(null, UpdateRules.ToShow(file, "2.5.0", "0.1.0", "0.1.1"), "not again once told");
            Equal("0.1.1", UpdateRules.ToShow(file, "2.5.0", "0.1.0", "0.1.0"), "told about an older one: shown");
            Equal(null, UpdateRules.ToShow(file, "2.5.0", "0.1.1", null), "the same patch");
            Equal(null, UpdateRules.ToShow(file, "2.5.0", "0.2.0", null), "an older patch");
            Equal(null, UpdateRules.ToShow(file, "2.5.1", "0.1.0", null), "another game version");
            Equal(null, UpdateRules.ToShow("<html>", "2.5.0", "0.1.0", null), "a bad answer");
        });

        Test("a key travels in the first frame and never in the address of the socket", () =>
        {
            var uri = RelayClient.ParseUrl("open-sesame-12345@relay.example.org");
            Equal("open-sesame-12345", RelayProtocol.KeyOf(uri), "the key from KEY@host");
            Equal("wss://relay.example.org/v1/ws", RelayClient.SafeUrl(uri), "logs and reports never show it");
            Equal(null, RelayProtocol.KeyOf(RelayClient.ParseUrl("wss://relay.example.org")), "no key");
            Equal("a%b", RelayProtocol.KeyOf(new Uri("wss://a%25b@relay.example.org/v1/ws")), "unescaped");
            var client = new RelayClient("ws://open-sesame-12345@127.0.0.1:1/v1/ws");
            Equal("open-sesame-12345", client.Key, "the client hands the key to the first frame");
            Equal("ws://127.0.0.1:1/v1/ws", client.Uri.ToString(), "the socket's address has no user part");
            Equal("ws://127.0.0.1:1/v1/ws", client.Url, "nor has the reported address");
            Equal(null, new RelayClient("ws://127.0.0.1:1/v1/ws").Key, "no key, none sent");
        });

        Test("a closed server's refusal and a refused upgrade have their own errors", () =>
        {
            Equal(RelayProtocol.Errors.KeyRequired, RelayProtocol.MapRelayError("key_required"), "error object");
            Equal(RelayProtocol.Errors.KeyRequired, RelayProtocol.MapClose(4000, "key_required"), "close 4000 key_required");
            Equal(RelayProtocol.Errors.Forbidden, RelayProtocol.MapHttpStatus(401), "401 before the upgrade is a plain refusal now");
            Equal(RelayProtocol.Errors.Forbidden, RelayProtocol.MapHttpStatus(403), "403");
            Equal(RelayProtocol.Errors.Protocol, RelayProtocol.MapRelayError("unauthorized"), "an account error is not a relay error");
            Equal(401, RelayProtocol.FindHttpStatus("The server returned status code '401' when status code '101' was expected."),
                  "401 in .NET's and Mono's connect error");
        });
    }
}
