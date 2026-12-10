// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// The four cases of docs/research/direct-path.md 6.3 on two links with hand-placed events, and
// the check that a link in steady state allocates nothing per frame.

using System;
using System.Collections.Generic;
using K2C.Mod.Net.Links;

internal static partial class Program
{
    /// <summary>Two links, a relay, and direct paths opened and broken by the test.</summary>
    private sealed class Duo
    {
        public readonly SimClock Clock = new SimClock();
        public readonly Random Rng = new Random(7);
        public readonly FakeEnd RelayA, RelayB;
        public readonly PeerLink A, B;
        public FakeEnd DirectA, DirectB;
        public readonly List<byte[]> SentA = new List<byte[]>(), SentB = new List<byte[]>();
        public readonly List<long> SentAtA = new List<long>(), SentAtB = new List<long>();
        public int GotA, GotB; // frames each side has been handed, in order
        public long MaxLatencyAtB;
        public bool StallB;
        private int _counter;

        public Duo(int relayMin, int relayMax, bool numbering = true, LinkConfig configA = null, LinkConfig configB = null)
        {
            FakeEnd.Pair(Clock, Rng, relayMin, relayMax, "relay", out RelayA, out RelayB);
            A = new PeerLink(RelayA, configA ?? LinkConfig.ForHost(), 0);
            B = new PeerLink(RelayB, configB ?? LinkConfig.ForJoiner(), 0);
            if (numbering)
            {
                A.EnableNumbering();
                B.EnableNumbering();
            }
        }

        public long Now => Clock.Now;

        public void Send(PeerLink from, int size)
        {
            var frame = new byte[size];
            frame[0] = 0x01;
            for (var i = 1; i < size; i++) frame[i] = (byte)(_counter * 7 + i);
            _counter++;
            Check(from.Send(frame), "send");
            (from == A ? SentA : SentB).Add(frame);
            (from == A ? SentAtA : SentAtB).Add(Clock.Now);
        }

        /// <summary>Runs both sides at 60 frames a second; <paramref name="each"/> runs before every frame.</summary>
        public void Run(int ms, Action each = null)
        {
            var end = Clock.Now + ms;
            while (Clock.Now < end)
            {
                Clock.Now += 16;
                each?.Invoke();
                A.Tick(Clock.Now);
                Drain(A, SentB, ref GotA, null);
                if (StallB) continue;
                B.Tick(Clock.Now);
                Drain(B, SentA, ref GotB, SentAtA);
            }
        }

        private void Drain(PeerLink link, List<byte[]> sent, ref int got, List<long> sentAt)
        {
            while (link.TryTake(out var array, out var offset, out var count))
            {
                Check(got < sent.Count, "handed a frame never sent");
                var expected = sent[got];
                Check(count == expected.Length, "frame " + got + ": " + count + " bytes, expected " + expected.Length);
                for (var i = 0; i < count; i++)
                    if (array[offset + i] != expected[i]) throw new Exception("frame " + got + " differs at byte " + i);
                if (sentAt != null && Clock.Now - sentAt[got] > MaxLatencyAtB) MaxLatencyAtB = Clock.Now - sentAt[got];
                got++;
            }
        }

        public void OpenDirect(int delayMin, int delayMax, int openAfter)
        {
            FakeEnd.Pair(Clock, Rng, delayMin, delayMax, "direct", out DirectA, out DirectB);
            DirectA.OpenAt = DirectB.OpenAt = Clock.Now + openAfter;
            Check(A.AttachDirect(DirectA) && B.AttachDirect(DirectB), "attach");
        }

        public bool AllDelivered => GotB == SentA.Count && GotA == SentB.Count;

        public void Settle(int maxMs = 30000)
        {
            for (var t = 0; t < maxMs && !(AllDelivered && A.UnackedFrames == 0 && B.UnackedFrames == 0); t += 16) Run(16);
            Check(AllDelivered, "everything delivered: A got " + GotA + "/" + SentB.Count + ", B got " + GotB + "/" + SentA.Count);
            Check(A.UnackedFrames == 0 && B.UnackedFrames == 0, "everything acknowledged");
            Check(!A.Ended && !B.Ended, "links up: " + A.EndReason + " / " + B.EndReason);
        }
    }

