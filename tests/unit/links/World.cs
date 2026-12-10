// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Two PeerLinks (A, the host; B, a joiner) over a simulated relay and a succession of simulated
// direct paths, driven by a Scenario: each side ticks at its own frame rate (and stalls at
// times), sends numbered test frames, and checks every frame it is handed against what the other
// side sent. Invariants (buffer bounds, relay pacing) are checked after every tick.

using System;
using System.Collections.Generic;
using System.Text;
using K2C.Mod.Net.Links;

internal enum Fate
{
    Fail,          // both ends go down (ICE failure, network change), each seeing it at its own time
    Blackhole,     // both directions go silent, nothing closes
    BlackholeAB,   // only A to B goes silent
    BlackholeBA,
    DelaySpike,    // everything takes seconds from now on
    Replace,       // a new attempt replaces it while it still works
    NeverOpens,    // negotiated, but no candidate pair ever works
    OneSided,      // only A got as far as attaching it
    Lives,         // stays until the run ends
}

internal sealed class Scenario
{
    public long Seed;
    public int TrafficMs = 30000;
    public int QuiesceMs = 150000;
    public int RelayMin = 20, RelayMax = 80;
    public int DirectMin = 5, DirectMax = 20;
    public int IntervalA = 16, IntervalB = 16, Jitter = 4;
    public double StallPerSec;           // chance per second of a side's game stalling
    public int StallMin = 1000, StallMax = 8000;
    public double DrainStallPerSec;      // chance per second that a side stops taking delivered frames
    public int DrainStallMax = 3000;
    public double SmallPerTick = 0.5;
    public int SmallMin = 5, SmallMax = 300;
    public double MediumPerTick = 0.02;
    public int MediumMax = 8192;
    public double BurstPerSecA = 0.02, BurstPerSecB = 0.005;
    public int BurstMin = 64 * 1024, BurstMax = 800 * 1024;
    public long Backpressure = 1024 * 1024; // like WatchFeed: no burst frame while this much is unacknowledged
    public int EnableMaxMs = 2000;
    public int FirstAttemptMin = 500, FirstAttemptMax = 5000;
    public int GapMin = 500, GapMax = 6000;
    public int LifeMin = 500, LifeMax = 15000;
    public int OpenMin = 20, OpenMax = 400;
    public double[] FateWeights = { 3, 2, 1, 1, 1, 1, 0.5, 0.5, 0.5 };
    public bool NoDirect;
    public long RelayDeathAt = -1;
    public LinkConfig ConfigA = LinkConfig.ForHost(), ConfigB = LinkConfig.ForJoiner();
    // contract breakers (paths that lose, duplicate or reorder in the middle of a stream)
    public double DirectLoss, DirectDup, RelayLoss, RelayDup;
    public bool DirectReorder, RelayReorder;
    public bool Broken => DirectLoss > 0 || DirectDup > 0 || DirectReorder || RelayBroken;
    /// <summary>Only a broken relay (or a dead one) may end a link: a broken direct path may only cost the direct path.</summary>
    public bool RelayBroken => RelayLoss > 0 || RelayDup > 0 || RelayReorder;
    /// <summary>After one side ends, the other must have ended within this.</summary>
    public int EndBoundMs = 75000;
    /// <summary>An unacknowledged frame must see an acknowledgement move within this (honest paths).</summary>
    public int AckStallBoundMs = 45000;

    public string Describe()
    {
        var b = new StringBuilder();
        b.Append("traffic ").Append(TrafficMs).Append(" ms, relay ").Append(RelayMin).Append('-').Append(RelayMax)
         .Append(" ms, direct ").Append(DirectMin).Append('-').Append(DirectMax).Append(" ms, frames ")
         .Append(IntervalA).Append('/').Append(IntervalB).Append(" ms, stalls ").Append(StallPerSec.ToString("0.000"))
         .Append("/s, relay window ").Append(ConfigA.RelayWindowBytes).Append('/').Append(ConfigA.RelayWindowFrames);
        if (RelayDeathAt >= 0) b.Append(", relay dies at ").Append(RelayDeathAt);
        if (Broken)
            b.Append(", broken: direct loss ").Append(DirectLoss.ToString("0.0000")).Append(" dup ").Append(DirectDup.ToString("0.0000"))
             .Append(" reorder ").Append(DirectReorder).Append(", relay loss ").Append(RelayLoss.ToString("0.0000"))
             .Append(" dup ").Append(RelayDup.ToString("0.0000")).Append(" reorder ").Append(RelayReorder);
        return b.ToString();
    }
}

