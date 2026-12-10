// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// K2C.Rtc.Tests nat <stunA> <bindA> <stunB> <bindB> <open s>
//
// Two ends of one connection in this process, each bound to its own address and given its own
// STUN server: the NAT emulator (k2c/natlab.py) in front of each, driven by k2c/suites/nat.py
// (experiment E5 of docs/research/direct-path.md). Host candidates are removed from both
// descriptions before the other end sees them, so only what the STUN server reported (and what ICE
// learns from the checks themselves) can connect.
//
// End a offers, end b answers. Every step prints "nat <json>" with what it measured, then
// "ok <step>" (or "FAIL <step>: why"). After the open, commands on stdin, one per line:
//   echo <MiB> <limit s>    a sends, b echoes, a compares every message and the checksum
//   send <MiB> <limit s>    a sends, b compares (one way)
//   watch <limit s> <idle|busy>   wait for both ends to notice that the path is gone (the caller
//                           has just cut it); busy: a keeps sending meanwhile
//   quit
// A connection that does not open within <open s> is reported ("open": false, with whether the
// library itself gave up and when) and the program ends.

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading;
using K2C.Mod.Net;

internal static partial class Program
{
    private static void Emit(Dictionary<string, object> values)
    {
        Console.WriteLine("nat " + JsonSerializer.Serialize(values));
        Console.Out.Flush();
    }

    /// <summary>The description without host candidates; the candidates kept and how many were removed.</summary>
    private static string StripHost(string sdp, out List<string> kept, out int dropped)
    {
        kept = new List<string>();
        dropped = 0;
        var output = new StringBuilder();
        foreach (var raw in sdp.Split('\n'))
        {
            var line = raw.TrimEnd('\r');
            if (line.Length == 0) continue;
            if (line.StartsWith("a=candidate:"))
            {
                if (line.Contains(" typ host"))
                {
                    dropped++;
                    continue;
                }
                kept.Add(line.Substring(2));
            }
            output.Append(line).Append("\r\n");
        }
        return output.ToString();
    }

    private static string PairOf(End end) => end.C?.SelectedPair()?.Replace('\n', '|');

    private static Dictionary<string, object> EndState(End end, double since)
    {
        double? After(double at) => at >= since ? Math.Round(at - since, 3) : (double?)null;
        return new Dictionary<string, object>
        {
            ["open"] = end.Open,
            ["closed"] = end.Closed ? end.ClosedCode : (int?)null,
            ["closed_s"] = end.Closed ? After(end.ClosedAt) : null,
            ["disconnected_s"] = After(end.DisconnectedAt),
            ["states"] = end.States.ToList(),
            ["errors"] = end.Errors.Take(4).ToList(),
            ["pair"] = PairOf(end),
        };
    }