    private static void Cases()
    {
        Test("case 1: start on the relay", () =>
        {
            var duo = new Duo(30, 60, numbering: false);
            for (var i = 0; i < 50; i++)
            {
                duo.Send(duo.A, 40);
                duo.Send(duo.B, 40);
            }
            duo.Run(500);
            duo.A.EnableNumbering();
            duo.Run(200);
            duo.B.EnableNumbering();
            duo.Run(1000, () =>
            {
                duo.Send(duo.A, 200);
                duo.Send(duo.B, 100);
            });
            duo.Settle();
            Equal(50L, duo.A.Stats.PlainSent, "plain frames from A");
            Equal(50L, duo.B.Stats.PlainDelivered, "plain frames B was handed");
            Equal(LinkPath.Relay, duo.A.SendPath, "A on the relay");
            Equal(DirectState.None, duo.A.DirectState, "no direct path");
            Equal(duo.A.Stats.FramesSent * 5, duo.A.Stats.DataHeaderBytes, "5 bytes per numbered frame");
            Equal(0L, duo.A.Stats.RetransmittedFrames, "nothing sent twice");
        });

        Test("case 1b: plain frames still on the relay when the first numbered ones go direct", () =>
        {
            // Found by the tight property schedules: the first LDATA overtook plain frames.
            var duo = new Duo(300, 300, numbering: false);
            duo.A.EnableNumbering();
            duo.Run(100);
            duo.Run(200, () => duo.Send(duo.B, 50)); // plain, 300 ms on the relay
            duo.B.EnableNumbering();
            duo.OpenDirect(5, 5, 0);
            duo.Run(250, () => duo.Send(duo.B, 60)); // numbered; direct after ~30 ms
            duo.Settle();
            Check(duo.B.Stats.PlainSent > 10 && duo.B.Stats.DirectFrames > 0, "plain frames, then direct ones");
            Check(duo.A.Stats.MaxReorderFrames > 0, "direct frames waited for the plain ones");
            Equal(duo.B.Stats.PlainSent, duo.A.Stats.PlainDelivered, "every plain frame handed over");
        });

        Test("case 2: move to direct; the relay's frames in flight are waited for", () =>
        {
            var duo = new Duo(300, 300);
            duo.Run(1000, () => duo.Send(duo.A, 300));
            var attachAt = duo.Now;
            duo.OpenDirect(10, 10, 50);
            long switchedAt = -1;
            duo.Run(3000, () =>
            {
                duo.Send(duo.A, 300);
                duo.Send(duo.B, 100);
                if (switchedAt < 0 && duo.A.SendPath == LinkPath.Direct) switchedAt = duo.Now;
            });
            duo.Settle();
            Check(switchedAt > 0, "A switched");
            // Open after 50 ms, then one PROBE round trip of 2 x 10 ms, each leg waiting for a frame of 16 ms.
            Check(switchedAt - attachAt <= 50 + 2 * 10 + 4 * 16, "switch " + (switchedAt - attachAt) + " ms after attaching");
            Equal(LinkPath.Direct, duo.B.SendPath, "B switched too");
            Equal(1L, duo.A.Stats.SwitchesToDirect, "one switch");
            Check(duo.B.Stats.MaxReorderFrames >= 10, "direct frames overtook the relay's and waited: " + duo.B.Stats.MaxReorderFrames);
            Equal(0L, duo.A.Stats.RetransmittedFrames, "nothing sent twice");
            Equal(0L, duo.B.Stats.DuplicatesReceived, "no duplicates");
            Equal(0, duo.A.RelayInflightFrames, "nothing left on the relay");
        });

        Test("case 3a: the direct path fails mid-game", () =>
        {
            var duo = new Duo(80, 120);
            duo.OpenDirect(100, 100, 50);
            duo.Run(2000, () => duo.Send(duo.A, 500));
            Equal(LinkPath.Direct, duo.A.SendPath, "on direct");
            var failAt = duo.Now;
            duo.DirectA.Fail(failAt, failAt + 30);
            long backAt = -1;
            duo.Run(3000, () =>
            {
                duo.Send(duo.A, 500);
                if (backAt < 0 && duo.A.SendPath == LinkPath.Relay) backAt = duo.Now;
            });
            duo.Settle();
            Check(backAt >= 0 && backAt - failAt <= 32, "back on the relay " + (backAt - failAt) + " ms after the failure");
            Check(duo.A.Stats.RetransmittedFrames > 0, "the frames in flight were sent again");
            Equal("closed", duo.A.DirectEndReason, "A's reason");
            Equal(LinkPath.Relay, duo.B.SendPath, "B back too");
        });

        Test("case 3b: the direct path goes silent", () =>
        {
            var duo = new Duo(40, 60);
            duo.OpenDirect(10, 20, 50);
            duo.Run(2000, () => duo.Send(duo.A, 200));
            var blackAt = duo.Now;
            duo.DirectA.Out.Blackhole = duo.DirectB.Out.Blackhole = true;
            long aBack = -1, bBack = -1;
            duo.Run(8000, () =>
            {
                duo.Send(duo.A, 200);
                duo.Send(duo.B, 50);
                if (aBack < 0 && duo.A.DirectState == DirectState.Dead) aBack = duo.Now;
                if (bBack < 0 && duo.B.DirectState == DirectState.Dead) bBack = duo.Now;
            });
            duo.Settle();
            Check(aBack > 0 && bBack > 0, "both gave it up");
            var detect = Math.Max(aBack, bBack) - blackAt;
            Check(detect >= 4000 && detect <= 5200, "silence noticed after " + detect + " ms");
            Equal("silent", duo.A.DirectEndReason, "reason");
            Check(duo.MaxLatencyAtB <= 4000 + 1200 + 200, "the game saw a stall of at most " + duo.MaxLatencyAtB + " ms");
        });

        Test("case 3c: the direct path goes silent one way", () =>
        {
            var duo = new Duo(40, 60);
            duo.OpenDirect(10, 20, 50);
            duo.Run(2000, () =>
            {
                duo.Send(duo.A, 200);
                duo.Send(duo.B, 200);
            });
            var blackAt = duo.Now;
            duo.DirectA.Out.Blackhole = true; // A to B only
            long bothBack = -1;
            duo.Run(15000, () =>
            {
                duo.Send(duo.A, 200);
                duo.Send(duo.B, 200);
                if (bothBack < 0 && duo.A.SendPath == LinkPath.Relay && duo.B.SendPath == LinkPath.Relay) bothBack = duo.Now;
            });
            duo.Settle();
            Check(bothBack > 0 && bothBack - blackAt <= 6000, "both on the relay " + (bothBack - blackAt) + " ms later");
        });

        Test("case 4: the direct path comes back", () =>
        {
            var duo = new Duo(40, 60);
            duo.OpenDirect(10, 20, 50);
            duo.Run(1000, () => duo.Send(duo.A, 100));
            var dead = duo.DirectA;
            duo.DirectA.Fail(duo.Now, duo.Now + 20);
            duo.Run(1000, () => duo.Send(duo.A, 100));
            Equal(LinkPath.Relay, duo.A.SendPath, "on the relay");
            Check(!duo.A.AttachDirect(dead), "the dead path is not taken back");
            duo.OpenDirect(10, 20, 200);
            duo.Run(2000, () =>
            {
                duo.Send(duo.A, 100);
                duo.Send(duo.B, 100);
            });
            duo.Settle();
            Equal(LinkPath.Direct, duo.A.SendPath, "direct again");
            Equal(2L, duo.A.Stats.SwitchesToDirect, "two switches to direct");
            Equal(1L, duo.A.Stats.SwitchesToRelay, "one back");
        });

        Test("case: a peer whose game stalls keeps the direct path", () =>
        {
            var duo = new Duo(40, 60);
            duo.OpenDirect(10, 20, 50);
            duo.Run(2000, () => duo.Send(duo.A, 200));
            duo.StallB = true;
            duo.Run(10000, () => duo.Send(duo.A, 200));
            duo.StallB = false;
            duo.Run(2000, () => duo.Send(duo.A, 200));
            duo.Settle();
            Equal(0L, duo.A.Stats.DirectDeaths + duo.B.Stats.DirectDeaths, "no direct death");
            Equal(LinkPath.Direct, duo.A.SendPath, "A still direct");
        });

        Test("case: a backlog resent on the relay is paced", () =>
        {
            var configA = LinkConfig.ForHost();
            var duo = new Duo(50, 50, configA: configA);
            duo.OpenDirect(10, 10, 50);
            duo.Run(1000);
            Equal(LinkPath.Direct, duo.A.SendPath, "on direct");
            duo.StallB = true; // B reads nothing: A's direct window fills
            duo.Run(500, () =>
            {
                while (duo.A.UnackedBytes < 4 * 1024 * 1024) duo.Send(duo.A, LinkWire.MaxFrame);
            });
            Check(duo.A.UnackedBytes >= 3 * 1024 * 1024, "a backlog: " + duo.A.UnackedBytes);
            duo.DirectA.Fail(duo.Now, duo.Now); // dies with the window full
            duo.StallB = false;
            duo.Run(100);
            Equal(LinkPath.Relay, duo.A.SendPath, "resending on the relay");
            duo.Settle(60000);
            var channel = duo.RelayA.Out;
            Check(channel.MaxInTransitDataBytes <= configA.RelayWindowBytes, "relay queue held " + channel.MaxInTransitDataBytes + " B of data");
            Check(channel.MaxInTransitData <= configA.RelayWindowFrames, "relay queue held " + channel.MaxInTransitData + " frames of data");
            Check(channel.MaxInTransitBytes <= 1024 * 1024 && channel.MaxInTransit <= 1024, "within the relay's own queue limit");
            Check(duo.A.Stats.RetransmittedFrames > 0, "resent");
        });
    }

