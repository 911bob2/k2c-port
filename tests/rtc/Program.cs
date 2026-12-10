// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Desktop tests of port/native/rtc (k2c_rtc.dll) through port/native/rtc/cs/RtcNative.cs (experiment E2 of
// docs/research/direct-path.md). Every connection binds to 127.0.0.1 and has no STUN server: only
// loopback candidates, nothing leaves this machine.
//   K2C.Rtc.Tests pair                     two connections in this process
//   K2C.Rtc.Tests kill                     against a second process that is then killed
//   K2C.Rtc.Tests chrome <chrome.exe> <peer.html>   against headless Chrome
//   K2C.Rtc.Tests peer                     (the second process of "kill"; not run by hand)
//   K2C.Rtc.Tests remote <offer|answer> <address|-> <MiB>   the PC's side against the game (k2c/rtc.py)
//   K2C.Rtc.Tests nat <stunA> <bindA> <stunB> <bindB> <open s>   two ends behind the NAT emulator
//                                          (NatProgram.cs; driven by k2c/suites/nat.py)
// Prints "ok <name>: <numbers>" or "FAIL <name>: why" per test and a summary; exit code 1 on failure.
// K2C_RTC_LIBRARY names the k2c_rtc.dll to load; K2C_RTC_TEST_MIB changes the 100 MiB per direction.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Net.WebSockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Threading;
using K2C.Mod.Net;

internal static partial class Program
{
    private const int Message = 65536;
    private const int HighWater = 1024 * 1024;
    private static readonly string Loopback = "127.0.0.1";
    private static long _total = 100L * 1024 * 1024;
    private static int _passed, _failed;

    private static int Main(string[] args)
    {
        var library = Environment.GetEnvironmentVariable("K2C_RTC_LIBRARY");
        if (!string.IsNullOrEmpty(library))
        {
            NativeLibrary.SetDllImportResolver(typeof(RtcNative).Assembly, (name, assembly, path) =>
                name == RtcNative.Library ? NativeLibrary.Load(library) : IntPtr.Zero);
        }
        if (int.TryParse(Environment.GetEnvironmentVariable("K2C_RTC_TEST_MIB"), out var mib) && mib > 0)
            _total = mib * 1024L * 1024L;
        var mode = args.Length > 0 ? args[0] : "";
        switch (mode)
        {
            case "pair": Pair(); break;
            case "kill": Kill(); break;
            case "peer": return Peer();
            case "chrome" when args.Length > 2: Chrome(args[1], args[2]); break;
            case "suspend" when args.Length > 2:
                // Test aid (disturbance suspend-native): stop the process args[1] for args[2] seconds.
                using (var target = Process.GetProcessById(int.Parse(args[1])))
                    Chromium.SuspendFor(target, double.Parse(args[2], System.Globalization.CultureInfo.InvariantCulture));
                return 0;
            case "remote" when args.Length > 3 && (args[1] == "offer" || args[1] == "answer") && int.TryParse(args[3], out var remoteMib) && remoteMib > 0:
                Remote(args[1], args[2], remoteMib * 1024L * 1024L);
                break;
            case "nat" when args.Length > 5 && double.TryParse(args[5], System.Globalization.NumberStyles.Float,
                                                                System.Globalization.CultureInfo.InvariantCulture, out var openLimit):
                Nat(args[1], args[2], args[3], args[4], openLimit);
                break;
            default:
                Console.WriteLine("usage: K2C.Rtc.Tests pair | kill | chrome <chrome.exe> <peer.html> | remote <offer|answer> <address|-> <MiB> | " +
                                  "nat <stunA> <bindA> <stunB> <bindB> <open s>");
                return 2;
        }
        Console.WriteLine($"summary: {_passed} passed, {_failed} failed");
        return _failed == 0 ? 0 : 1;
    }

    // ---- harness ---------------------------------------------------------------------------------
    //
    // Every test has a time limit of its own. A wait loop that passes it throws with a diagnosis:
    // what the test was waiting for and, for every live end of a connection (native ends and the
    // Chrome page), what it had sent, received and buffered and which event it was waiting for. A
    // test that does not come back to a wait loop at all (stuck inside a call) is reported by a
    // watchdog thread with the same diagnosis HungGrace seconds after its limit, and the program
    // then ends with exit code 1. Transfers also fail as "stalled" when no byte has moved in either
    // direction for StallSeconds, long before their limit: a stall never looks like a slow run.

    private const double HungGrace = 20;
    private static double _stallSeconds = 30;
    private static readonly object DiagnosisLock = new object();
    private static readonly List<Func<string>> Live = new List<Func<string>>();
    private static readonly Stopwatch TestClock = new Stopwatch();
    private static string _testName = "";
    private static double _testLimit;
    private static string _waitingFor = "";
    private static int _testGeneration;

    private sealed class TimeLimit : Exception
    {
        public TimeLimit(string message) : base(message)
        {
        }
    }

    private static void Test(string name, double limit, Func<string> body)
    {
        _testName = name;
        _testLimit = limit;
        _waitingFor = "";
        TestClock.Restart();
        var generation = Interlocked.Increment(ref _testGeneration);
        using (new Timer(_ => Hung(generation), null, TimeSpan.FromSeconds(limit + HungGrace), Timeout.InfiniteTimeSpan))
        {
            try
            {
                var detail = body();
                _passed++;
                Console.WriteLine("ok " + name + (string.IsNullOrEmpty(detail) ? "" : ": " + detail));
            }
            catch (Exception error)
            {
                _failed++;
                Console.WriteLine("FAIL " + name + ": " + (error is TimeLimit ? "" : error.GetType().Name + ": ") + error.Message);
            }
            Interlocked.Increment(ref _testGeneration);
        }
        Console.Out.Flush();
    }

    /// <summary>The watchdog: the test is stuck in a call. Report and end the program.</summary>
    private static void Hung(int generation)
    {
        if (Volatile.Read(ref _testGeneration) != generation) return;
        Console.WriteLine($"FAIL {_testName}: hung: not back in a wait loop {HungGrace:0} s after its limit of {_testLimit:0} s " +
                          $"(stuck inside a call); {Diagnose()}");
        Console.WriteLine($"summary: {_passed} passed, {_failed + 1} failed");
        Console.Out.Flush();
        Environment.Exit(1);
    }

    /// <summary>Register a description of one side for the diagnosis; dispose to remove it.</summary>
    private static IDisposable Watch(Func<string> describe)
    {
        lock (DiagnosisLock) Live.Add(describe);
        return new Unwatch(describe);
    }

    private sealed class Unwatch : IDisposable
    {
        private Func<string> _describe;
        public Unwatch(Func<string> describe) => _describe = describe;

        public void Dispose()
        {
            if (_describe == null) return;
            lock (DiagnosisLock) Live.Remove(_describe);
            _describe = null;
        }
    }

    /// <summary>What the test waits for and the state of every live side. Safe from any thread.</summary>
    private static string Diagnose()
    {
        var parts = new List<string> { $"{TestClock.Elapsed.TotalSeconds:0.0} s into the test, waiting for: {(_waitingFor.Length > 0 ? _waitingFor : "?")}" };
        List<Func<string>> sides;
        lock (DiagnosisLock) sides = Live.ToList();
        foreach (var side in sides)
        {
            try
            {
                parts.Add(side());
            }
            catch (Exception error)
            {
                parts.Add("(a side could not be described: " + error.Message + ")");
            }
        }
        return string.Join("; ", parts);
    }

    /// <summary>Throws the diagnosis once the test's time limit has passed. Every wait loop calls it.</summary>
    private static void Deadline()
    {
        if (TestClock.Elapsed.TotalSeconds > _testLimit)
            throw new TimeLimit($"time limit of {_testLimit:0} s passed; {Diagnose()}");
    }

    /// <summary>Throws "stalled" when progress() has not changed for StallSeconds.</summary>
    private sealed class StallWatch
    {
        private long _last = long.MinValue;
        private readonly Stopwatch _since = Stopwatch.StartNew();