internal sealed class Side
{
    public string Name;
    public int Tag;
    public PeerLink Link;
    public FakeEnd Relay;
    public LinkConfig Config;
    public int Interval;
    public readonly List<int> Lengths = new List<int>();
    public readonly List<long> SentAt = new List<long>();
    public long PendingBurst;
    public int Received;
    public long NextTick, StallUntil, DrainStallUntil, EnableAt;
    public FakeEnd PendingAttach;
    public long PendingAttachAt;
    public long LastAcked, AckWaitStart = -1, MaxAckStall, MaxLatency, EndedAt = -1;
    public long Stalls, PayloadSent;
    public DirectState LastDirect;
    public LinkPath LastPath;
}

internal sealed class World
{
    public readonly SimClock Clock = new SimClock();
    public readonly Scenario S;
    public readonly Side A, B;
    public readonly bool Verbose;
    public readonly StringBuilder Log = new StringBuilder();
    private readonly Random _rng;
    private readonly byte[] _scratch = new byte[LinkWire.MaxFrame];
    private FakeEnd _dA, _dB;
    private long _attemptAt = -1, _fateAt = -1, _attemptOver = -1;
    private Fate _fate;
    private bool _openSet;
    private long _attachedA = -1, _attachedB = -1;
    public int Attempts;
    public string Failure;
    public long Ticks;
    public long RelayMaxFrames, RelayMaxBytes, RelayMaxDataFrames, RelayMaxDataBytes;
    public readonly Dictionary<string, int> DirectEnds = new Dictionary<string, int>();
    private readonly List<Channel> _relayChannels = new List<Channel>();

    public World(Scenario scenario, bool verbose = false)
    {
        S = scenario;
        Verbose = verbose;
        _rng = new Random((int)(scenario.Seed ^ (scenario.Seed >> 32)));
        FakeEnd.Pair(Clock, _rng, S.RelayMin, S.RelayMax, "relay", out var ra, out var rb);
        ra.Out.Fifo = rb.Out.Fifo = !S.RelayReorder;
        ra.Out.Loss = rb.Out.Loss = S.RelayLoss;
        ra.Out.Dup = rb.Out.Dup = S.RelayDup;
        _relayChannels.Add(ra.Out);
        _relayChannels.Add(rb.Out);
        A = NewSide("A", 1, ra, S.ConfigA, S.IntervalA);
        B = NewSide("B", 2, rb, S.ConfigB, S.IntervalB);
        if (S.RelayDeathAt >= 0) ra.Fail(S.RelayDeathAt, S.RelayDeathAt);
    }

    private Side NewSide(string name, int tag, FakeEnd relay, LinkConfig config, int interval)
    {
        var side = new Side
        {
            Name = name, Tag = tag, Relay = relay, Config = config, Interval = interval,
            Link = new PeerLink(relay, config, 0),
            EnableAt = _rng.Next(0, S.EnableMaxMs + 1),
            NextTick = _rng.Next(0, interval + 1),
        };
        return side;
    }

    private void Note(string text)
    {
        if (Verbose) Log.Append(Clock.Now.ToString().PadLeft(8)).Append(' ').Append(text).Append('\n');
    }

    private int Between(int min, int max) => max > min ? _rng.Next(min, max + 1) : min;

    // ---- the run ----------------------------------------------------------------------------

