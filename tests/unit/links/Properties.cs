// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Property tests over random schedules, and the soak. Every schedule comes from one 64-bit seed
// (base seed + index, mixed); a failing one prints its seed and the command that replays it.
//
//   honest  relay reliable and ordered (it may die: then both links must end "relay_lost");
//           direct paths open, fail, go silent (both ways or one), slow down, get replaced,
//           never open; sides stall; callers stop taking frames for a while.
//           Property: each side is handed exactly the frames the other sent, in order, once;
//           no link ends; acknowledgements always move again (no deadlock); every buffer stays
//           within its bound; the relay never holds more of a sender's data than its window.
//   broken  as honest, plus paths that lose, duplicate or reorder frames in mid-stream.
//           A broken direct path may only cost the direct path: the property is as for honest.
//           A broken relay may end the links: then both must end within EndBoundMs, and
//           everything handed out before must still be exactly the frames sent, in order.
//   tight   honest schedules with the smallest windows, buffers and budgets the config allows.

using System;
using System.Diagnostics;
using K2C.Mod.Net.Links;

internal static partial class Program
{
    private const long DefaultBaseSeed = 0x4B32432026120601;

    private static long BaseSeed(string arg)
    {
        var text = arg ?? Environment.GetEnvironmentVariable("K2C_LINKS_SEED");
        return string.IsNullOrEmpty(text) ? DefaultBaseSeed : ParseSeed(text);
    }

    private static long ParseSeed(string text) =>
        text.StartsWith("0x", StringComparison.OrdinalIgnoreCase) ? (long)Convert.ToUInt64(text.Substring(2), 16) : long.Parse(text);

    private static string SeedText(long seed) => "0x" + ((ulong)seed).ToString("X16");

    private static long Mix(long value)
    {
        var z = (ulong)value + 0x9E3779B97F4A7C15UL;
        z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9UL;
        z = (z ^ (z >> 27)) * 0x94D049BB133111EBUL;
        return (long)(z ^ (z >> 31));
    }