        public void Check(long progress)
        {
            if (progress != _last)
            {
                _last = progress;
                _since.Restart();
                return;
            }
            if (_since.Elapsed.TotalSeconds > _stallSeconds)
                throw new TimeLimit($"stalled: no byte moved in either direction for {_stallSeconds:0} s; {Diagnose()}");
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

    /// <summary>Pump the ends until done() or the time is up (then throw with what and the diagnosis).</summary>
    private static double WaitFor(Func<bool> done, double seconds, string what, params End[] ends)
    {
        var clock = Stopwatch.StartNew();
        _waitingFor = what;
        while (!done())
        {
            var any = false;
            foreach (var end in ends) any |= end.Pump();
            if (clock.Elapsed.TotalSeconds > seconds) throw new TimeLimit($"{what}: not within {seconds} s; {Diagnose()}");
            Deadline();
            if (!any) Thread.Sleep(1);
        }
        return clock.Elapsed.TotalSeconds;
    }

    // ---- disturbances (to reproduce stalls; K2C_RTC_TEST_DISTURB) ----------------------------------
    //
    // Comma-separated, applied once to the first big transfer of a run (transfer-native or
    // chrome-transfer) when a quarter of it has passed:
    //   pause-native=S    the native side's loop sleeps S seconds (nothing polled, nothing sent)
    //   slow-native=MS    the native side's loop sleeps MS milliseconds per round from then on
    //   suspend-native=S  this whole process (library threads too) is suspended S seconds from outside
    //   pause-page=S      the page's main thread is kept busy S seconds (k2c.block)
    //   throttle=N        Chrome slows the page's main thread N times (Emulation.setCPUThrottlingRate)
    //   suspend-chrome=S  every Chrome process is suspended S seconds (as an overloaded PC may do)
    //   flicker=MS        with suspend-chrome: suspended MS ms, running MS ms, again and again
    //   freeze-page=S     the page is frozen S seconds (Page.setWebLifecycleState), its tasks held
    //   stall=S           the stall detector's window (default 30 s)

    private static readonly Dictionary<string, double> Disturb = ParseDisturb();
    private static bool _disturbed;

    private static Dictionary<string, double> ParseDisturb()
    {
        var found = new Dictionary<string, double>();
        foreach (var item in (Environment.GetEnvironmentVariable("K2C_RTC_TEST_DISTURB") ?? "").Split(',', StringSplitOptions.RemoveEmptyEntries))
        {
            var pair = item.Split('=', 2);
            found[pair[0].Trim()] = pair.Length > 1 && double.TryParse(pair[1], System.Globalization.NumberStyles.Float,
                System.Globalization.CultureInfo.InvariantCulture, out var value) ? value : 1;
        }
        if (found.TryGetValue("stall", out var stall)) _stallSeconds = stall;
        return found;
    }

    private static double Disturbance(string name) => Disturb.TryGetValue(name, out var value) ? value : 0;

    /// <summary>Apply the disturbances once, at a quarter of the first big transfer. Returns the per-round delay (ms).</summary>
    private static int Disturbing(long done, long total, Chromium chrome)
    {
        if (Disturb.Count == 0 || done < total / 4) return 0;
        if (!_disturbed)
        {
            _disturbed = true;
            Console.WriteLine($"  disturbing at {done >> 20} MiB: {string.Join(", ", Disturb.Select(p => p.Key + "=" + p.Value))}");
            if (chrome != null && Disturbance("throttle") > 0)
                chrome.Page.Call("Emulation.setCPUThrottlingRate", new { rate = Disturbance("throttle") });
            if (chrome != null && Disturbance("pause-page") > 0)
                chrome.Page.Eval($"k2c.block({(int)(Disturbance("pause-page") * 1000)})");
            if (chrome != null && Disturbance("suspend-chrome") > 0)
                chrome.Suspend(Disturbance("suspend-chrome"), Disturbance("flicker"));
            if (chrome != null && Disturbance("freeze-page") > 0)
                chrome.Freeze(Disturbance("freeze-page"));
            if (Disturbance("pause-native") > 0)
                Thread.Sleep(TimeSpan.FromSeconds(Disturbance("pause-native")));
            if (Disturbance("suspend-native") > 0)
            {
                // The whole process, libdatachannel's threads too, stopped from outside.
                var info = Self("suspend");
                info.RedirectStandardInput = info.RedirectStandardOutput = false;
                info.ArgumentList.Add(Environment.ProcessId.ToString());
                info.ArgumentList.Add(Disturbance("suspend-native").ToString(System.Globalization.CultureInfo.InvariantCulture));
                Process.Start(info)?.Dispose();
            }
        }
        return (int)Disturbance("slow-native");
    }

    // ---- data -----------------------------------------------------------------------------------

    /// <summary>Message index of stream: 32-bit words of xorshift32 (peer.html's fill does the same).</summary>
    private static void Fill(byte[] buffer, int count, int stream, int index)
    {
        var x = unchecked((uint)(stream * 0x01000193 + index + 1));
        if (x == 0) x = 1;
        var words = MemoryMarshal.Cast<byte, uint>(buffer.AsSpan(0, count));
        for (var j = 0; j < words.Length; j++)
        {
            x ^= x << 13;
            x ^= x >> 17;
            x ^= x << 5;
            words[j] = x;
        }
    }

    /// <summary>Two 32-bit lanes over a stream's words (peer.html's Checksum does the same).</summary>
    private sealed class Checksum
    {
        private uint _a = 2166136261, _b;

        public void Add(ReadOnlySpan<byte> data)
        {
            uint a = _a, b = _b;
            foreach (var w in MemoryMarshal.Cast<byte, uint>(data))
            {
                a = unchecked((a ^ w) * 16777619u);
                b = unchecked((b + w) * 0x9E3779B1u + 1u);
            }
            _a = a;
            _b = b;
        }

        public string Hex => _a.ToString("x8") + _b.ToString("x8");
    }

    // ---- one end of a connection ------------------------------------------------------------------

    private sealed class End : IDisposable
    {
        public readonly string Name;
        public RtcConnection C;
        public string Description;
        public int DescriptionCode;
        public bool Open, Closed;
        public int ClosedCode = -1;
        public readonly Stopwatch Clock = Stopwatch.StartNew();
        public double OpenedAt = -1, ClosedAt = -1, DisconnectedAt = -1;
        public readonly List<string> Errors = new List<string>();
        public readonly List<int> ErrorCodes = new List<int>();
        public readonly List<int> States = new List<int>();
        public readonly List<string> Texts = new List<string>();
        public int LowEvents;
        // transfer
        public long Total;
        public int SendStream, ReceiveStream;
        public bool Echo;
        public long Sent, Received;
        public int SentMessages, ReceivedMessages, Mismatches;
        public Checksum SentSum = new Checksum(), ReceivedSum = new Checksum();
        private readonly byte[] _out = new byte[Message];
        private readonly byte[] _expected = new byte[Message];
        // for the diagnosis (read from the watchdog thread too: no native call there)
        public long LastBuffered = -1;
        public double LastEventAt = -1, LastSendAt = -1;
        public int Events;
        public string SendWait = "";
        private readonly IDisposable _watch;

        private End(string name, RtcConnection connection)
        {
            Name = name;
            C = connection;
            _watch = Watch(Describe);
        }

        /// <summary>One line for the diagnosis: what this end did and what it waits for.</summary>
        public string Describe()
        {
            var now = Clock.Elapsed.TotalSeconds;
            string Ago(double at) => at < 0 ? "never" : $"{now - at:0.0} s ago";
            var state = Closed ? $"closed (reason {ClosedCode})" : Open ? "open" : "not open";
            var errors = Errors.Count > 0 ? $", errors [{string.Join(" | ", Errors.Take(3))}]" : "";
            var transfer = Total > 0
                ? $", sent {Sent} of {Total} B ({SentMessages} messages, last {Ago(LastSendAt)}), received {Received} B " +
                  $"({ReceivedMessages} messages), buffered {LastBuffered} B when last asked, " +
                  $"{(Sent < Total ? "sender waits for " + (SendWait.Length > 0 ? SendWait : "its next turn") : "sender done")}"
                : "";
            return $"native '{Name}': {state}{transfer}, {Events} events (last {Ago(LastEventAt)}), {LowEvents} buffered-low{errors}";
        }

        public static End Create(string name, string stun = null, string bind = null)
        {
            var connection = RtcConnection.Create(stun, bind ?? Loopback, 0, 0, out var error);
            if (connection == null) throw new Exception($"{name}: create failed ({RtcNative.ErrorName(error)})");
            return new End(name, connection);
        }

        /// <summary>Start a new transfer: counters, checksums and message indexes from zero.</summary>
        public void ResetTransfer()
        {
            Total = Sent = Received = 0;
            SentMessages = ReceivedMessages = Mismatches = 0;
            SentSum = new Checksum();
            ReceivedSum = new Checksum();
            SendWait = "";
        }

        /// <summary>Take every queued event; true if there was one.</summary>
        public bool Pump()
        {
            if (C == null) return false;
            var any = false;
            while (C.Poll(out var e))
            {
                any = true;
                Events++;
                LastEventAt = Clock.Elapsed.TotalSeconds;
                switch (e.Kind)
                {
                    case RtcNative.EvDescription:
                        Description = C.Text(e);
                        DescriptionCode = e.Code;
                        break;
                    case RtcNative.EvOpen:
                        Open = true;
                        OpenedAt = Clock.Elapsed.TotalSeconds;
                        break;
                    case RtcNative.EvClosed:
                        Closed = true;
                        ClosedCode = e.Code;
                        ClosedAt = Clock.Elapsed.TotalSeconds;
                        break;
                    case RtcNative.EvError:
                        Errors.Add(C.Text(e));
                        ErrorCodes.Add(e.Code);
                        break;
                    case RtcNative.EvBufferedLow:
                        LowEvents++;
                        break;
                    case RtcNative.EvState:
                        States.Add(e.Code);
                        if (e.Code == 3 && DisconnectedAt < 0) DisconnectedAt = Clock.Elapsed.TotalSeconds;
                        break;
                    case RtcNative.EvMessage:
                        OnMessage(e);
                        break;
                }
            }
            return any;
        }

        private void OnMessage(RtcEvent e)
        {
            if (e.Code == 1)
            {
                Texts.Add(C.Text(e));
                return;
            }
            var data = new ReadOnlySpan<byte>(C.Data, 0, e.Size);
            if (Echo)
            {
                Array.Copy(C.Data, _out, e.Size);
                var result = C.Send(_out, e.Size);
                if (result != RtcNative.Ok) Errors.Add("echo send: " + RtcNative.ErrorName(result));
                return;
            }
            Fill(_expected, e.Size, ReceiveStream, ReceivedMessages);
            if (e.Size != Message || !data.SequenceEqual(new ReadOnlySpan<byte>(_expected, 0, e.Size))) Mismatches++;
            ReceivedSum.Add(data);
            Received += e.Size;
            ReceivedMessages++;
        }

        /// <summary>Send while the buffered amount is under the high water mark; true if something went.</summary>
        public bool Feed(int highWater)
        {
            var any = false;
            while (Sent < Total)
            {
                var buffered = C.Buffered();
                LastBuffered = buffered;
                if (buffered < 0) throw new Exception($"{Name}: buffered {RtcNative.ErrorName(buffered)}");
                if (buffered >= highWater)
                {
                    SendWait = $"buffered < {highWater} B (polled)";
                    break;
                }
                Fill(_out, Message, SendStream, SentMessages);
                var result = C.Send(_out, Message);
                if (result == RtcNative.EFull)
                {
                    SendWait = "room in the send buffer (send said full)";
                    break;
                }
                if (result != RtcNative.Ok)
                {
                    Pump(); // take the events that say why (an overflow, a close)
                    throw new Exception($"{Name}: send {RtcNative.ErrorName(result)}; {Diagnose()}");
                }
                SentSum.Add(_out);
                Sent += Message;
                SentMessages++;
                LastSendAt = Clock.Elapsed.TotalSeconds;
                SendWait = "";
                any = true;
            }
            return any;
        }

        public void Dispose()
        {
            _watch.Dispose();
            C?.Dispose();
            C = null;
        }
    }

    private static int CandidateCount(string sdp, out bool onlyLoopback)
    {
        var lines = sdp.Split('\n').Select(l => l.Trim()).Where(l => l.StartsWith("a=candidate:")).ToList();
        onlyLoopback = lines.All(l => l.Contains(" " + Loopback + " "));
        return lines.Count;
    }

    /// <summary>Offer from a, answer from b, both open.</summary>
    private static double ConnectNative(End a, End b)
    {
        Equal(RtcNative.Ok, a.C.Offer(), "offer");
        WaitFor(() => a.Description != null, 10, "offer description", a, b);
        Equal(RtcNative.Ok, b.C.SetRemote(a.Description, true), "set remote offer");
        WaitFor(() => b.Description != null, 10, "answer description", a, b);
        Equal(RtcNative.Ok, a.C.SetRemote(b.Description, false), "set remote answer");
        return WaitFor(() => a.Open && b.Open, 15, "channel open", a, b);
    }

    /// <summary>total bytes each way between two ends in this process; returns seconds.</summary>
    private static double Transfer(End a, End b, long total, double seconds)
    {
        a.Total = b.Total = total;
        a.SendStream = b.ReceiveStream = 1;
        b.SendStream = a.ReceiveStream = 2;
        var clock = Stopwatch.StartNew();
        var stall = new StallWatch();
        _waitingFor = $"{total} B each way between '{a.Name}' and '{b.Name}'";
        while (a.Received < total || b.Received < total)
        {
            var any = a.Feed(HighWater) | b.Feed(HighWater) | a.Pump() | b.Pump();
            if (a.Closed || b.Closed) throw new Exception($"closed during the transfer ({a.ClosedCode}/{b.ClosedCode}); {Diagnose()}");
            if (clock.Elapsed.TotalSeconds > seconds)
                throw new TimeLimit($"transfer not done in {seconds} s; {Diagnose()}");
            Deadline();
            stall.Check(a.Sent + a.Received + b.Sent + b.Received);
            var delay = Disturbing(a.Received + b.Received, 2 * total, null);
            if (delay > 0) Thread.Sleep(delay);
            else if (!any) Thread.Yield();
        }
        return clock.Elapsed.TotalSeconds;
    }

    private static string Rate(long bytes, double seconds) =>
        $"{bytes / 1048576.0 / Math.Max(seconds, 1e-6):0.0} MiB/s";

    // ---- two connections in one process ------------------------------------------------------------

    private static void Pair()
    {
        Test("limits", 10, () =>
        {
            Equal(RtcNative.AbiVersion, RtcNative.Version(), "version");
            Equal(RtcNative.MaxMessage, RtcNative.Limits(RtcNative.LimitMessage), "message");
            Equal(RtcNative.MaxSdp, RtcNative.Limits(RtcNative.LimitSdp), "sdp");
            Equal(RtcNative.EInvalid, RtcNative.Limits(99), "unknown limit");
            return $"abi {RtcNative.Version()}, {RtcNative.Limits(RtcNative.LimitConnections)} connections, " +
                   $"message {RtcNative.Limits(RtcNative.LimitMessage)} B, queue {RtcNative.Limits(RtcNative.LimitQueuedBytes) >> 20} MiB / " +
                   $"{RtcNative.Limits(RtcNative.LimitQueuedEvents)} events, send buffer {RtcNative.Limits(RtcNative.LimitBuffered) >> 20} MiB";
        });

        Test("refusals", 30, () =>
        {
            var buffer = new byte[16];
            Equal(RtcNative.EInvalid, RtcNative.Next(12345, buffer, buffer.Length, out _, out _), "next on an unknown handle");
            Equal(RtcNative.EInvalid, RtcNative.Destroy(-3), "destroy of a bad handle");
            Equal(RtcNative.EInvalid, RtcNative.Create(RtcNative.Utf8z("turn:example.org"), null, 0, 0, 0), "a TURN server");
            Equal(RtcNative.EInvalid, RtcNative.Create(RtcNative.Utf8z("stun:a,stun:b,stun:c,stun:d,stun:e"), null, 0, 0, 0), "five STUN servers");
            Equal(RtcNative.EInvalid, RtcNative.Create(null, null, 0, 0, 1), "unknown flags");
            Equal(RtcNative.EInvalid, RtcNative.Create(null, null, 9000, 8000, 0), "port range backwards");
            using (var end = End.Create("r"))
            {
                var h = end.C.Handle;
                Equal(RtcNative.EState, end.C.SetRemote("v=0\r\n", false), "answer before an offer");
                Equal(RtcNative.EState, end.C.Send(new byte[4], 4), "send before open");
                Equal(RtcNative.EInvalid, end.C.Send(new byte[4], 0), "empty message");
                Equal(RtcNative.ETooLarge, RtcNative.Send(h, new byte[Message + 1], Message + 1), "message of 65537 bytes");
                Equal(RtcNative.ETooLarge, end.C.SetRemote(new string('a', RtcNative.MaxSdp + 1), true), "description over 16 KiB");
                Equal(RtcNative.ETooLarge, RtcNative.SetRemote(h, RtcNative.Utf8z(new string('a', RtcNative.MaxSdp + 1)), RtcNative.Utf8z("offer")), "description over 16 KiB (native check)");
                Equal(RtcNative.EInvalid, RtcNative.SetRemote(h, RtcNative.Utf8z("v=0"), RtcNative.Utf8z("pranswer")), "unknown type");
                Equal(RtcNative.EFailed, end.C.SetRemote("this is not a session description", true), "garbage offer");
                Equal(RtcNative.EState, end.C.Offer(), "offer after taking an offer");
                Equal(RtcNative.EInvalid, RtcNative.Next(h, null, 10, out _, out _), "null buffer with a capacity");
                end.Dispose();
                Equal(RtcNative.EInvalid, RtcNative.Next(h, buffer, buffer.Length, out _, out _), "next after destroy");
                Equal(RtcNative.EInvalid, RtcNative.Destroy(h), "second destroy");
            }
            return "bad handles, arguments and states refused with the documented codes";
        });

        Test("connection-limit", 60, () =>
        {
            var max = RtcNative.Limits(RtcNative.LimitConnections);
            var ends = new List<End>();
            try
            {
                for (var i = 0; i < max; i++) ends.Add(End.Create("c" + i));
                Equal(RtcNative.ELimit, RtcNative.Create(null, RtcNative.Utf8z(Loopback), 0, 0, 0), "one connection too many");
                var stale = ends[0].C.Handle;
                ends[0].Dispose();
                ends[0] = End.Create("again");
                Check(ends[0].C.Handle != stale, "a reused slot got the same handle");
                Equal(RtcNative.EInvalid, RtcNative.Buffered(stale), "the old handle of a reused slot");
            }
            finally
            {
                foreach (var end in ends) end.Dispose();
            }
            return $"{max} at once, the next refused; a reused slot gets a new handle";
        });

        End a = null, b = null;
        Test("open-native", 40, () =>
        {
            a = End.Create("a");
            b = End.Create("b");
            var seconds = ConnectNative(a, b);
            var offered = CandidateCount(a.Description, out var offerLoopback);
            var answered = CandidateCount(b.Description, out var answerLoopback);
            Check(offered > 0 && answered > 0, "a description without candidates");
            Check(offerLoopback && answerLoopback, "a candidate other than 127.0.0.1");
            Equal(RtcNative.SdpOffer, a.DescriptionCode, "offer code");
            Equal(RtcNative.SdpAnswer, b.DescriptionCode, "answer code");
            Check(a.Description.Contains("a=max-message-size:65537"), "offer does not announce max-message-size 65537");
            var pair = a.C.SelectedPair();
            Check(pair != null && pair.Contains(Loopback), "no selected pair on loopback");
            return $"open {seconds:0.000} s after the answer; offer {a.Description.Length} B / answer {b.Description.Length} B, " +
                   $"{offered}+{answered} candidates, all {Loopback}; pair \"{pair.Replace('\n', '|')}\"";
        });

        Test("transfer-native", 620, () =>
        {
            Check(a != null && a.Open && b.Open, "not open");
            var seconds = Transfer(a, b, _total, 600);
            Equal(0, a.Mismatches + b.Mismatches, "messages with wrong content");
            Equal(a.SentSum.Hex, b.ReceivedSum.Hex, "checksum a to b");
            Equal(b.SentSum.Hex, a.ReceivedSum.Hex, "checksum b to a");
            Equal(_total / Message, (long)b.ReceivedMessages, "messages a to b");
            return $"{_total >> 20} MiB each way in {_total / Message} messages of {Message} B, both directions at once, " +
                   $"{seconds:0.00} s ({Rate(_total, seconds)} each way); checksums a->b {b.ReceivedSum.Hex}, " +
                   $"b->a {a.ReceivedSum.Hex} equal; backpressure at {HighWater >> 10} KiB buffered";
        });

        Test("close-native", 20, () =>
        {
            Check(a != null && a.Open, "not open");
            var start = b.Clock.Elapsed.TotalSeconds;
            Equal(RtcNative.Ok, a.C.Close(), "close");
            WaitFor(() => a.Closed && b.Closed, 10, "both closed", a, b);
            Equal(RtcNative.ClosedLocal, a.ClosedCode, "closing side's reason");
            Equal(RtcNative.ClosedChannel, b.ClosedCode, "other side's reason");
            Equal(RtcNative.EState, a.C.Send(new byte[4], 4), "send after close");
            var after = b.ClosedAt - start;
            a.Dispose();
            b.Dispose();
            return $"the other side's EV_CLOSED {after * 1000:0} ms after k2c_rtc_close";
        });

        Test("destroy-native", 40, () =>
        {
            using var c = End.Create("c");
            using var d = End.Create("d");
            ConnectNative(c, d);
            var start = d.Clock.Elapsed.TotalSeconds;
            var clock = Stopwatch.StartNew();
            c.Dispose();
            var destroy = clock.Elapsed.TotalMilliseconds;
            WaitFor(() => d.Closed, 10, "closed after the peer's destroy", d);
            return $"k2c_rtc_destroy took {destroy:0} ms; the other side's EV_CLOSED (reason {d.ClosedCode}) " +
                   $"{(d.ClosedAt - start) * 1000:0} ms after it";
        });

        Test("overflow-bytes", 180, () =>
        {
            // d is never polled while c sends 48 MiB: d's queue must stop at 32 MiB and fault.
            using var c = End.Create("c");
            using var d = End.Create("d");
            ConnectNative(c, d);
            var memory = Process.GetCurrentProcess();
            memory.Refresh();
            var before = memory.PrivateMemorySize64;
            c.Total = 48L * 1024 * 1024;
            c.SendStream = 3;
            var clock = Stopwatch.StartNew();
            _waitingFor = "48 MiB sent and the send buffer empty";
            while (c.Sent < c.Total || c.C.Buffered() > 0)
            {
                if (!(c.Feed(HighWater) | c.Pump())) Thread.Sleep(1);
                if (clock.Elapsed.TotalSeconds > 120) throw new TimeLimit($"sending 48 MiB took over 120 s; {Diagnose()}");
                Deadline();
            }
            Thread.Sleep(500);
            memory.Refresh();
            var grown = (memory.PrivateMemorySize64 - before) >> 20;
            d.ReceiveStream = 3;
            d.Pump();
            Check(d.Received <= RtcNative.Limits(RtcNative.LimitQueuedBytes), $"{d.Received} bytes queued, over the bound");
            Check(d.ErrorCodes.Contains(RtcNative.ErrOverflow), "no overflow error");
            Check(d.Closed && d.ClosedCode == RtcNative.ClosedOverflow, $"closed {d.Closed} reason {d.ClosedCode}");
            Equal(0, d.Mismatches, "queued messages with wrong content");
            var start = c.Clock.Elapsed.TotalSeconds;
            WaitFor(() => c.Closed, 15, "the sender sees the faulted side close", c, d);
            return $"48 MiB sent, receiver not polled: {d.Received >> 20} MiB ({d.ReceivedMessages} messages) kept intact, " +
                   $"then EV_ERROR overflow and EV_CLOSED overflow; process grew {grown} MiB; the sender's EV_CLOSED " +
                   $"{(c.ClosedAt - start) * 1000:0} ms after the receiver's next call";
        });

        Test("overflow-events", 120, () =>
        {
            using var c = End.Create("c");
            using var d = End.Create("d");
            ConnectNative(c, d);
            var small = new byte[16];
            var limit = RtcNative.Limits(RtcNative.LimitQueuedEvents);
            var sent = 0;
            var clock = Stopwatch.StartNew();
            _waitingFor = $"{limit + 1000} small messages sent";
            while (sent < limit + 1000)
            {
                var result = c.C.Send(small, small.Length);
                if (result == RtcNative.Ok) sent++;
                else if (result != RtcNative.EFull) throw new Exception("send " + RtcNative.ErrorName(result));
                c.Pump();
                if (clock.Elapsed.TotalSeconds > 60) throw new TimeLimit($"sending took over 60 s ({sent} sent); {Diagnose()}");
                Deadline();
            }
            WaitFor(() => c.C.Buffered() == 0, 30, "send buffer drained", c);
            Thread.Sleep(500);
            var messages = 0;
            while (d.C.Poll(out var e))
            {
                if (e.Kind == RtcNative.EvMessage) messages++;
                if (e.Kind == RtcNative.EvError) d.ErrorCodes.Add(e.Code);
                if (e.Kind == RtcNative.EvClosed) d.ClosedCode = e.Code;
            }
            Check(messages <= limit, $"{messages} messages queued, over the bound of {limit} events");
            Check(d.ErrorCodes.Contains(RtcNative.ErrOverflow), "no overflow error");
            Equal(RtcNative.ClosedOverflow, d.ClosedCode, "closed reason");
            return $"{sent} messages of 16 B, receiver not polled: {messages} queued (bound {limit} events), then overflow";
        });

        Test("buffered-low-at-the-bound", 120, () =>
        {
            // EV_BUFFERED_LOW is the wake-up of a sender that got E_FULL. It must arrive even when
            // the event queue is exactly at its bound (an earlier shim dropped it there, and the
            // threshold is crossed only once: the sender would have waited for good).
            using var c = End.Create("c");
            using var d = End.Create("d");
            ConnectNative(c, d);
            Thread.Sleep(300);
            c.Pump();
            d.Pump();
            var limit = RtcNative.Limits(RtcNative.LimitQueuedEvents);
            var small = new byte[16];
            var sent = 0;
            _waitingFor = $"{limit} small messages from c to d, which is not polled";
            while (sent < limit)
            {
                var result = c.C.Send(small, small.Length);
                if (result == RtcNative.Ok) sent++;
                else if (result != RtcNative.EFull) throw new Exception("send " + RtcNative.ErrorName(result));
                c.Pump();
                Deadline();
            }
            WaitFor(() => c.C.Buffered() == 0, 30, "c's send buffer drained", c);
            Thread.Sleep(500);
            // d's queue now holds exactly `limit` events. d sends until data waits in its send
            // buffer (what SCTP takes at once is not counted as buffered) and lets it drain to the
            // threshold (0) while its queue is full. Sending takes no event.
            var big = new byte[Message];
            var bigSent = 0;
            var peak = 0;
            while (bigSent < 200 && peak < 1024 * 1024)
            {
                Equal(RtcNative.Ok, d.C.Send(big, big.Length), "d's send");
                bigSent++;
                peak = Math.Max(peak, d.C.Buffered());
            }
            Check(peak > 0, $"setup: {bigSent} messages of 64 KiB never waited in d's send buffer");
            WaitFor(() => d.C.Buffered() == 0, 30, "d's send buffer drained", c);
            Thread.Sleep(300);
            int messages = 0, lows = 0, errors = 0, closed = 0;
            while (d.C.Poll(out var e))
            {
                if (e.Kind == RtcNative.EvMessage) messages++;
                if (e.Kind == RtcNative.EvBufferedLow) lows++;
                if (e.Kind == RtcNative.EvError) errors++;
                if (e.Kind == RtcNative.EvClosed) closed++;
            }
            Check(errors == 0 && closed == 0, $"setup: d's queue overflowed ({messages} messages): another event was queued");
            Equal(limit, messages, "messages queued");
            Check(lows >= 1, $"no EV_BUFFERED_LOW with the queue at its bound of {limit} events: the wake-up was lost");
            return $"{limit} events queued (the bound), then d sent {bigSent} messages of 64 KiB ({peak} B buffered at most) " +
                   $"and they drained: EV_BUFFERED_LOW still queued ({lows})";
        });

        a?.Dispose();
        b?.Dispose();
    }

    // ---- against a second process that is killed ------------------------------------------------

    private static ProcessStartInfo Self(string mode)
    {
        var path = Environment.ProcessPath;
        var info = new ProcessStartInfo(path) { UseShellExecute = false, RedirectStandardInput = true, RedirectStandardOutput = true };
        if (Path.GetFileNameWithoutExtension(path).Equals("dotnet", StringComparison.OrdinalIgnoreCase))
            info.ArgumentList.Add(typeof(Program).Assembly.Location);
        info.ArgumentList.Add(mode);
        return info;
    }

    /// <summary>The second process: answers the offer it reads, then echoes every message until killed.</summary>
    private static int Peer()
    {
        var line = Console.ReadLine();
        if (line == null || !line.StartsWith("offer ")) return 3;
        using var end = End.Create("peer");
        end.Echo = true;
        if (end.C.SetRemote(Encoding.UTF8.GetString(Convert.FromBase64String(line.Substring(6))), true) != RtcNative.Ok) return 4;
        // Bounded too: the parent kills this process within a minute; ten minutes means it is gone.
        var clock = Stopwatch.StartNew();
        while (end.Description == null && clock.Elapsed.TotalSeconds < 60) if (!end.Pump()) Thread.Sleep(1);
        if (end.Description == null) return 5;
        Console.WriteLine("answer " + Convert.ToBase64String(Encoding.UTF8.GetBytes(end.Description)));
        Console.Out.Flush();
        while (!end.Closed && clock.Elapsed.TotalMinutes < 10) if (!end.Pump()) Thread.Sleep(1);
        return 0;
    }

    private static void Kill()
    {
        Test("kill-native-peer", 180, () =>
        {
            using var child = Process.Start(Self("peer"));
            using var a = End.Create("parent");
            try
            {
                Equal(RtcNative.Ok, a.C.Offer(), "offer");
                WaitFor(() => a.Description != null, 10, "offer description", a);
                child.StandardInput.WriteLine("offer " + Convert.ToBase64String(Encoding.UTF8.GetBytes(a.Description)));
                child.StandardInput.Flush();
                var reply = child.StandardOutput.ReadLineAsync();
                if (!reply.Wait(15000) || reply.Result == null || !reply.Result.StartsWith("answer "))
                    throw new Exception("no answer from the second process");
                Equal(RtcNative.Ok, a.C.SetRemote(Encoding.UTF8.GetString(Convert.FromBase64String(reply.Result.Substring(7))), false), "set answer");
                WaitFor(() => a.Open, 15, "open", a);
                // 1 MiB out and back, then the other process dies without closing anything.
                a.Total = 1024 * 1024;
                a.SendStream = a.ReceiveStream = 5;
                WaitFor(() => { a.Feed(HighWater); return a.Received >= a.Total; }, 30, "echo of 1 MiB", a);
                Equal(0, a.Mismatches, "echoed messages with wrong content");
                var killedAt = a.Clock.Elapsed.TotalSeconds;
                child.Kill(true);
                child.WaitForExit(10000);
                WaitFor(() => a.Closed, 90, "EV_CLOSED after the peer process was killed", a);
                var closed = a.ClosedAt - killedAt;
                var disconnected = a.DisconnectedAt >= 0 ? $"{a.DisconnectedAt - killedAt:0.0} s" : "never";
                Check(closed < 60, $"EV_CLOSED only after {closed:0.0} s");
                return $"1 MiB echoed, then the peer process killed: state 'disconnected' after {disconnected}, " +
                       $"EV_CLOSED (reason {a.ClosedCode}) after {closed:0.0} s; states seen {string.Join(",", a.States)}";
            }
            finally
            {
                if (!child.HasExited) child.Kill(true);
            }
        });
    }

    // ---- the other side for the game (experiment E3) ----------------------------------------------
    //
    // K2C.Rtc.Tests remote <offer|answer> <address|-> <MiB>
    // Plays the PC's side against the game, which is driven through its automation channel by the
    // caller (k2c/rtc.py). Lines on stdin/stdout, descriptions in base64:
    //   offer:  prints "offer <b64>", reads "answer <b64>"
    //   answer: reads "offer <b64>", prints "answer <b64>"
    // then waits for the channel, reads "echo", sends <MiB> in 64 KiB messages and expects every one
    // back (the game echoes), compared message by message and by checksum; then reads "close-wait"
    // and waits for the game's close. <address> replaces 127.0.0.1 in the candidates this side hands out
    // (10.0.2.2 for the emulator, where that is the PC's loopback); "-" keeps them.

    private static string RewriteCandidates(string sdp, string address)
    {
        if (string.IsNullOrEmpty(address) || address == "-") return sdp;
        var output = new StringBuilder();
        foreach (var raw in sdp.Split('\n'))
        {
            var line = raw.TrimEnd('\r');
            if (line.Length == 0) continue;
            if (line.StartsWith("a=candidate:") || line.StartsWith("c=IN IP4 "))
                line = line.Replace(" " + Loopback + " ", " " + address + " ").Replace("c=IN IP4 " + Loopback, "c=IN IP4 " + address);
            output.Append(line).Append("\r\n");
        }
        return output.ToString();
    }

    private static string ReadLine(double seconds, string what)
    {
        _waitingFor = what;
        var line = Console.In.ReadLineAsync();
        if (!line.Wait(TimeSpan.FromSeconds(seconds))) throw new TimeLimit($"{what}: nothing within {seconds} s; {Diagnose()}");
        return line.Result ?? throw new Exception($"{what}: input ended");
    }

    private static void Remote(string role, string address, long total)
    {
        End a = null;
        try
        {
            Test("remote-open", 120, () =>
            {
                a = End.Create("pc");
                if (role == "offer")
                {
                    Equal(RtcNative.Ok, a.C.Offer(), "offer");
                    WaitFor(() => a.Description != null, 15, "offer description", a);
                    Console.WriteLine("offer " + Convert.ToBase64String(Encoding.UTF8.GetBytes(RewriteCandidates(a.Description, address))));
                    Console.Out.Flush();
                    var answer = ReadLine(90, "the game's answer");
                    Check(answer.StartsWith("answer "), "expected 'answer <b64>', got " + answer);
                    Equal(RtcNative.Ok, a.C.SetRemote(Encoding.UTF8.GetString(Convert.FromBase64String(answer.Substring(7))), false), "set the game's answer");
                }
                else
                {
                    var offer = ReadLine(90, "the game's offer");
                    Check(offer.StartsWith("offer "), "expected 'offer <b64>', got " + offer);
                    Equal(RtcNative.Ok, a.C.SetRemote(Encoding.UTF8.GetString(Convert.FromBase64String(offer.Substring(6))), true), "set the game's offer");
                    WaitFor(() => a.Description != null, 15, "answer description", a);
                    Console.WriteLine("answer " + Convert.ToBase64String(Encoding.UTF8.GetBytes(RewriteCandidates(a.Description, address))));
                    Console.Out.Flush();
                }
                var seconds = WaitFor(() => a.Open, 45, "channel open", a);
                return $"PC {role}s, candidates {(address == "-" ? "as gathered" : Loopback + " handed out as " + address)}; open {seconds:0.000} s " +
                       $"after the remote description; pair \"{a.C.SelectedPair()?.Replace('\n', '|')}\"";
            });
            if (a == null || !a.Open) return;

            Test("remote-echo", 600, () =>
            {
                // The caller says when (it may first measure the open channel at rest); meanwhile
                // this side keeps polling, as a game would.
                var go = Console.In.ReadLineAsync();
                WaitFor(() => go.IsCompleted, 300, "'echo' from the caller", a);
                Equal("echo", (go.Result ?? "").Trim(), "command");
                a.Total = total;
                a.SendStream = a.ReceiveStream = 11;
                var clock = Stopwatch.StartNew();
                var stall = new StallWatch();
                _waitingFor = $"{total} B sent to the game and echoed back";
                while (a.Received < total)
                {
                    var any = a.Feed(HighWater) | a.Pump();
                    if (a.Closed) throw new Exception($"closed during the echo (reason {a.ClosedCode}); {Diagnose()}");
                    Deadline();
                    stall.Check(a.Sent + a.Received);
                    if (!any) Thread.Sleep(1);
                }
                var seconds = clock.Elapsed.TotalSeconds;
                Equal(0, a.Mismatches, "echoed messages with wrong content");
                Equal(a.SentSum.Hex, a.ReceivedSum.Hex, "checksum of the echo");
                Equal(total / Message, (long)a.ReceivedMessages, "messages echoed");
                return $"{total >> 20} MiB in {total / Message} messages of {Message} B sent and echoed, {seconds:0.00} s " +
                       $"({Rate(total, seconds)} each way); every message compared, checksum {a.ReceivedSum.Hex} both ways; " +
                       $"backpressure at {HighWater >> 10} KiB buffered";
            });

            Test("remote-closed", 60, () =>
            {
                var line = ReadLine(45, "'close-wait' from the caller");
                Equal("close-wait", line.Trim(), "command");
                var start = a.Clock.Elapsed.TotalSeconds;
                WaitFor(() => a.Closed, 20, "EV_CLOSED after the game closed", a);
                return $"the game's rtc_close: EV_CLOSED here (reason {a.ClosedCode}) {(a.ClosedAt - start) * 1000:0} ms after the caller asked";
            });
        }
        finally
        {
            a?.Dispose();
        }
    }

    // ---- against headless Chrome ----------------------------------------------------------------

    private sealed class Cdp : IDisposable
    {
        private readonly ClientWebSocket _socket = new ClientWebSocket();
        private int _id;

        public Cdp(string url)
        {
            _socket.Options.KeepAliveInterval = TimeSpan.Zero;
            if (!_socket.ConnectAsync(new Uri(url), CancellationToken.None).Wait(15000))
                throw new Exception("could not connect to Chrome's DevTools socket");
        }

        public JsonElement Call(string method, object parameters, int seconds = 60)
        {
            var id = ++_id;
            var request = JsonSerializer.SerializeToUtf8Bytes(new { id, method, @params = parameters });
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(seconds));
            _socket.SendAsync(request, WebSocketMessageType.Text, true, timeout.Token).GetAwaiter().GetResult();
            var chunk = new byte[1 << 16];
            while (true)
            {
                using var message = new MemoryStream();
                WebSocketReceiveResult part;
                do
                {
                    part = _socket.ReceiveAsync(chunk, timeout.Token).GetAwaiter().GetResult();
                    if (part.MessageType == WebSocketMessageType.Close) throw new Exception("Chrome closed the DevTools socket");
                    message.Write(chunk, 0, part.Count);
                } while (!part.EndOfMessage);
                using var document = JsonDocument.Parse(message.ToArray());
                var root = document.RootElement;
                if (!root.TryGetProperty("id", out var got) || got.GetInt32() != id) continue; // an event
                if (root.TryGetProperty("error", out var error)) throw new Exception($"{method}: {error}");
                return root.GetProperty("result").Clone();
            }
        }

        /// <summary>Evaluate an expression in the page (awaiting a promise) and return its value.</summary>
        public JsonElement Eval(string expression, int seconds = 60)
        {
            var result = Call("Runtime.evaluate", new { expression, awaitPromise = true, returnByValue = true }, seconds);
            if (result.TryGetProperty("exceptionDetails", out var exception)) throw new Exception("in the page: " + exception);
            return result.GetProperty("result").TryGetProperty("value", out var value) ? value.Clone() : default;
        }

        public void Dispose() => _socket.Dispose();
    }

