// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Tests of port/mod/K2C.Mod/Net/Links (PeerLink) on simulated paths and a simulated clock.
//   K2C.Links.Tests unit                         all tables, 12000 property schedules (fixed seeds), a 6 h soak
//   K2C.Links.Tests tables                       the table tests only
//   K2C.Links.Tests property <honest> <broken> [base-seed]   property tests only
//   K2C.Links.Tests replay honest|broken <seed>  one schedule again, with its event log
//   K2C.Links.Tests soak [hours]                 the soak alone (default 6 simulated hours)
// The unit mode's base seed is fixed (or K2C_LINKS_SEED); every failing schedule prints its seed.
// Prints one line per test ("ok <name>" / "FAIL <name>: why") and a summary; exit code 1 on failure.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using K2C.Mod.Net.Links;

internal static partial class Program
{
    private static int _passed, _failed;

    private static int Main(string[] args)
    {
        var mode = args.Length > 0 ? args[0] : "unit";
        var watch = Stopwatch.StartNew();
        switch (mode)
        {
            case "unit":
                Wire();
                Hostile();
                Bounds();
                Cases();
                Allocation();
                var seed = BaseSeed(null);
                PropertyRun("honest", 5000, seed, false);
                PropertyRun("broken", 5000, seed, true);
                PropertyRun("tight", 2000, seed, false, tight: true);
                Soak(6.0);
                break;
            case "tables":
                Wire();
                Hostile();
                Bounds();
                Cases();
                Allocation();
                break;
            case "property":
                var b = BaseSeed(args.Length > 3 ? args[3] : null);
                PropertyRun("honest", args.Length > 1 ? int.Parse(args[1]) : 2000, b, false);
                PropertyRun("broken", args.Length > 2 ? int.Parse(args[2]) : 1000, b, true);
                PropertyRun("tight", args.Length > 1 ? int.Parse(args[1]) / 4 : 500, b, false, tight: true);
                break;
            case "replay" when args.Length > 2:
                return Replay(args[1], ParseSeed(args[2]));
            case "soak":
                Soak(args.Length > 1 ? double.Parse(args[1], System.Globalization.CultureInfo.InvariantCulture) : 6.0);
                break;
            default:
                Console.WriteLine("usage: K2C.Links.Tests unit | property <honest> <broken> [seed] | replay honest|broken|tight <seed> | soak [hours]");
                return 2;
        }
        Console.WriteLine($"summary: {_passed} passed, {_failed} failed ({watch.Elapsed.TotalSeconds:0.0} s)");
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

    private static string Hex(byte[] bytes, int count = -1)
    {
        var n = count < 0 ? bytes.Length : Math.Min(count, bytes.Length);
        return BitConverter.ToString(bytes, 0, n);
    }

    // ---- a link driven by hand -------------------------------------------------------------

    private sealed class Rig
    {
        public readonly RawPath Relay = new RawPath();
        public RawPath Direct;
        public readonly PeerLink Link;
        public long Now;

        public Rig(LinkConfig config = null, bool numbering = true)
        {
            Link = new PeerLink(Relay, config ?? new LinkConfig(), 0);
            if (numbering) Link.EnableNumbering();
        }

        public void Tick(int ms = 16)
        {
            Now += ms;
            Link.Tick(Now);
        }

        public void Run(int ms, int step = 16)
        {
            for (var t = 0; t < ms; t += step) Tick(step);
        }

        /// <summary>Attaches an open direct path; with <paramref name="confirm"/> answers its first PROBE.</summary>
        public void OpenDirect(bool confirm)
        {
            Direct = new RawPath();
            Check(Link.AttachDirect(Direct), "attach");
            Tick();
            Equal(DirectState.Confirming, Link.DirectState, "direct after opening");
            if (!confirm) return;
            var probe = Direct.LastSent(LinkWire.KindProbe);
            Check(probe != null, "a PROBE went out");
            var reply = (byte[])probe.Clone();
            reply[0] = LinkWire.KindProbeReply;
            Direct.Push(reply);
            Tick();
            Equal(DirectState.Up, Link.DirectState, "direct after the reply");
        }

        public void SendFrames(int count, int size)
        {
            var frame = new byte[size];
            frame[0] = 0x01;
            for (var i = 0; i < count; i++) Check(Link.Send(frame, 0, size), "send " + i);
        }

        public List<byte[]> Take()
        {
            var list = new List<byte[]>();
            while (Link.TryTake(out var array, out var offset, out var count))
            {
                var copy = new byte[count];
                Buffer.BlockCopy(array, offset, copy, 0, count);
                list.Add(copy);
            }
            return list;
        }

        public void ExpectEnd(string reason)
        {
            Check(Link.Ended, "link should have ended with " + reason + " (direct " + Link.DirectState + ")");
            Equal(reason, Link.EndReason, "end reason");
        }

        public void ExpectEndTold(byte code)
        {
            var end = Relay.LastSent(LinkWire.KindEnd);
            Check(end != null, "LEND sent on the relay");
            Equal(code, end[1], "LEND reason");
        }
    }

    private static byte[] Data(uint seq, int payload = 10, byte first = 0x01)
    {
        var frame = new byte[LinkWire.DataHeader + payload];
        LinkWire.WriteDataHeader(frame, 0, seq);
        frame[LinkWire.DataHeader] = first;
        for (var i = 1; i < payload; i++) frame[LinkWire.DataHeader + i] = (byte)(seq + i);
        return frame;
    }

    private static byte[] Ack(uint delivered, uint relayCount)
    {
        var frame = new byte[LinkWire.AckSize];
        LinkWire.WriteAck(frame, delivered, relayCount);
        return frame;
    }

    private static byte[] PathFrame(byte which, uint seq)
    {
        var frame = new byte[LinkWire.PathSize];
        LinkWire.WritePath(frame, which, seq);
        return frame;
    }

    // ---- wire format -----------------------------------------------------------------------

    private static void Wire()
    {
        Test("wire: kinds sit beside the mod's own", () =>
        {
            for (var kind = 0x01; kind <= 0x18; kind++) Check(!LinkWire.IsLinkKind((byte)kind) && !LinkWire.IsSignal((byte)kind), "kind " + kind);
            Check(LinkWire.IsSignal(0x20) && LinkWire.IsSignal(0x28) && LinkWire.IsSignal(0x2B), "signalling kinds");
            foreach (var kind in new byte[] { 0x21, 0x23, 0x24, 0x25, 0x26, 0x27 }) Check(LinkWire.IsLinkKind(kind) && !LinkWire.IsSignal(kind), "link kind " + kind);
            Equal(65531, LinkWire.MaxFrame, "largest frame");
        });

        Test("wire: plain before numbering, LDATA after", () =>
        {
            var rig = new Rig(numbering: false);
            Check(rig.Link.Send(new byte[] { 0x10, 1, 65 }), "plain send");
            Equal("10-01-41", Hex(rig.Relay.Sent[0]), "plain frame unchanged");
            Throws<ArgumentException>(() => rig.Link.Send(new byte[] { 0x23, 0 }), "a link kind as a plain frame");
            rig.Link.EnableNumbering();
            rig.Link.Send(new byte[] { 0x01, 0xAA, 0xBB });
            rig.Link.Send(new byte[] { 0x11, 0xCC });
            Equal("21-01-00-00-00-01-AA-BB", Hex(rig.Relay.Sent[1]), "LDATA seq 1");
            Equal("21-02-00-00-00-11-CC", Hex(rig.Relay.Sent[2]), "LDATA seq 2");
            Throws<ArgumentException>(() => rig.Link.Send(new byte[LinkWire.MaxFrame + 1]), "a frame over 65531 bytes");
            Throws<ArgumentException>(() => rig.Link.Send(new byte[0]), "an empty frame");
            var max = new byte[LinkWire.MaxFrame];
            max[0] = 1;
            Check(rig.Link.Send(max), "a 65531-byte frame");
            Equal(LinkWire.MaxWire, rig.Relay.Sent[3].Length, "it fills one relay payload exactly");
        });

        Test("wire: ACK, PROBE, PROBE_REPLY, PATH, LEND", () =>
        {
            var rig = new Rig();
            rig.Relay.Push(Data(1, 3));
            rig.Relay.Push(Data(2, 3));
            rig.Tick();
            Equal("23-02-00-00-00-02-00-00-00", Hex(rig.Relay.LastSent(LinkWire.KindAck)), "ACK delivered 2, relay count 2");
            rig.Direct = new RawPath();
            rig.Link.AttachDirect(rig.Direct);
            rig.Tick();
            var probe = rig.Direct.LastSent(LinkWire.KindProbe);
            Equal(17, probe.Length, "PROBE size");
            Equal(0x00010001u, LinkWire.ReadU32(probe, 1), "PROBE nonce: attempt 1, probe 1");
            Equal((uint)rig.Now, LinkWire.ReadU32(probe, 5), "PROBE time");
            Equal(0u, LinkWire.ReadU32(probe, 9) | LinkWire.ReadU32(probe, 13), "nothing sent on this path yet");
            rig.Direct.Push(new byte[] { 0x24, 9, 8, 7, 6, 5, 4, 3, 2, 0, 0, 0, 0, 0, 0, 0, 0 });
            rig.Tick();
            Equal("25-09-08-07-06-05-04-03-02", Hex(rig.Direct.LastSent(LinkWire.KindProbeReply)), "PROBE_REPLY echoes nonce and time");
            rig.Link.Send(new byte[] { 1 });
            var reply = (byte[])probe.Clone();
            reply[0] = LinkWire.KindProbeReply;
            rig.Direct.Push(reply);
            rig.Tick();
            Equal("26-02-02-00-00-00", Hex(rig.Relay.LastSent(LinkWire.KindPath)), "PATH direct from seq 2");
            rig.Direct.Up = false;
            rig.Tick();
            Equal("26-01-01-00-00-00", Hex(rig.Relay.LastSent(LinkWire.KindPath)), "PATH relay from seq 1 (unacknowledged)");
            rig.Link.Close(true);
            Equal("27-01", Hex(rig.Relay.LastSent(LinkWire.KindEnd)), "LEND closed");
        });

        Test("wire: overhead per frame and per second", () =>
        {
            // 5 bytes per frame; an ACK of 9 bytes at most every 100 ms per path; a keepalive a second.
            var rig = new Rig();
            for (var i = 1; i <= 600; i++)
            {
                rig.Link.Send(new byte[] { 1, 2, 3 });
                rig.Relay.Push(Data((uint)i, 3));
                rig.Tick(16);
                rig.Relay.Push(Ack((uint)i, (uint)i));
            }
            var seconds = rig.Now / 1000.0;
            var acks = rig.Relay.CountSent(LinkWire.KindAck);
            Check(acks <= seconds * 10 + 2, acks + " ACKs in " + seconds + " s");
            Equal(600L * 5, rig.Link.Stats.DataHeaderBytes, "header bytes");
        });
    }

    // ---- a hostile or broken peer -----------------------------------------------------------

    private static void Hostile()
    {
        Test("hostile: acknowledges what was never sent", () =>
        {
            var rig = new Rig();
            rig.SendFrames(3, 10);
            rig.Relay.Push(Ack(4, 0));
            rig.Tick();
            rig.ExpectEnd("bad_ack");
            rig.ExpectEndTold(LinkWire.EndBadAck);
            var rig2 = new Rig();
            rig2.SendFrames(3, 10);
            rig2.Relay.Push(Ack(3, 4));
            rig2.Tick();
            rig2.ExpectEnd("bad_ack");
            var rig3 = new Rig();
            rig3.Relay.Push(Ack(1, 0));
            rig3.Tick();
            rig3.ExpectEnd("bad_ack");
        });

        Test("hostile: an older acknowledgement is not an error", () =>
        {
            var rig = new Rig();
            rig.SendFrames(5, 10);
            rig.Relay.Push(Ack(4, 4));
            rig.Relay.Push(Ack(2, 2));
            rig.Tick();
            Check(!rig.Link.Ended, "still up");
            Equal(4L, rig.Link.Acked, "acked");
            Equal(1, rig.Link.UnackedFrames, "one left");
        });

        Test("hostile: sequence numbers far ahead", () =>
        {
            var rig = new Rig();
            rig.Relay.Push(Data(2));
            rig.Tick();
            rig.ExpectEnd("bad_seq"); // the relay must start at 1
            var rig2 = new Rig();
            rig2.OpenDirect(false);
            rig2.Direct.Push(Data((uint)(1 + rig2.Link.Config.MaxReorderFrames)));
            rig2.Tick();
            rig2.ExpectEnd("seq_ahead");
            var rig3 = new Rig();
            rig3.OpenDirect(false);
            rig3.Direct.Push(Data(uint.MaxValue));
            rig3.Tick();
            rig3.ExpectEnd("seq_ahead");
            Equal(0, rig3.Link.ReorderFrames, "nothing held");
        });

        Test("hostile: sequence number 0, and a gap on one path", () =>
        {
            var rig = new Rig();
            rig.Relay.Push(Data(0));
            rig.Tick();
            rig.ExpectEnd("bad_seq");
            var rig2 = new Rig();
            rig2.Relay.Push(Data(1));
            rig2.Relay.Push(Data(3)); // the relay never skips a frame the receiver lacks
            rig2.Tick();
            rig2.ExpectEnd("bad_seq");
        });

        Test("broken direct path: a gap costs the path, not the link", () =>
        {
            var rig = new Rig();
            rig.OpenDirect(false);
            var path = rig.Direct;
            path.Push(Data(3));
            path.Push(Data(5));
            path.Push(Data(6));
            rig.Tick();
            Check(!rig.Link.Ended, "link up");
            Equal(DirectState.Dead, rig.Link.DirectState, "path given up");
            Equal("out_of_order", rig.Link.DirectEndReason, "why");
            Check(path.Closed, "path freed");
            Equal(1, path.Inbound.Count, "nothing more read from it");
            Equal(1, rig.Link.ReorderFrames, "frame 3 kept: valid data");
        });

        Test("broken direct path: a lost tail is noticed by the next PROBE", () =>
        {
            var rig = new Rig();
            rig.OpenDirect(false);
            rig.Direct.Push(Data(1));
            rig.Direct.Push(Data(2));
            var probe = new byte[LinkWire.ProbeSize];
            LinkWire.WriteProbe(probe, 0x00010001, 0, 1, 2);
            rig.Direct.Push(probe);
            rig.Tick();
            Equal(DirectState.Confirming, rig.Link.DirectState, "a PROBE after everything sent: fine");
            LinkWire.WriteProbe(probe, 0x00010002, 0, 1, 4); // says 3 and 4 went before it
            rig.Direct.Push(probe);
            rig.Tick();
            Equal(DirectState.Dead, rig.Link.DirectState, "path given up");
            Equal("lost", rig.Link.DirectEndReason, "why");
            Check(!rig.Link.Ended, "link up");
        });

        Test("broken direct path: a lost first frame is noticed by the next PROBE", () =>
        {
            // Found by the broken property schedules: no gap check can see it, the path's start being unknown.
            var rig = new Rig();
            rig.OpenDirect(false);
            rig.Direct.Push(Data(8)); // 7 was the first on this path, and it was lost
            rig.Direct.Push(Data(9));
            var probe = new byte[LinkWire.ProbeSize];
            LinkWire.WriteProbe(probe, 0x00010001, 0, 7, 9);
            rig.Direct.Push(probe);
            rig.Tick();
            Equal(DirectState.Dead, rig.Link.DirectState, "path given up");
            Equal("lost", rig.Link.DirectEndReason, "why");
            Equal(2, rig.Link.ReorderFrames, "8 and 9 kept: valid data");
        });

        Test("hostile: duplicate floods on one path", () =>
        {
            var rig = new Rig();
            rig.Relay.Push(Data(1));
            for (var i = 0; i < 1000; i++) rig.Relay.Push(Data(1));
            rig.Tick();
            rig.ExpectEnd("bad_seq");
            Equal(1, rig.Take().Count, "the first copy only");
            var rig2 = new Rig();
            rig2.OpenDirect(false);
            for (var i = 0; i < 1000; i++) rig2.Direct.Push(Data(1));
            rig2.Tick();
            Equal("out_of_order", rig2.Link.DirectEndReason, "the direct path is given up at the first repeat");
            Equal(998, rig2.Direct.Inbound.Count, "and not read further");
            Check(!rig2.Link.Ended, "the link stays");
        });

        Test("hostile: duplicates through resend rounds are bounded", () =>
        {
            var config = new LinkConfig { MaxRetainedFrames = 16, MaxReorderFrames = 16 };
            var rig = new Rig(config);
            for (uint i = 1; i <= 40; i++) rig.Relay.Push(Data(i));
            rig.Tick();
            Equal(40, rig.Take().Count, "40 delivered");
            rig.OpenDirect(false);
            rig.Relay.Push(PathFrame(LinkWire.PathDirect, 41));
            rig.Relay.Push(PathFrame(LinkWire.PathRelay, 1)); // claims a resend from 1
            for (uint i = 1; i <= 40; i++) rig.Relay.Push(Data(i));
            rig.Tick();
            rig.ExpectEnd("dup_flood");
            Equal(17L, rig.Link.Stats.DuplicatesReceived, "stopped at the 17th duplicate");
        });

        Test("hostile: frames larger than allowed", () =>
        {
            var rig = new Rig();
            rig.Relay.Push(new byte[LinkWire.MaxWire + 1]);
            rig.Tick();
            rig.ExpectEnd("frame_too_large");
            var rig2 = new Rig();
            rig2.OpenDirect(false);
            var big = new byte[LinkWire.MaxWire + 1];
            big[0] = LinkWire.KindData;
            rig2.Direct.Push(big);
            rig2.Tick();
            rig2.ExpectEnd("frame_too_large");
        });

        Test("hostile: malformed frames", () =>
        {
            foreach (var frame in new[]
                     {
                         new byte[] { 0x21, 1, 0, 0, 0 }, new byte[] { 0x21, 1 }, new byte[] { 0x23, 1, 0, 0, 0 },
                         new byte[] { 0x26, 2 }, new byte[] { 0x27 },
                     })
            {
                var rig = new Rig();
                rig.Relay.Push(frame);
                rig.Tick();
                rig.ExpectEnd("malformed");
            }
            var rig2 = new Rig();
            rig2.OpenDirect(false);
            rig2.Direct.Push(new byte[] { 0x24, 1, 2 });
            rig2.Tick();
            rig2.ExpectEnd("malformed");
            var rig3 = new Rig();
            rig3.OpenDirect(false);
            rig3.Direct.Push(new byte[0]);
            rig3.Tick();
            rig3.ExpectEnd("malformed");
        });

        Test("hostile: kinds that do not belong on a path", () =>
        {
            foreach (var frame in new[] { new byte[] { 0x24, 0, 0, 0, 0, 0, 0, 0, 0 }, new byte[] { 0x25, 0, 0, 0, 0, 0, 0, 0, 0 }, new byte[] { 0x22, 1 } })
            {
                var rig = new Rig();
                rig.Relay.Push(frame);
                rig.Tick();
                rig.ExpectEnd("foreign_kind");
            }
            foreach (var frame in new[] { PathFrame(1, 1), new byte[] { 0x27, 1 }, new byte[] { 0x01, 0, 0 }, new byte[] { 0x28, 0, 0 }, new byte[] { 0x10, 1 } })
            {
                var rig = new Rig();
                rig.OpenDirect(false);
                rig.Direct.Push(frame);
                rig.Tick();
                rig.ExpectEnd("foreign_kind");
            }
        });

        Test("hostile: a plain game frame after numbering; signalling passes", () =>
        {
            var rig = new Rig();
            rig.Relay.Push(new byte[] { 0x10, 1, 65 });   // HELLO before numbering: delivered
            rig.Relay.Push(Data(1));
            rig.Relay.Push(new byte[] { 0x28, 0, 1 });    // RTC_OFFER: passed through
            rig.Relay.Push(new byte[] { 0x20, 1, 1, 0, 1 }); // LINK_CAPS: passed through
            rig.Tick();
            Check(!rig.Link.Ended, "still up");
            var got = rig.Take();
            Equal(4, got.Count, "four frames");
            Equal("10-01-41", Hex(got[0]), "plain HELLO as is");
            Equal((byte)0x01, got[1][0], "LDATA unwrapped");
            Equal((byte)0x28, got[2][0], "signalling");
            rig.Relay.Push(new byte[] { 0x01, 0, 0 });
            rig.Tick();
            rig.ExpectEnd("plain_after_numbered");
        });

        Test("hostile: PATH out of turn", () =>
        {
            var rig = new Rig();
            rig.Relay.Push(PathFrame(LinkWire.PathDirect, 1)); // no direct path attached here
            rig.Tick();
            rig.ExpectEnd("bad_path");
            var rig2 = new Rig();
            rig2.Relay.Push(PathFrame(LinkWire.PathRelay, 1)); // never switched to direct
            rig2.Tick();
            rig2.ExpectEnd("bad_path");
            var rig3 = new Rig();
            rig3.OpenDirect(false);
            rig3.Relay.Push(PathFrame(LinkWire.PathDirect, 1));
            rig3.Relay.Push(PathFrame(LinkWire.PathDirect, 1)); // twice
            rig3.Tick();
            rig3.ExpectEnd("bad_path");
            var rig4 = new Rig();
            rig4.OpenDirect(false);
            rig4.Relay.Push(PathFrame(LinkWire.PathDirect, 1));
            rig4.Relay.Push(PathFrame(LinkWire.PathRelay, 5)); // resend from beyond what we have
            rig4.Tick();
            rig4.ExpectEnd("bad_path");
            var rig5 = new Rig();
            rig5.Relay.Push(PathFrame(3, 1));
            rig5.Tick();
            rig5.ExpectEnd("bad_path");
            var rig6 = new Rig();
            rig6.OpenDirect(false);
            rig6.Relay.Push(PathFrame(LinkWire.PathDirect, 1));
            rig6.Relay.Push(Data(1)); // relay data after the peer said it sends directly
            rig6.Tick();
            rig6.ExpectEnd("bad_seq");
        });

        Test("hostile: a PROBE flood gets few replies and ends nothing", () =>
        {
            var rig = new Rig();
            rig.OpenDirect(true);
            var before = rig.Direct.CountSent(LinkWire.KindProbeReply);
            for (var t = 0; t < 100; t++)
            {
                for (var i = 0; i < 100; i++) rig.Direct.Push(new byte[] { 0x24, 1, 2, 3, 4, 5, 6, 7, 8, 0, 0, 0, 0, 0, 0, 0, 0 });
                rig.Tick(10);
            }
            var replies = rig.Direct.CountSent(LinkWire.KindProbeReply) - before;
            Check(!rig.Link.Ended, "still up");
            Check(replies <= 1 + 1000 / rig.Link.Config.ProbeReplyMinGapMs, replies + " replies in 1 s");
            Check(rig.Link.Stats.ProbesIgnored >= 9900, "ignored: " + rig.Link.Stats.ProbesIgnored);
        });

        Test("hostile: a reply for another attempt confirms nothing", () =>
        {
            var rig = new Rig();
            rig.OpenDirect(false);
            rig.Direct.Push(new byte[] { 0x25, 1, 0, 9, 0, 0, 0, 0, 0 }); // generation 9
            rig.Tick();
            Equal(DirectState.Confirming, rig.Link.DirectState, "unconfirmed");
        });

        Test("hostile: never acknowledging", () =>
        {
            var rig = new Rig();
            rig.SendFrames(3, 100);
            for (var t = 0; t < 59; t++)
            {
                rig.Relay.Push(Ack(0, 0)); // a keepalive that acknowledges nothing
                rig.Run(1000, 100);
            }
            Check(!rig.Link.Ended, "alive at 59 s");
            rig.Relay.Push(Ack(0, 0));
            rig.Run(2000, 100);
            rig.ExpectEnd("ack_timeout");
            rig.ExpectEndTold(LinkWire.EndAckTimeout);
            Equal(0L, rig.Link.UnackedBytes, "buffers dropped");
        });

        Test("hostile: silence", () =>
        {
            var rig = new Rig();
            rig.Run(59000, 500);
            Check(!rig.Link.Ended, "alive at 59 s");
            rig.Run(2000, 500);
            rig.ExpectEnd("peer_silent");
            Check(rig.Relay.CountSent(LinkWire.KindAck) >= 59, "keepalives went out: " + rig.Relay.CountSent(LinkWire.KindAck));
        });

        Test("hostile: LEND from the peer", () =>
        {
            var rig = new Rig();
            rig.Relay.Push(Data(1));
            rig.Relay.Push(new byte[] { 0x27, LinkWire.EndBacklog });
            rig.Relay.Push(Data(2));
            rig.Tick();
            rig.ExpectEnd("peer_ended:backlog");
            Equal(1, rig.Take().Count, "what came before stays takeable");
            Equal(0, rig.Relay.CountSent(LinkWire.KindEnd), "no LEND back");
        });

        Test("hostile: a flood is read at most a tick's budget at a time", () =>
        {
            var config = new LinkConfig { MaxFramesPerTick = 100 };
            var rig = new Rig(config);
            for (uint i = 1; i <= 1000; i++) rig.Relay.Push(Data(i, 1));
            rig.Tick();
            Equal(900, rig.Relay.Inbound.Count, "900 left in the path");
            Equal(100, rig.Take().Count, "100 delivered");
        });

        Test("hostile: relay lost", () =>
        {
            var rig = new Rig();
            rig.SendFrames(2, 10);
            rig.OpenDirect(true);
            rig.Relay.Up = false;
            rig.Tick();
            rig.ExpectEnd("relay_lost");
            Check(rig.Direct.Closed, "direct path freed");
        });
    }

    // ---- bounds ----------------------------------------------------------------------------

    private static void Bounds()
    {
        Test("bound: retained bytes end the link with backlog", () =>
        {
            var rig = new Rig();
            var frame = new byte[LinkWire.MaxFrame];
            frame[0] = 1;
            var sent = 0;
            while (rig.Link.Send(frame)) sent++;
            rig.ExpectEnd("backlog");
            rig.ExpectEndTold(LinkWire.EndBacklog);
            Equal(rig.Link.Config.MaxRetainedBytes / LinkWire.MaxFrame, sent, "frames taken");
            Check(rig.Link.Stats.MaxRetainedBytes <= rig.Link.Config.MaxRetainedBytes, "never above the bound");
            Check(!rig.Link.Send(frame), "refused after the end");
        });

        Test("bound: retained frames end the link with backlog", () =>
        {
            var rig = new Rig();
            var sent = 0;
            while (rig.Link.Send(new byte[] { 1 })) sent++;
            Equal(rig.Link.Config.MaxRetainedFrames, sent, "frames taken");
            rig.ExpectEnd("backlog");
        });

        Test("bound: relay window in frames", () =>
        {
            var rig = new Rig(new LinkConfig { RelayWindowFrames = 16 });
            rig.SendFrames(100, 10);
            Equal(16, rig.Relay.CountSent(LinkWire.KindData), "16 on the relay");
            rig.Relay.Push(Ack(10, 10));
            rig.Tick();
            Equal(26, rig.Relay.CountSent(LinkWire.KindData), "10 more after the ACK");
            rig.Relay.Push(Ack(10, 26)); // arrived, not yet delivered (a gap elsewhere): the window still opens
            rig.Tick();
            Equal(42, rig.Relay.CountSent(LinkWire.KindData), "16 more");
            Equal(16, rig.Link.RelayInflightFrames, "in flight");
        });

        Test("bound: relay window in bytes", () =>
        {
            var rig = new Rig(new LinkConfig { RelayWindowBytes = LinkWire.MaxWire });
            rig.SendFrames(3, 30000);
            Equal(2, rig.Relay.CountSent(LinkWire.KindData), "two of 30005 bytes fit 65536");
            rig.Relay.Push(Ack(0, 1));
            rig.Tick();
            Equal(3, rig.Relay.CountSent(LinkWire.KindData), "the third after one arrived");
        });

        Test("bound: direct window in bytes, and the path's own buffer", () =>
        {
            var rig = new Rig(new LinkConfig { DirectWindowBytes = LinkWire.MaxWire });
            rig.OpenDirect(true);
            rig.SendFrames(10, 20000);
            Equal(3, rig.Direct.CountSent(LinkWire.KindData), "three of 20005 bytes");
            rig.Direct.Push(Ack(2, 0));
            rig.Tick();
            Equal(5, rig.Direct.CountSent(LinkWire.KindData), "two more");
            rig.Direct.BufferedValue = rig.Link.Config.DirectMaxBuffered + 1;
            rig.Direct.Push(Ack(5, 0));
            rig.Tick();
            Equal(5, rig.Direct.CountSent(LinkWire.KindData), "nothing while the channel's buffer is full");
            rig.Direct.BufferedValue = 0;
            rig.Tick();
            Equal(8, rig.Direct.CountSent(LinkWire.KindData), "three more once it drained");
        });

        Test("bound: reorder buffer bytes", () =>
        {
            var rig = new Rig();
            rig.OpenDirect(false);
            uint seq = 2; // 1 never comes
            var big = LinkWire.MaxFrame;
            while (!rig.Link.Ended && seq < 1000)
            {
                rig.Direct.Push(Data(seq++, big));
                rig.Tick();
            }
            rig.ExpectEnd("reorder_bytes");
            Check(rig.Link.Stats.MaxReorderBytes <= rig.Link.Config.MaxReorderBytes, "never above: " + rig.Link.Stats.MaxReorderBytes);
            Equal(0, rig.Link.ReorderFrames, "dropped with the link");
        });

        Test("bound: reorder buffer frames (the window)", () =>
        {
            var config = new LinkConfig { MaxRetainedFrames = 64, MaxReorderFrames = 64 };
            var rig = new Rig(config);
            rig.OpenDirect(false);
            for (uint seq = 2; seq <= 64; seq++) rig.Direct.Push(Data(seq, 1));
            rig.Tick();
            Check(!rig.Link.Ended, "63 held: " + rig.Link.EndReason);
            Equal(63, rig.Link.ReorderFrames, "held");
            rig.Direct.Push(Data(65, 1));
            rig.Tick();
            rig.ExpectEnd("seq_ahead");
        });

        Test("bound: a caller that takes nothing stops the reading", () =>
        {
            var config = new LinkConfig { MaxOutputBytes = LinkWire.MaxWire, MaxOutputFrames = 4096 };
            var rig = new Rig(config);
            for (uint i = 1; i <= 2000; i++) rig.Relay.Push(Data(i, 1000));
            for (var t = 0; t < 50; t++) rig.Tick();
            Check(!rig.Link.Ended, "still up");
            Check(rig.Link.OutputBytes <= config.MaxOutputBytes + LinkWire.MaxWire, "output " + rig.Link.OutputBytes);
            Check(rig.Relay.Inbound.Count > 1900, "the rest waits in the path: " + rig.Relay.Inbound.Count);
            rig.Take();
            rig.Tick();
            Check(rig.Relay.Inbound.Count < 1900, "reads again once taken");
        });

        Test("bound: the relay path's own queue", () =>
        {
            var up = true;
            var path = new QueuedPath((b, o, c) => true, () => up, 1000);
            var link = new PeerLink(path, new LinkConfig(), 0);
            link.EnableNumbering();
            Check(path.Enqueue(new byte[600]), "first fits");
            Check(!path.Enqueue(new byte[600]), "second overflows");
            Check(path.Faulted && !path.IsUp, "faulted");
            link.Tick(16);
            Equal("relay_lost", link.EndReason, "the link ends");
        });

        Test("bound: config that cannot work is refused", () =>
        {
            Throws<ArgumentException>(() => new LinkConfig { MaxReorderFrames = 10 }.Validate(), "reorder below retained");
            Throws<ArgumentException>(() => new LinkConfig { RelayWindowBytes = 1000 }.Validate(), "relay window below a frame");
            Throws<ArgumentException>(() => new LinkConfig { DirectSilenceMs = 500 }.Validate(), "silence below the probe interval");
            LinkConfig.ForHost().Validate();
            LinkConfig.ForJoiner().Validate();
        });

        Test("bound: a dead direct path is never resumed", () =>
        {
            var rig = new Rig();
            rig.OpenDirect(true);
            var dead = rig.Direct;
            dead.Up = false;
            rig.Tick();
            Equal(DirectState.Dead, rig.Link.DirectState, "dead");
            Equal("closed", rig.Link.DirectEndReason, "why");
            Check(dead.Closed, "freed");
            dead.Up = true;
            dead.Closed = false;
            Check(!rig.Link.AttachDirect(dead), "the same path again is refused");
            var before = new Rig(numbering: false);
            var path = new RawPath();
            Check(!before.Link.AttachDirect(path), "refused before numbering");
            Check(path.Closed, "and closed");
        });

        Test("bound: a direct path that never opens", () =>
        {
            var rig = new Rig();
            rig.Direct = new RawPath { Up = false };
            rig.Link.AttachDirect(rig.Direct);
            rig.Run(14900, 100);
            Equal(DirectState.Opening, rig.Link.DirectState, "still opening at 14.9 s");
            rig.Run(200, 100);
            Equal(DirectState.Dead, rig.Link.DirectState, "given up");
            Equal("open_timeout", rig.Link.DirectEndReason, "why");
        });
    }
}