    private static void Nat(string stunA, string bindA, string stunB, string bindB, double openLimit)
    {
        End a = null, b = null;
        var commands = new BlockingCollection<string>(16);
        var reader = new Thread(() =>
        {
            string line;
            while ((line = Console.ReadLine()) != null) commands.Add(line.Trim());
            commands.CompleteAdding();
        }) { IsBackground = true, Name = "stdin" };
        reader.Start();
        try
        {
            var opened = false;
            Test("nat-open", openLimit + 70, () =>
            {
                a = End.Create("a", stunA, bindA);
                b = End.Create("b", stunB, bindB);
                Equal(RtcNative.Ok, a.C.Offer(), "offer");
                var gatherA = WaitFor(() => a.Description != null, 30, "a's offer (gathering)", a, b);
                var offer = StripHost(a.Description, out var candidatesA, out var droppedA);
                Equal(RtcNative.Ok, b.C.SetRemote(offer, true), "b takes the offer");
                var gatherB = WaitFor(() => b.Description != null, 30, "b's answer (gathering)", a, b);
                var answer = StripHost(b.Description, out var candidatesB, out var droppedB);
                Equal(RtcNative.Ok, a.C.SetRemote(answer, false), "a takes the answer");
                var since = a.Clock.Elapsed.TotalSeconds;
                var clock = Stopwatch.StartNew();
                // A pair that cannot connect: each end gets the rest of the limit to say so itself.
                _waitingFor = "both ends open, or both closed, or the open limit";
                while (!(a.Open && b.Open) && !(a.Closed && b.Closed) && clock.Elapsed.TotalSeconds < openLimit)
                {
                    var any = a.Pump() | b.Pump();
                    Deadline();
                    if (!any) Thread.Sleep(1);
                }
                var seconds = clock.Elapsed.TotalSeconds;
                opened = a.Open && b.Open;
                Emit(new Dictionary<string, object>
                {
                    ["event"] = "open",
                    ["open"] = opened,
                    ["seconds"] = Math.Round(seconds, 3),
                    ["gather_a_s"] = Math.Round(gatherA, 3),
                    ["gather_b_s"] = Math.Round(gatherB, 3),
                    ["candidates_a"] = candidatesA,
                    ["candidates_b"] = candidatesB,
                    ["host_removed_a"] = droppedA,
                    ["host_removed_b"] = droppedB,
                    ["a"] = EndState(a, since),
                    ["b"] = EndState(b, since),
                });
                return opened
                    ? $"open {seconds:0.000} s after the answer; a \"{PairOf(a)}\"; b \"{PairOf(b)}\""
                    : $"not open after {seconds:0.0} s (a closed {a.ClosedCode}, b closed {b.ClosedCode}); " +
                      $"candidates a [{string.Join(" ; ", candidatesA)}] b [{string.Join(" ; ", candidatesB)}]";
            });
            if (!opened) return;

            while (true)
            {
                string line;
                while (!commands.TryTake(out line, 1))
                {
                    if (commands.IsCompleted) return;
                    a.Pump();
                    b.Pump();
                }
                var words = line.Split(' ', StringSplitOptions.RemoveEmptyEntries);
                if (words.Length == 0) continue;
                var inv = System.Globalization.CultureInfo.InvariantCulture;
                switch (words[0])
                {
                    case "quit":
                        return;
                    case "echo" when words.Length > 2:
                        NatEcho(a, b, long.Parse(words[1], inv) * 1024 * 1024, double.Parse(words[2], inv));
                        break;
                    case "send" when words.Length > 2:
                        NatSend(a, b, long.Parse(words[1], inv) * 1024 * 1024, double.Parse(words[2], inv));
                        break;
                    case "watch" when words.Length > 2:
                        NatWatch(a, b, double.Parse(words[1], inv), words[2] == "busy");
                        break;
                    default:
                        Console.WriteLine("FAIL nat-command: unknown command '" + line + "'");
                        _failed++;
                        return;
                }
            }
        }
        finally
        {
            a?.Dispose();
            b?.Dispose();
        }
    }

    private static void NatEcho(End a, End b, long total, double limit)
    {
        Test("nat-echo", limit + 10, () =>
        {
            a.ResetTransfer();
            b.ResetTransfer();
            b.Echo = true;
            a.Total = total;
            a.SendStream = a.ReceiveStream = 21;
            var clock = Stopwatch.StartNew();
            var stall = new StallWatch();
            _waitingFor = $"{total} B from a, echoed by b";
            while (a.Received < total)
            {
                var any = a.Feed(HighWater) | a.Pump() | b.Pump();
                if (a.Closed || b.Closed) throw new Exception($"closed during the echo ({a.ClosedCode}/{b.ClosedCode}); {Diagnose()}");
                if (clock.Elapsed.TotalSeconds > limit) throw new TimeLimit($"echo not done in {limit} s; {Diagnose()}");
                Deadline();
                stall.Check(a.Sent + a.Received);
                if (!any) Thread.Sleep(1);
            }
            b.Echo = false;
            var seconds = clock.Elapsed.TotalSeconds;
            Equal(0, a.Mismatches, "echoed messages with wrong content");
            Equal(a.SentSum.Hex, a.ReceivedSum.Hex, "checksum of the echo");
            Equal(total / Message, (long)a.ReceivedMessages, "messages echoed");
            Emit(new Dictionary<string, object>
            {
                ["event"] = "echo", ["bytes"] = total, ["seconds"] = Math.Round(seconds, 3),
                ["mib_s"] = Math.Round(total / 1048576.0 / Math.Max(seconds, 1e-6), 2),
                ["checksum_sent"] = a.SentSum.Hex, ["checksum_echoed"] = a.ReceivedSum.Hex, ["mismatches"] = a.Mismatches,
                ["pair_a"] = PairOf(a), ["pair_b"] = PairOf(b),
            });
            return $"{total >> 20} MiB echoed in {seconds:0.00} s, every message compared, checksum {a.ReceivedSum.Hex} both ways";
        });
    }