    private sealed class Chromium : IDisposable
    {
        public Process Process;
        public Cdp Page;
        public string Version;
        private readonly string _profile;

        public Chromium(string exe, string page)
        {
            _profile = Directory.CreateTempSubdirectory("k2c-rtc-chrome-").FullName;
            var info = new ProcessStartInfo(exe) { UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true };
            foreach (var argument in new[]
                     {
                         "--headless=new", "--remote-debugging-port=0", "--user-data-dir=" + _profile, "--no-first-run",
                         "--no-default-browser-check", "--disable-extensions", "--disable-background-networking",
                         "--disable-component-update", "--disable-sync", "--disable-default-apps", "--disable-domain-reliability",
                         "--disable-client-side-phishing-detection", "--no-pings", "--metrics-recording-only",
                         "--disable-breakpad", "--mute-audio",
                         // Host candidates as plain addresses (not mDNS names), loopback included. Chrome
                         // lists every interface (loopback too) only for a page with media permission: the
                         // page asks for a fake microphone, granted without a prompt.
                         "--allow-loopback-in-peer-connection", "--use-fake-ui-for-media-stream",
                         "--use-fake-device-for-media-stream", "--force-webrtc-ip-handling-policy=default",
                         "--disable-features=WebRtcHideLocalIpsWithMdns,OptimizationHints,MediaRouter,Translate",
                         new Uri(Path.GetFullPath(page)).AbsoluteUri,
                     })
                info.ArgumentList.Add(argument);
            Process = Process.Start(info);
            Process.OutputDataReceived += (_, _) => { };
            Process.ErrorDataReceived += (_, _) => { };
            Process.BeginOutputReadLine();
            Process.BeginErrorReadLine();

            var portFile = Path.Combine(_profile, "DevToolsActivePort");
            var clock = Stopwatch.StartNew();
            string[] lines = null;
            while (clock.Elapsed.TotalSeconds < 30)
            {
                try
                {
                    if (File.Exists(portFile)) lines = File.ReadAllLines(portFile);
                }
                catch (IOException)
                {
                }
                if (lines != null && lines.Length >= 2) break;
                if (Process.HasExited) throw new Exception($"Chrome exited with {Process.ExitCode}");
                Thread.Sleep(100);
            }
            if (lines == null || lines.Length < 2) throw new Exception("Chrome did not open its DevTools port within 30 s");
            using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(10) };
            var origin = "http://127.0.0.1:" + lines[0].Trim();
            using (var version = JsonDocument.Parse(http.GetStringAsync(origin + "/json/version").GetAwaiter().GetResult()))
                Version = version.RootElement.GetProperty("Browser").GetString();
            string socket = null;
            while (socket == null && clock.Elapsed.TotalSeconds < 30)
            {
                using var targets = JsonDocument.Parse(http.GetStringAsync(origin + "/json/list").GetAwaiter().GetResult());
                foreach (var target in targets.RootElement.EnumerateArray())
                    if (target.GetProperty("type").GetString() == "page" && target.GetProperty("url").GetString().EndsWith(".html"))
                        socket = target.GetProperty("webSocketDebuggerUrl").GetString();
                if (socket == null) Thread.Sleep(100);
            }
            if (socket == null) throw new Exception("the test page did not appear in Chrome");
            Page = new Cdp(socket);
            while (Page.Eval("typeof window.k2c").GetString() != "object")
            {
                if (clock.Elapsed.TotalSeconds > 30) throw new Exception("the test page did not load");
                Thread.Sleep(100);
            }
            // A second DevTools connection to the page, only for the diagnosis: it works while the
            // first one is busy (or stuck) on the test's thread.
            _side = new Cdp(socket);
            _browserSocket = BrowserSocket(http, origin);
            _watch = Watch(Describe);
        }