    private static Scenario MakeScenario(string kind, long seed)
    {
        var r = new Random((int)((ulong)seed ^ ((ulong)seed >> 32)));
        int Pick(params int[] values) => values[r.Next(values.Length)];
        var s = new Scenario { Seed = seed };
        s.TrafficMs = r.Next(8000, 40000);
        s.RelayMin = r.Next(2, 150);
        s.RelayMax = s.RelayMin + r.Next(0, 400);
        s.DirectMin = r.Next(1, 40);
        s.DirectMax = s.DirectMin + r.Next(0, 100);
        s.IntervalA = Pick(16, 16, 33, 50, 100, 200);
        s.IntervalB = Pick(16, 16, 33, 50, 100, 200);
        s.Jitter = r.Next(0, 8);
        s.StallPerSec = r.NextDouble() < 0.5 ? 0 : r.NextDouble() * 0.1;
        s.StallMax = r.Next(1000, 12000);
        s.DrainStallPerSec = r.NextDouble() < 0.7 ? 0 : r.NextDouble() * 0.1;
        s.SmallPerTick = r.NextDouble();
        s.SmallMax = r.Next(5, 2000);
        s.MediumPerTick = r.NextDouble() * 0.05;
        s.BurstPerSecA = r.NextDouble() * 0.1;
        s.BurstPerSecB = r.NextDouble() * 0.03;
        s.BurstMax = r.Next(64 * 1024, 1536 * 1024);
        s.EnableMaxMs = r.Next(0, 3000);
        s.FirstAttemptMin = r.Next(0, 2000);
        s.FirstAttemptMax = s.FirstAttemptMin + r.Next(0, 4000);
        s.GapMin = r.Next(0, 2000);
        s.GapMax = s.GapMin + r.Next(0, 6000);
        s.LifeMin = r.Next(100, 3000);
        s.LifeMax = s.LifeMin + r.Next(0, 15000);
        s.OpenMax = r.Next(20, 1000);
        s.FateWeights = new double[9];
        for (var i = 0; i < s.FateWeights.Length; i++) s.FateWeights[i] = r.NextDouble() < 0.3 ? 0 : r.NextDouble() * 3;
        s.FateWeights[0] += 0.1;
        s.NoDirect = r.NextDouble() < 0.05;
        if (r.NextDouble() < 0.08) s.RelayDeathAt = r.Next(0, s.TrafficMs);
        if (kind == "tight")
        {
            var c = new LinkConfig
            {
                RelayWindowBytes = LinkWire.MaxWire + r.Next(0, 64 * 1024),
                RelayWindowFrames = r.Next(1, 32),
                DirectWindowBytes = LinkWire.MaxWire + r.Next(0, 128 * 1024),
                DirectMaxBuffered = r.Next(0, 256 * 1024),
                MaxOutputBytes = LinkWire.MaxWire + r.Next(0, 64 * 1024),
                MaxOutputFrames = r.Next(1, 64),
                MaxFramesPerTick = r.Next(1, 64),
                AckIntervalMs = r.Next(0, 300),
                AckBytes = r.Next(1, 128 * 1024),
            };
            s.ConfigA = c;
            s.ConfigB = c.Clone();
            // These paths carry little: a game would see its frames wait, and so does this one.
            s.SmallPerTick = Math.Min(s.SmallPerTick, 0.3);
            s.MediumPerTick = Math.Min(s.MediumPerTick, 0.01);
            s.BurstMax = Math.Min(s.BurstMax, 256 * 1024);
            s.Backpressure = 256 * 1024;
            s.QuiesceMs = 400000;
            s.AckStallBoundMs = 90000;
        }
        else if (kind == "broken")
        {
            // A few breakers per schedule, small enough that streams run a while between them.
            var onDirect = r.NextDouble() < 0.7;
            var onRelay = !onDirect || r.NextDouble() < 0.3;
            if (onDirect)
            {
                if (r.NextDouble() < 0.5) s.DirectLoss = r.NextDouble() * 0.01;
                if (r.NextDouble() < 0.5) s.DirectDup = r.NextDouble() * 0.01;
                s.DirectReorder = r.NextDouble() < 0.3;
                if (s.DirectLoss == 0 && s.DirectDup == 0 && !s.DirectReorder) s.DirectLoss = 0.005;
            }
            if (onRelay)
            {
                if (r.NextDouble() < 0.5) s.RelayLoss = r.NextDouble() * 0.002;
                if (r.NextDouble() < 0.5) s.RelayDup = r.NextDouble() * 0.002;
                s.RelayReorder = r.NextDouble() < 0.2;
                if (s.RelayLoss == 0 && s.RelayDup == 0 && !s.RelayReorder) s.RelayLoss = 0.001;
                s.EnableMaxMs = 0; // plain frames have no protection; a broken relay would lose them silently
            }
            s.StallMax = Math.Min(s.StallMax, 8000);
        }
        return s;
    }

    private sealed class Totals
    {
        public int Runs, Ended, RelayDeaths, Delivered;
        public long Frames, Bytes, Ticks, Switches, Attempts, Retransmitted, Duplicates;
        public long MaxRetained, MaxReorder, MaxReorderFrames, MaxOutput, MaxRelayDataBytes, MaxRelayFrames, MaxAckStall, MaxLatency;
        public readonly System.Collections.Generic.Dictionary<string, int> EndReasons = new System.Collections.Generic.Dictionary<string, int>();

        public void Add(World w)
        {
            Runs++;
            Ticks += w.Ticks;
            Attempts += w.Attempts;
            foreach (var s in new[] { w.A, w.B })
            {
                var st = s.Link.Stats;
                Frames += s.Received;
                Bytes += s.PayloadSent;
                Switches += st.SwitchesToDirect + st.SwitchesToRelay;
                Retransmitted += st.RetransmittedFrames;
                Duplicates += st.DuplicatesReceived;
                MaxRetained = Math.Max(MaxRetained, st.MaxRetainedBytes);
                MaxReorder = Math.Max(MaxReorder, st.MaxReorderBytes);
                MaxReorderFrames = Math.Max(MaxReorderFrames, st.MaxReorderFrames);
                MaxOutput = Math.Max(MaxOutput, st.MaxOutputBytes);
                MaxAckStall = Math.Max(MaxAckStall, s.MaxAckStall);
                MaxLatency = Math.Max(MaxLatency, s.MaxLatency);
                if (s.Link.Ended)
                {
                    var reason = s.Link.EndReason;
                    EndReasons[reason] = EndReasons.TryGetValue(reason, out var n) ? n + 1 : 1;
                }
            }
            MaxRelayDataBytes = Math.Max(MaxRelayDataBytes, w.RelayMaxDataBytes);
            MaxRelayFrames = Math.Max(MaxRelayFrames, w.RelayMaxFrames);
            if (w.A.Link.Ended || w.B.Link.Ended) Ended++;
            else Delivered++;
            if (w.S.RelayDeathAt >= 0) RelayDeaths++;
        }