    /// <summary>Runs to the end; null when every property held, else what broke.</summary>
    public string Run()
    {
        var limit = (long)S.TrafficMs + S.QuiesceMs;
        while (Failure == null)
        {
            var side = A.NextTick <= B.NextTick ? A : B;
            Clock.Now = side.NextTick;
            Events();
            TickSide(side);
            Ticks++;
            if (Failure != null) break;
            if (Finished()) break;
            if (Clock.Now > limit)
            {
                Failure = "no progress: " + State();
                break;
            }
        }
        foreach (var channel in _relayChannels)
        {
            if (channel.MaxInTransit > RelayMaxFrames) RelayMaxFrames = channel.MaxInTransit;
            if (channel.MaxInTransitBytes > RelayMaxBytes) RelayMaxBytes = channel.MaxInTransitBytes;
            if (channel.MaxInTransitData > RelayMaxDataFrames) RelayMaxDataFrames = channel.MaxInTransitData;
            if (channel.MaxInTransitDataBytes > RelayMaxDataBytes) RelayMaxDataBytes = channel.MaxInTransitDataBytes;
        }
        return Failure;
    }

    public string State()
    {
        string One(Side s, Side peer) =>
            s.Name + ": sent " + s.Lengths.Count + ", got " + s.Received + "/" + peer.Lengths.Count + ", unacked " + s.Link.UnackedFrames +
            " (" + s.Link.UnackedBytes + " B), acked " + s.Link.Acked + ", next " + s.Link.NextToDeliver + ", reorder " + s.Link.ReorderFrames +
            ", path " + s.Link.SendPath + ", direct " + s.Link.DirectState + (s.Link.DirectEndReason != null ? " (" + s.Link.DirectEndReason + ")" : "") +
            (s.Link.Ended ? ", ENDED " + s.Link.EndReason + " at " + s.EndedAt : "") + ", output " + s.Link.OutputFrames;
        return "t=" + Clock.Now + "; " + One(A, B) + "; " + One(B, A);
    }

    private bool Finished()
    {
        var now = Clock.Now;
        if (A.Link.Ended || B.Link.Ended)
        {
            if (!S.RelayBroken && S.RelayDeathAt < 0)
            {
                Failure = "a link ended although the relay held: " + State();
                return true;
            }
            if (!S.RelayBroken)
            {
                foreach (var s in new[] { A, B })
                    if (s.Link.Ended && s.Link.EndReason != "relay_lost")
                    {
                        Failure = s.Name + " ended with " + s.Link.EndReason + ", expected relay_lost: " + State();
                        return true;
                    }
            }
            if (A.Link.Ended && B.Link.Ended)
            {
                if (A.Link.OutputFrames == 0 && B.Link.OutputFrames == 0) return true;
                return false;
            }
            var first = A.Link.Ended ? A.EndedAt : B.EndedAt;
            if (now - first > S.EndBoundMs)
            {
                Failure = "one side ended, the other still runs " + (now - first) + " ms later: " + State();
                return true;
            }
            return false;
        }
        if (now < S.TrafficMs) return false;
        if (A.PendingBurst > 0 || B.PendingBurst > 0) return false;
        return A.Received == B.Lengths.Count && B.Received == A.Lengths.Count &&
               A.Link.UnackedFrames == 0 && B.Link.UnackedFrames == 0 && A.Link.OutputFrames == 0 && B.Link.OutputFrames == 0;
    }

    // ---- direct attempts --------------------------------------------------------------------