        private readonly Cdp _side;
        private readonly string _browserSocket;
        private readonly IDisposable _watch;

        private static string BrowserSocket(HttpClient http, string origin)
        {
            using var version = JsonDocument.Parse(http.GetStringAsync(origin + "/json/version").GetAwaiter().GetResult());
            return version.RootElement.GetProperty("webSocketDebuggerUrl").GetString();
        }

        /// <summary>The page's side of the diagnosis, through the second connection (5 s at most).</summary>
        public string Describe()
        {
            if (Process == null || Process.HasExited) return "Chrome: not running";
            lock (_side)
            {
                try
                {
                    var s = _side.Eval("k2c.status()", 5);
                    long Get(string name) => s.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetInt64() : -1;
                    string Text(string name) => s.TryGetProperty(name, out var v) ? v.ToString() : "?";
                    var waiting = Text("waiting");
                    var sender = Get("total") <= 0 ? "no transfer"
                        : Get("sent") >= Get("total") ? "sender done"
                        : waiting.Length > 0 ? $"sender waits for '{waiting}' since {Get("waitingMs")} ms with bufferedAmount {Get("bufferedAmount")} " +
                                               $"(threshold {Get("threshold")}){(Get("bufferedAmount") <= Get("threshold") ? " ALREADY AT OR BELOW THE THRESHOLD: a lost wake-up" : "")}"
                        : "sender not waiting (busy, or its pump has not run)";
                    return $"Chrome page ({Text("visibility")}): channel {Text("readyState")}, connection {Text("state")}, sent {Get("sent")} of {Get("total")} B " +
                           $"({Get("sentMessages")} messages), received {Get("received")} B ({Get("receivedMessages")} messages, last " +
                           $"{Get("lastMessageMs")} ms ago), bufferedAmount {Get("bufferedAmount")} B, {sender}; {Get("lowEvents")} bufferedamountlow " +
                           $"(last {Get("lastLowMs")} ms ago), {Get("pumps")} pumps, {Get("sendErrors")} send errors {Text("lastSendError")}, " +
                           $"errors {Text("errors")}";
                }
                catch (Exception error)
                {
                    return $"Chrome page: did not answer within 5 s ({error.GetType().Name}: {error.Message}): its main thread is busy or Chrome is stopped";
                }
            }
        }