        public string Describe()
        {
            var reasons = "";
            foreach (var pair in EndReasons) reasons += (reasons.Length > 0 ? ", " : "") + pair.Key + " " + pair.Value;
            return Runs + " schedules, " + Delivered + " delivered everything, " + Ended + " ended (" + RelayDeaths + " with the relay dying" +
                   (reasons.Length > 0 ? "; ends: " + reasons : "") + "); " + Frames + " frames, " + (Bytes >> 20) + " MiB, " +
                   Attempts + " direct attempts, " + Switches + " switches, " + Retransmitted + " resent, " + Duplicates +
                   " duplicates dropped; largest: retained " + MaxRetained + " B, reorder " + MaxReorder + " B / " + MaxReorderFrames +
                   " frames, output " + MaxOutput + " B, relay queue " + MaxRelayDataBytes + " B of data / " + MaxRelayFrames +
                   " frames; longest ack wait " + MaxAckStall + " ms, longest delivery " + MaxLatency + " ms";
        }
    }

    private static void PropertyRun(string kind, int count, long baseSeed, bool broken, bool tight = false)
    {
        var name = "property " + kind + ": " + count + " schedules from base seed " + SeedText(baseSeed);
        Test(name, () =>
        {
            var totals = new Totals();
            var failures = 0;
            string first = null;
            var watch = Stopwatch.StartNew();
            for (var i = 0; i < count; i++)
            {
                var seed = Mix(baseSeed + i * 0x1000003L + (broken ? 1 : 0) + (tight ? 2 : 0));
                var scenario = MakeScenario(kind, seed);
                var world = new World(scenario);
                string failure;
                try
                {
                    failure = world.Run();
                }
                catch (Exception error)
                {
                    failure = "exception: " + error;
                }
                if (failure != null)
                {
                    failures++;
                    if (failures <= 5)
                        Console.WriteLine("  schedule " + i + " seed " + SeedText(seed) + " failed: " + failure + "\n    scenario: " +
                                          scenario.Describe() + "\n    replay: dotnet work/links-tests/K2C.Links.Tests.dll replay " + kind + " " + SeedText(seed));
                    first ??= SeedText(seed);
                }
                else
                {
                    totals.Add(world);
                }
            }
            Console.WriteLine("  info: " + totals.Describe() + " (" + watch.Elapsed.TotalSeconds.ToString("0.0") + " s, " + totals.Ticks + " ticks)");
            Check(failures == 0, failures + " of " + count + " schedules failed; first seed " + first);
        });
    }

    private static int Replay(string kind, long seed)
    {
        var scenario = MakeScenario(kind, seed);
        var world = new World(scenario, verbose: true);
        var failure = world.Run();
        var log = world.Log.ToString();
        if (log.Length > 60000) log = "...\n" + log.Substring(log.Length - 60000);
        Console.WriteLine(log);
        Console.WriteLine("scenario: " + scenario.Describe());
        Console.WriteLine("final: " + world.State());
        Console.WriteLine(failure == null ? "replay " + SeedText(seed) + ": held" : "replay " + SeedText(seed) + ": FAILED: " + failure);
        return failure == null ? 0 : 1;
    }

    // ---- the soak ---------------------------------------------------------------------------