    private void Events()
    {
        var now = Clock.Now;
        if (S.NoDirect) return;
        if (_attemptAt < 0 && A.Link.Numbering && B.Link.Numbering)
            _attemptAt = Math.Max(A.EnableAt, B.EnableAt) + Between(S.FirstAttemptMin, S.FirstAttemptMax);
        if (_attemptAt >= 0 && now >= _attemptAt && _dA == null && !A.Link.Ended && !B.Link.Ended) StartAttempt();
        if (_dA != null)
        {
            if (!_openSet && _attachedA >= 0 && _attachedB >= 0)
            {
                _openSet = true;
                var both = Math.Max(_attachedA, _attachedB);
                if (_fate != Fate.NeverOpens)
                {
                    _dA.OpenAt = both + Between(S.OpenMin, S.OpenMax);
                    _dB.OpenAt = both + Between(S.OpenMin, S.OpenMax);
                }
                _fateAt = Math.Max(_dA.OpenAt == long.MaxValue ? both : _dA.OpenAt, _dB.OpenAt == long.MaxValue ? both : _dB.OpenAt) +
                          Between(S.LifeMin, S.LifeMax);
            }
            if (_fateAt >= 0 && now >= _fateAt) ApplyFate();
            // The attempt is over once each side that attached it has let go of it.
            var aDone = _dA.ClosedHere || A.Link.Ended;
            var bDone = _dB.ClosedHere || B.Link.Ended || (_fate == Fate.OneSided);
            if (aDone && bDone && _attemptOver < 0)
            {
                _attemptOver = now;
                _attemptAt = now + Between(S.GapMin, S.GapMax);
                _dA = _dB = null;
            }
        }
    }

    private void StartAttempt()
    {
        var now = Clock.Now;
        Attempts++;
        FakeEnd.Pair(Clock, _rng, S.DirectMin, S.DirectMax, "direct" + Attempts, out var a, out var b);
        foreach (var end in new[] { a, b })
        {
            end.Out.Fifo = !S.DirectReorder;
            end.Out.Loss = S.DirectLoss;
            end.Out.Dup = S.DirectDup;
            end.OpenAt = long.MaxValue;
            end.CloseDelay = Between(1, 150);
        }
        _dA = a;
        _dB = b;
        _openSet = false;
        _attachedA = _attachedB = -1;
        _fateAt = -1;
        _attemptOver = -1;
        _fate = PickFate();
        A.PendingAttach = a;
        A.PendingAttachAt = now + Between(0, 300);
        if (_fate != Fate.OneSided)
        {
            B.PendingAttach = b;
            B.PendingAttachAt = now + Between(0, 300);
        }
        Note("attempt " + Attempts + " (" + _fate + ")");
    }

    private Fate PickFate()
    {
        double total = 0;
        foreach (var w in S.FateWeights) total += w;
        var x = _rng.NextDouble() * total;
        for (var i = 0; i < S.FateWeights.Length; i++)
        {
            x -= S.FateWeights[i];
            if (x < 0) return (Fate)i;
        }
        return Fate.Lives;
    }

    private void ApplyFate()
    {
        var now = Clock.Now;
        _fateAt = -1;
        Note("fate " + _fate + " for attempt " + Attempts);
        switch (_fate)
        {
            case Fate.Fail:
                _dA.Fail(now + Between(0, 200), now + Between(0, 200));
                break;
            case Fate.Blackhole:
                _dA.Out.Blackhole = _dB.Out.Blackhole = true;
                break;
            case Fate.BlackholeAB:
                _dA.Out.Blackhole = true;
                break;
            case Fate.BlackholeBA:
                _dB.Out.Blackhole = true;
                break;
            case Fate.DelaySpike:
                _dA.Out.MinDelay = _dB.Out.MinDelay = Between(3000, 6000);
                _dA.Out.MaxDelay = _dB.Out.MaxDelay = _dA.Out.MinDelay + 2000;
                break;
            case Fate.Replace:
                _dA = _dB = null;
                _attemptAt = now;
                StartAttempt();
                break;
        }
    }

    // ---- one side's frame -------------------------------------------------------------------