        [DllImport("ntdll.dll")]
        private static extern int NtSuspendProcess(IntPtr process);

        [DllImport("ntdll.dll")]
        private static extern int NtResumeProcess(IntPtr process);

        public static void SuspendFor(Process process, double seconds)
        {
            NtSuspendProcess(process.Handle);
            Thread.Sleep(TimeSpan.FromSeconds(seconds));
            NtResumeProcess(process.Handle);
        }

        /// <summary>Test aid: suspend every Chrome process for some seconds (from a thread of its own).</summary>
        public void Suspend(double seconds, double flicker = 0)
        {
            var ids = new List<int>();
            using (var browser = new Cdp(_browserSocket))
            {
                var info = browser.Call("SystemInfo.getProcessInfo", new { });
                foreach (var p in info.GetProperty("processInfo").EnumerateArray()) ids.Add(p.GetProperty("id").GetInt32());
            }
            var processes = ids.Select(id =>
            {
                try
                {
                    return System.Diagnostics.Process.GetProcessById(id);
                }
                catch (ArgumentException)
                {
                    return null;
                }
            }).Where(p => p != null).ToList();
            if (flicker > 0)
            {
                // Stopped and started again and again (flicker ms each way) for `seconds`.
                Console.WriteLine($"  suspending {processes.Count} Chrome processes {flicker} ms of every {2 * flicker} ms for {seconds} s");
                new Thread(() =>
                {
                    var clock = Stopwatch.StartNew();
                    while (clock.Elapsed.TotalSeconds < seconds)
                    {
                        foreach (var p in processes) NtSuspendProcess(p.Handle);
                        Thread.Sleep((int)flicker);
                        foreach (var p in processes) NtResumeProcess(p.Handle);
                        Thread.Sleep((int)flicker);
                    }
                }) { IsBackground = true }.Start();
                return;
            }
            foreach (var p in processes) NtSuspendProcess(p.Handle);
            Console.WriteLine($"  suspended {processes.Count} Chrome processes for {seconds} s");
            new Thread(() =>
            {
                Thread.Sleep(TimeSpan.FromSeconds(seconds));
                foreach (var p in processes) NtResumeProcess(p.Handle);
            }) { IsBackground = true }.Start();
        }