    private static void NatSend(End a, End b, long total, double limit)
    {
        Test("nat-send", limit + 10, () =>
        {
            a.ResetTransfer();
            b.ResetTransfer();
            a.Total = total;
            a.SendStream = b.ReceiveStream = 22;
            var clock = Stopwatch.StartNew();
            var stall = new StallWatch();
            _waitingFor = $"{total} B from a to b";
            while (b.Received < total)
            {
                var any = a.Feed(HighWater) | a.Pump() | b.Pump();
                if (a.Closed || b.Closed) throw new Exception($"closed during the transfer ({a.ClosedCode}/{b.ClosedCode}); {Diagnose()}");
                if (clock.Elapsed.TotalSeconds > limit) throw new TimeLimit($"transfer not done in {limit} s; {Diagnose()}");
                Deadline();
                stall.Check(a.Sent + b.Received);
                if (!any) Thread.Sleep(1);
            }
            var seconds = clock.Elapsed.TotalSeconds;
            Equal(0, b.Mismatches, "messages with wrong content");
            Equal(a.SentSum.Hex, b.ReceivedSum.Hex, "checksum");
            Emit(new Dictionary<string, object>
            {
                ["event"] = "send", ["bytes"] = total, ["seconds"] = Math.Round(seconds, 3),
                ["mib_s"] = Math.Round(total / 1048576.0 / Math.Max(seconds, 1e-6), 3),
                ["checksum_sent"] = a.SentSum.Hex, ["checksum_received"] = b.ReceivedSum.Hex, ["mismatches"] = b.Mismatches,
            });
            return $"{total >> 20} MiB a to b in {seconds:0.0} s ({Rate(total, seconds)}), every message compared, checksum {b.ReceivedSum.Hex}";
        });
    }

    private static void NatWatch(End a, End b, double limit, bool busy)
    {
        Test("nat-watch", limit + 10, () =>
        {
            var since = a.Clock.Elapsed.TotalSeconds;
            a.ResetTransfer();
            b.ResetTransfer();
            if (busy)
            {
                a.Total = long.MaxValue / 2;
                a.SendStream = b.ReceiveStream = 23;
            }
            var sending = busy;
            var clock = Stopwatch.StartNew();
            _waitingFor = "both ends to notice the dead path";
            while (!(a.Closed && b.Closed) && clock.Elapsed.TotalSeconds < limit)
            {
                var any = a.Pump() | b.Pump();
                if (sending && !a.Closed)
                {
                    try
                    {
                        any |= a.Feed(HighWater);
                    }
                    catch (Exception)
                    {
                        sending = false; // refused once the connection is going away
                    }
                }
                Deadline();
                if (!any) Thread.Sleep(1);
            }
            Emit(new Dictionary<string, object>
            {
                ["event"] = "watch", ["mode"] = busy ? "busy" : "idle", ["limit_s"] = limit,
                ["a"] = EndState(a, since), ["b"] = EndState(b, since),
                ["sent_by_a"] = a.Sent, ["received_by_b"] = b.Received,
            });
            string Seen(End end) => end.Closed
                ? $"closed (reason {end.ClosedCode}) after {end.ClosedAt - since:0.0} s" +
                  (end.DisconnectedAt >= since ? $", 'disconnected' after {end.DisconnectedAt - since:0.0} s" : "")
                : end.DisconnectedAt >= since ? $"'disconnected' after {end.DisconnectedAt - since:0.0} s, not closed" : "noticed nothing";
            return $"{(busy ? "busy" : "idle")}: a {Seen(a)}; b {Seen(b)}";
        });
    }
}