    // ---- no allocation per frame -------------------------------------------------------------

    private static void Allocation()
    {
        Test("steady state allocates nothing per frame", () =>
        {
            var pool = new Dictionary<int, Stack<byte[]>>();
            var ra = new PooledEnd(pool);
            var rb = new PooledEnd(pool);
            ra.Other = rb;
            rb.Other = ra;
            var a = new PeerLink(ra, new LinkConfig(), 0);
            var b = new PeerLink(rb, new LinkConfig(), 0);
            a.EnableNumbering();
            b.EnableNumbering();
            var frame = new byte[200];
            frame[0] = 1;
            long now = 0;
            long delivered = 0;
            void Step()
            {
                now += 16;
                a.Send(frame);
                a.Send(frame);
                b.Send(frame);
                a.Tick(now);
                ra.ReclaimControl();
                b.Tick(now);
                rb.ReclaimControl();
                while (b.TryTake(out var array, out _, out _))
                {
                    delivered++;
                    rb.Return(array);
                }
                while (a.TryTake(out var array, out _, out _))
                {
                    delivered++;
                    ra.Return(array);
                }
            }
            for (var i = 0; i < 3000; i++) Step();
            var before = GC.GetAllocatedBytesForCurrentThread();
            var deliveredBefore = delivered;
            for (var i = 0; i < 20000; i++) Step();
            var allocated = GC.GetAllocatedBytesForCurrentThread() - before;
            var frames = delivered - deliveredBefore;
            Check(frames >= 59000, "frames: " + frames);
            Check(allocated < 2048, allocated + " bytes allocated for " + frames + " frames");
            Console.WriteLine("  info: " + frames + " frames, " + allocated + " bytes allocated in steady state");
        });
    }
}