        /// <summary>Test aid: freeze the page (as Chrome does to pages it puts in the background) for some seconds.</summary>
        public void Freeze(double seconds)
        {
            lock (_side) _side.Call("Page.setWebLifecycleState", new { state = "frozen" }, 10);
            Console.WriteLine($"  page frozen for {seconds} s");
            new Thread(() =>
            {
                Thread.Sleep(TimeSpan.FromSeconds(seconds));
                lock (_side) _side.Call("Page.setWebLifecycleState", new { state = "active" }, 10);
            }) { IsBackground = true }.Start();
        }

        public void Kill()
        {
            if (Process != null && !Process.HasExited) Process.Kill(true);
            Process?.WaitForExit(10000);
        }

        public void Dispose()
        {
            _watch?.Dispose();
            _side?.Dispose();
            Page?.Dispose();
            Kill();
            for (var attempt = 0; attempt < 20 && Directory.Exists(_profile); attempt++)
            {
                try
                {
                    Directory.Delete(_profile, true);
                }
                catch (IOException)
                {
                    Thread.Sleep(250);
                }
                catch (UnauthorizedAccessException)
                {
                    Thread.Sleep(250);
                }
            }
        }
    }

    /// <summary>Chrome's description with only its 127.0.0.1 candidates (it also lists the LAN's).</summary>
    private static string KeepLoopback(string sdp, out int kept, out int dropped)
    {
        var output = new StringBuilder();
        kept = dropped = 0;
        foreach (var raw in sdp.Split('\n'))
        {
            var line = raw.TrimEnd('\r');
            if (line.Length == 0) continue;
            if (line.StartsWith("a=candidate:"))
            {
                if (!line.Contains(" " + Loopback + " ") || !line.ToLowerInvariant().Contains(" udp "))
                {
                    dropped++;
                    continue;
                }
                kept++;
            }
            output.Append(line).Append("\r\n");
        }
        return output.ToString();
    }