    private void TickSide(Side s)
    {
        var now = Clock.Now;
        var peer = s == A ? B : A;
        if (now < s.StallUntil)
        {
            s.NextTick = s.StallUntil;
            return;
        }
        if (!s.Link.Numbering && now >= s.EnableAt && !s.Link.Ended)
        {
            s.Link.EnableNumbering();
            Note(s.Name + " numbers from now on");
        }
        if (s.PendingAttach != null && now >= s.PendingAttachAt)
        {
            var end = s.PendingAttach;
            s.PendingAttach = null;
            if (s == A) _attachedA = now;
            else _attachedB = now;
            var ok = s.Link.AttachDirect(end);
            Note(s.Name + " attaches " + end.Name + (ok ? "" : " (refused)"));
        }
        if (now < S.TrafficMs && !s.Link.Ended) Generate(s);
        else SendBurst(s);
        s.Link.Tick(now);
        if (s.Link.Ended && s.EndedAt < 0)
        {
            s.EndedAt = now;
            Note(s.Name + " ENDED: " + s.Link.EndReason);
        }
        if (now >= s.DrainStallUntil) Drain(s, peer);
        Check(s, peer);
        Watch(s);
        if (S.StallPerSec > 0 && _rng.NextDouble() < S.StallPerSec * s.Interval / 1000.0)
        {
            s.StallUntil = now + Between(S.StallMin, S.StallMax);
            s.Stalls++;
            Note(s.Name + " stalls until " + s.StallUntil);
        }
        if (S.DrainStallPerSec > 0 && _rng.NextDouble() < S.DrainStallPerSec * s.Interval / 1000.0)
            s.DrainStallUntil = now + Between(100, S.DrainStallMax);
        s.NextTick = now + Math.Max(1, s.Interval + Between(-S.Jitter, S.Jitter));
    }

    private void Watch(Side s)
    {
        if (!Verbose) return;
        if (s.Link.DirectState != s.LastDirect)
        {
            Note(s.Name + " direct " + s.LastDirect + " -> " + s.Link.DirectState + (s.Link.DirectEndReason != null ? " (" + s.Link.DirectEndReason + ")" : ""));
            s.LastDirect = s.Link.DirectState;
        }
        if (s.Link.SendPath != s.LastPath)
        {
            Note(s.Name + " sends on " + s.Link.SendPath + " (acked " + s.Link.Acked + ", next seq " + s.Link.NextSeq + ")");
            s.LastPath = s.Link.SendPath;
        }
    }

    private void Generate(Side s)
    {
        // Before numbering a frame goes out unpaced, as today; the game sends only its small join
        // traffic before the LINK_CAPS exchange, so the bigger frames wait until then.
        if (_rng.NextDouble() < S.SmallPerTick) SendOne(s, Between(S.SmallMin, Math.Min(S.SmallMax, s.Link.Numbering ? int.MaxValue : 300)));
        if (!s.Link.Numbering) return;
        if (_rng.NextDouble() < S.MediumPerTick) SendOne(s, Between(S.SmallMin, S.MediumMax));
        var burst = s == A ? S.BurstPerSecA : S.BurstPerSecB;
        if (burst > 0 && _rng.NextDouble() < burst * s.Interval / 1000.0) s.PendingBurst += Between(S.BurstMin, S.BurstMax);
        SendBurst(s);
    }

    private void SendBurst(Side s)
    {
        while (s.PendingBurst > 0 && !s.Link.Ended && s.Link.Numbering && s.Link.UnackedBytes < S.Backpressure)
        {
            var size = (int)Math.Min(s.PendingBurst, LinkWire.MaxFrame);
            if (size < 5) size = 5;
            s.PendingBurst -= size;
            if (!SendOne(s, size)) break;
        }
        if (s.Link.Ended) s.PendingBurst = 0;
    }

    private static byte Pattern(int tag, int index, int i) => (byte)(index * 131 + i * 7 + tag * 29);

    private bool SendOne(Side s, int size)
    {
        if (s.Link.Ended) return false;
        var index = s.Lengths.Count;
        _scratch[0] = 0x01;
        LinkWire.WriteU32(_scratch, 1, (uint)index);
        for (var i = 5; i < size; i++) _scratch[i] = Pattern(s.Tag, index, i);
        if (!s.Link.Send(_scratch, 0, size)) return false;
        s.Lengths.Add(size);
        s.SentAt.Add(Clock.Now);
        s.PayloadSent += size;
        return true;
    }