    /// <summary>
    /// This game's traffic (direct-path.md 6.4) for <paramref name="hours"/> simulated hours: a few
    /// KiB/s each way at up to 60 packets a second, the host's bursts of several hundred KiB in
    /// 64 KiB frames (world sync, a watcher's snapshot), the direct path dying every few seconds
    /// in every way the honest schedules know and coming back a few seconds later.
    /// </summary>
    private static void Soak(double hours)
    {
        Test("soak: " + hours.ToString("0.##") + " simulated hour(s) of game traffic, path switches every few seconds", () =>
        {
            var s = new Scenario
            {
                Seed = Mix(BaseSeed(null) ^ 0x50AC),
                TrafficMs = (int)(hours * 3600 * 1000),
                QuiesceMs = 120000,
                RelayMin = 30, RelayMax = 150,
                DirectMin = 5, DirectMax = 40,
                IntervalA = 16, IntervalB = 33, Jitter = 3,
                StallPerSec = 1.0 / 300, StallMin = 2000, StallMax = 8000, // a scene load every ~5 minutes
                SmallPerTick = 0.5, SmallMin = 20, SmallMax = 300,       // ~30 packets/s, ~5 KiB/s from the host
                MediumPerTick = 0.003, MediumMax = 8192,
                BurstPerSecA = 1.0 / 45, BurstPerSecB = 1.0 / 600,
                BurstMin = 200 * 1024, BurstMax = 800 * 1024,
                EnableMaxMs = 1000,
                FirstAttemptMin = 1000, FirstAttemptMax = 3000,
                GapMin = 1000, GapMax = 4000,
                LifeMin = 2000, LifeMax = 10000,
                OpenMin = 50, OpenMax = 400,
                //               Fail Blackhole AB  BA  Spike Replace Never OneSided Lives
                FateWeights = new double[] { 3, 2, 1, 1, 1, 1, 0.5, 0.5, 0 },
            };
            var watch = Stopwatch.StartNew();
            var world = new World(s);
            var failure = world.Run();
            Check(failure == null, failure ?? "");
            var seconds = world.Clock.Now / 1000.0;
            Console.WriteLine("  info: " + seconds.ToString("0") + " s simulated in " + watch.Elapsed.TotalSeconds.ToString("0.0") + " s, " +
                              world.Attempts + " direct attempts");
            foreach (var side in new[] { world.A, world.B })
            {
                var st = side.Link.Stats;
                var overhead = st.DataHeaderBytes + st.ControlBytes;
                var payload = st.DataPayloadBytes;
                Console.WriteLine("  info: " + side.Name + " sent " + st.FramesSent + " frames, " + (payload >> 10) + " KiB (" +
                                  (payload / seconds / 1024).ToString("0.0") + " KiB/s); overhead " + (overhead >> 10) + " KiB = " +
                                  (100.0 * overhead / payload).ToString("0.00") + "% (" + (overhead / seconds).ToString("0") + " B/s: headers " +
                                  (st.DataHeaderBytes / seconds).ToString("0") + ", ACK/PROBE/PATH " + (st.ControlBytes / seconds).ToString("0") +
                                  "), resent " + st.RetransmittedFrames + " frames / " + (st.RetransmittedBytes >> 10) + " KiB; " +
                                  st.SwitchesToDirect + " switches to direct, " + st.SwitchesToRelay + " back, " + st.DirectDeaths + " direct deaths");
                Console.WriteLine("  info: " + side.Name + " largest: retained " + st.MaxRetainedBytes + " B / " + st.MaxRetainedFrames +
                                  " frames, reorder " + st.MaxReorderBytes + " B / " + st.MaxReorderFrames + " frames, output " + st.MaxOutputBytes +
                                  " B, relay in flight " + st.MaxRelayInflightBytes + " B / " + st.MaxRelayInflightFrames + " frames, direct in flight " +
                                  st.MaxDirectInflightBytes + " B; longest ack wait " + side.MaxAckStall + " ms, longest delivery to it " +
                                  side.MaxLatency + " ms; " + side.Stalls + " stalls");
            }
            Console.WriteLine("  info: relay queue (one sender) at most " + world.RelayMaxFrames + " frames / " + world.RelayMaxBytes + " B, of which data " +
                              world.RelayMaxDataFrames + " frames / " + world.RelayMaxDataBytes + " B");
            Check(world.A.Link.Stats.SwitchesToDirect > hours * 200, "the paths switched often: " + world.A.Link.Stats.SwitchesToDirect);
        });
    }
}