    private static string Js(string text) => JsonSerializer.Serialize(text);

    /// <summary>The native side offers, Chrome answers; returns the open native end.</summary>
    private static End OpenNativeOffers(Chromium chrome, out string detail)
    {
        var a = End.Create("native");
        Equal(RtcNative.Ok, a.C.Offer(), "offer");
        WaitFor(() => a.Description != null, 10, "offer description", a);
        var answer = chrome.Page.Eval($"k2c.answer({Js(a.Description)})", 30).GetString();
        var filtered = KeepLoopback(answer, out var kept, out var dropped);
        Check(kept > 0, $"Chrome's answer has no 127.0.0.1 candidate ({dropped} others)");
        Equal(RtcNative.Ok, a.C.SetRemote(filtered, false), "set Chrome's answer");
        var seconds = WaitFor(() => a.Open, 15, "native side open", a);
        WaitFor(() => chrome.Page.Eval("k2c.status().open").GetBoolean(), 10, "Chrome side open", a);
        detail = $"open {seconds:0.000} s after the answer; Chrome's answer {answer.Length} B with {kept} loopback " +
                 $"candidate(s) kept, {dropped} other(s) dropped";
        return a;
    }

    /// <summary>Chrome offers, the native side answers; returns the open native end.</summary>
    private static End OpenChromeOffers(Chromium chrome, out string detail)
    {
        var b = End.Create("native-answerer");
        var offer = chrome.Page.Eval("k2c.offer()", 30).GetString();
        var filtered = KeepLoopback(offer, out var kept, out _);
        Check(kept > 0, "Chrome's offer has no 127.0.0.1 candidate");
        Equal(RtcNative.Ok, b.C.SetRemote(filtered, true), "set Chrome's offer");
        WaitFor(() => b.Description != null, 10, "answer description", b);
        Equal(RtcNative.SdpAnswer, b.DescriptionCode, "answer code");
        chrome.Page.Eval($"k2c.takeAnswer({Js(b.Description)})");
        var seconds = WaitFor(() => b.Open, 15, "native side open", b);
        WaitFor(() => chrome.Page.Eval("k2c.status().open").GetBoolean(), 10, "Chrome side open", b);
        detail = $"open {seconds:0.000} s after Chrome took the answer";
        return b;
    }