    private void Drain(Side s, Side peer)
    {
        while (s.Link.TryTake(out var array, out var offset, out var count))
        {
            var index = s.Received;
            if (index >= peer.Lengths.Count)
            {
                Failure = s.Name + " was handed a frame its peer never sent (index " + index + "): " + State();
                return;
            }
            if (count != peer.Lengths[index] || array[offset] != 0x01 || LinkWire.ReadU32(array, offset + 1) != (uint)index)
            {
                Failure = s.Name + " expected frame " + index + " (" + peer.Lengths[index] + " B), got " + count + " B, index " +
                          (count >= 5 ? LinkWire.ReadU32(array, offset + 1).ToString() : "?") + ": " + State();
                return;
            }
            // Content: the first and last 64 bytes and a stride through the middle.
            for (var i = 5; i < count; i = i < 64 || i >= count - 64 ? i + 1 : Math.Min(i + 997, count - 64))
                if (array[offset + i] != Pattern(peer.Tag, index, i))
                {
                    Failure = s.Name + ": frame " + index + " corrupted at byte " + i + ": " + State();
                    return;
                }
            var latency = Clock.Now - peer.SentAt[index];
            if (latency > s.MaxLatency) s.MaxLatency = latency;
            s.Received++;
        }
    }

    private void Check(Side s, Side peer)
    {
        var link = s.Link;
        var c = s.Config;
        if (link.UnackedFrames > c.MaxRetainedFrames || link.UnackedBytes > c.MaxRetainedBytes)
            Failure = s.Name + " retains more than its bound: " + State();
        else if (link.ReorderFrames > c.MaxReorderFrames || link.ReorderBytes > c.MaxReorderBytes)
            Failure = s.Name + " reorder buffer above its bound: " + State();
        else if (link.RelayInflightFrames > c.RelayWindowFrames || link.RelayInflightBytes > c.RelayWindowBytes)
            Failure = s.Name + " relay window exceeded: " + link.RelayInflightFrames + " frames, " + link.RelayInflightBytes + " B";
        // Measured whenever a frame goes on the direct path (just after a switch the window still
        // counts the relay's frames in flight, and nothing goes direct until they are acknowledged).
        else if (link.Stats.MaxDirectInflightBytes > c.DirectWindowBytes)
            Failure = s.Name + " direct window exceeded: " + link.Stats.MaxDirectInflightBytes + " B";
        else if (link.OutputBytes > c.MaxOutputBytes + c.MaxReorderBytes + LinkWire.MaxWire)
            Failure = s.Name + " output above its bound: " + link.OutputBytes + " B";
        if (Failure != null) return;
        // What this side has in the relay's queue to the peer: never more than its window allows.
        var toPeer = s.Relay.Out;
        if (S.RelayDup == 0 && (toPeer.InTransitData > c.RelayWindowFrames || toPeer.InTransitDataBytes > c.RelayWindowBytes))
            Failure = s.Name + " has " + toPeer.InTransitData + " frames / " + toPeer.InTransitDataBytes + " B of data in the relay queue, window " +
                      c.RelayWindowFrames + " / " + c.RelayWindowBytes + ": " + State();
        else if (S.RelayDup == 0 && (toPeer.InTransit > 1024 || toPeer.InTransitBytes > 1024 * 1024))
            Failure = s.Name + " would overflow the relay's queue: " + toPeer.InTransit + " frames, " + toPeer.InTransitBytes + " B";
        if (Failure != null) return;
        // Progress: acknowledgements move whenever something waits for one (honest paths).
        if (link.UnackedFrames == 0 || link.Ended) s.AckWaitStart = -1;
        else if (s.AckWaitStart < 0 || link.Acked != s.LastAcked) s.AckWaitStart = Clock.Now;
        s.LastAcked = link.Acked;
        if (s.AckWaitStart >= 0)
        {
            var stall = Clock.Now - s.AckWaitStart;
            if (stall > s.MaxAckStall) s.MaxAckStall = stall;
            if (!S.RelayBroken && S.RelayDeathAt < 0 && stall > S.AckStallBoundMs)
                Failure = s.Name + " waited " + stall + " ms for an acknowledgement: " + State();
        }
    }
}