    /// <summary>total bytes each way between a native end and Chrome; returns seconds and Chrome's status.</summary>
    private static double ChromeTransfer(Chromium chrome, End a, long total, int stream, int chromeStream, out JsonElement status)
    {
        a.Total = total;
        a.SendStream = stream;
        a.ReceiveStream = chromeStream;
        chrome.Page.Eval($"k2c.transfer({total}, {chromeStream}, {stream})");
        var clock = Stopwatch.StartNew();
        var stall = new StallWatch();
        var nextStatus = 0.0;
        long chromeReceived = 0, chromeSent = 0;
        _waitingFor = $"{total} B each way between native '{a.Name}' and the Chrome page";
        while (a.Received < total || a.Sent < total || chromeReceived < total)
        {
            var any = a.Feed(HighWater) | a.Pump();
            if (clock.Elapsed.TotalSeconds >= nextStatus)
            {
                var progress = chrome.Page.Eval("[k2c.status().received, k2c.status().sent]");
                chromeReceived = progress[0].GetInt64();
                chromeSent = progress[1].GetInt64();
                nextStatus = clock.Elapsed.TotalSeconds + 0.1;
            }
            if (a.Closed) throw new Exception($"closed during the transfer (reason {a.ClosedCode}); {Diagnose()}");
            if (clock.Elapsed.TotalSeconds > 600) throw new TimeLimit($"not done in 600 s; {Diagnose()}");
            Deadline();
            stall.Check(a.Sent + a.Received + chromeReceived + chromeSent);
            var delay = Disturbing(a.Received + chromeReceived, 2 * total, total == _total ? chrome : null);
            if (delay > 0) Thread.Sleep(delay);
            else if (!any) Thread.Yield();
        }
        var seconds = clock.Elapsed.TotalSeconds;
        status = chrome.Page.Eval("k2c.status()");
        Equal(0, a.Mismatches, "messages from Chrome with wrong content");
        Equal(0, status.GetProperty("mismatches").GetInt32(), "messages to Chrome with wrong content");
        Equal(a.SentSum.Hex, status.GetProperty("receiveChecksum").GetString(), "checksum native to Chrome");
        Equal(status.GetProperty("sendChecksum").GetString(), a.ReceivedSum.Hex, "checksum Chrome to native");
        return seconds;
    }

    private static double ChromeClosed(Chromium chrome, End end, double seconds)
    {
        var clock = Stopwatch.StartNew();
        try
        {
            WaitFor(() => chrome.Page.Eval("k2c.status().closed").GetBoolean(), seconds, "Chrome's channel closed", end);
        }
        catch (Exception error)
        {
            throw new Exception(error.Message + "; Chrome: " + chrome.Page.Eval("k2c.status()"));
        }
        return clock.Elapsed.TotalSeconds;
    }

    private static void Chrome(string exe, string page)
    {
        Chromium chrome = null;
        Test("chrome-launch", 60, () =>
        {
            chrome = new Chromium(exe, page);
            var visibility = chrome.Page.Eval("document.visibilityState + (document.hasFocus() ? ', focused' : ', not focused')").GetString();
            return $"{chrome.Version} headless, test page loaded ({visibility}), driven over DevTools";
        });
        if (chrome == null) return;
        End a = null;
        try
        {
            // 1. The native side offers: the big transfer, a text message, a close from the native side.
            Test("chrome-open (native offers)", 60, () =>
            {
                a = OpenNativeOffers(chrome, out var detail);
                var transport = chrome.Page.Eval("k2c.transport()");
                var max = chrome.Page.Eval("k2c.status().maxMessageSize").GetInt32();
                var tls = transport.TryGetProperty("tlsVersion", out var version) ? version.GetString() : "?";
                var cipher = transport.TryGetProperty("dtlsCipher", out var c) ? c.GetString() : "?";
                var role = transport.TryGetProperty("dtlsRole", out var r) ? r.GetString() : "?";
                var pair = a.C.SelectedPair();
                Check(pair != null && pair.Contains(Loopback), "native side has no selected pair on loopback");
                return $"{detail}; DTLS version {tls} ({(tls == "FEFD" ? "DTLS 1.2" : tls == "FEFC" ? "DTLS 1.3" : "?")}), " +
                       $"cipher {cipher}, Chrome's DTLS role {role}; Chrome sees max-message-size {max}";
            });

            Test("chrome-transfer", 620, () =>
            {
                Check(a != null && a.Open, "not open");
                var seconds = ChromeTransfer(chrome, a, _total, 1, 2, out var status);
                return $"{_total >> 20} MiB each way in {_total / Message} messages of {Message} B, both at once, {seconds:0.00} s " +
                       $"({Rate(_total, seconds)} each way); Chrome sent its share in {status.GetProperty("sendSeconds").GetDouble():0.00} s; " +
                       $"checksums native->Chrome {a.SentSum.Hex}, Chrome->native {a.ReceivedSum.Hex} equal; backpressure: " +
                       $"native at {HighWater >> 10} KiB buffered, Chrome at 4 MiB ({status.GetProperty("lowEvents").GetInt32()} bufferedamountlow events)";
            });

            Test("chrome-text", 20, () =>
            {
                Check(a != null && a.Open, "not open");
                chrome.Page.Eval("k2c.sendText('hello from chrome')");
                WaitFor(() => a.Texts.Count > 0, 10, "the text message", a);
                Equal("hello from chrome", a.Texts[0], "text");
                return "a string message arrives as EV_MESSAGE with code 1";
            });

            Test("chrome-native-closes", 30, () =>
            {
                Check(a != null && a.Open, "not open");
                Equal(RtcNative.Ok, a.C.Close(), "close");
                var seconds = ChromeClosed(chrome, a, 10);
                WaitFor(() => a.Closed, 5, "native EV_CLOSED", a);
                Equal(RtcNative.ClosedLocal, a.ClosedCode, "native reason");
                return $"k2c_rtc_close: Chrome's channel fired 'close' {seconds * 1000:0} ms later";
            });
            a?.Dispose();
            a = null;

            // 2. Chrome offers: a smaller transfer, then Chrome opens channels of its own.
            Test("chrome-offers", 120, () =>
            {
                a = OpenChromeOffers(chrome, out var detail);
                const long small = 8L * 1024 * 1024;
                ChromeTransfer(chrome, a, small, 7, 8, out _);
                return $"Chrome offers, the native side answers: {detail}; 8 MiB each way, checksums equal";
            });

            Test("chrome-foreign-channels", 60, () =>
            {
                Check(a != null && a.Open, "not open");
                var start = a.Clock.Elapsed.TotalSeconds;
                chrome.Page.Eval("k2c.openForeign(6)");
                WaitFor(() => a.Closed, 15, "the connection faulted", a);
                Check(a.ErrorCodes.Contains(RtcNative.ErrProtocol), "no protocol error");
                Equal(RtcNative.ClosedProtocol, a.ClosedCode, "closed reason");
                var after = a.ClosedAt - start;
                var closed = ChromeClosed(chrome, a, 15);
                var closedForeign = chrome.Page.Eval("k2c.status().foreignClosed").GetInt32();
                return $"Chrome opened 6 channels of its own: the native side closed them ({closedForeign} 'close' events in Chrome) " +
                       $"and at the 5th (bound: 4) faulted the connection (EV_ERROR protocol, EV_CLOSED protocol) {after * 1000:0} ms " +
                       $"after they were opened; Chrome's own channel fired 'close' {closed * 1000:0} ms after that";
            });
            a?.Dispose();
            a = null;

            // 3. The native side offers; Chrome closes its channel.
            Test("chrome-closes", 60, () =>
            {
                a = OpenNativeOffers(chrome, out _);
                var start = a.Clock.Elapsed.TotalSeconds;
                chrome.Page.Eval("k2c.close()");
                WaitFor(() => a.Closed, 10, "native EV_CLOSED", a);
                Equal(RtcNative.ClosedChannel, a.ClosedCode, "reason");
                return $"RTCDataChannel.close() in Chrome: the native EV_CLOSED (reason channel) {(a.ClosedAt - start) * 1000:0} ms later";
            });
            a?.Dispose();
            a = null;

            // 4. Chrome offers; then Chrome is killed.
            Test("chrome-killed", 180, () =>
            {
                a = OpenChromeOffers(chrome, out _);
                ChromeTransfer(chrome, a, 1024 * 1024, 9, 10, out _);
                var killedAt = a.Clock.Elapsed.TotalSeconds;
                chrome.Kill();
                WaitFor(() => a.Closed, 90, "EV_CLOSED after Chrome was killed", a);
                var closed = a.ClosedAt - killedAt;
                var disconnected = a.DisconnectedAt >= 0 ? $"{a.DisconnectedAt - killedAt:0.0} s" : "never";
                Check(closed < 60, $"EV_CLOSED only after {closed:0.0} s");
                return $"1 MiB each way, then Chrome's processes killed: state 'disconnected' after {disconnected}, " +
                       $"EV_CLOSED (reason {a.ClosedCode}) after {closed:0.0} s; states seen {string.Join(",", a.States)}";
            });
        }
        finally
        {
            a?.Dispose();
            chrome.Dispose();
        }
    }
}
