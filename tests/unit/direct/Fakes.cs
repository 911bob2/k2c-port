// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// In-memory stand-ins: a WebRTC connection pair (FakeRtc) that behaves like the shim as the
// direct path sees it (a description event after Offer/SetRemote, open, messages, closed), and a
// relay between one host and one joiner (Pair) on a simulated clock.

using System;
using System.Collections.Generic;
using System.Text;
using K2C.Mod.Net;
using K2C.Mod.Net.Direct;
using K2C.Mod.Net.Links;

internal sealed class FakeRtc : IRtcFactory
{
    private readonly Dictionary<int, Channel> _byId = new Dictionary<int, Channel>();
    private int _next = 1;
    public int Created, Live;
    /// <summary>Connections never open (ICE fails silently).</summary>
    public bool NeverOpen;
    /// <summary>The description handed out (tests replace it to play a hostile peer).</summary>
    public Func<int, string> MakeSdp = id =>
        "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n" +
        "c=IN IP4 0.0.0.0\r\na=fingerprint:sha-256 AA:BB\r\na=x-fake-id:" + id + "\r\n" +
        "a=candidate:1 1 udp 2122260223 127.0.0.1 " + (40000 + id) + " typ host\r\n";

    public IRtcChannel Create(string stun, string bind, out string error)
    {
        error = null;
        var channel = new Channel(this, _next++);
        _byId[channel.Id] = channel;
        Created++;
        Live++;
        return channel;
    }

    internal sealed class Channel : IRtcChannel
    {
        private readonly FakeRtc _rtc;
        public readonly int Id;
        private readonly Queue<(int kind, int code, byte[] data)> _events = new Queue<(int, int, byte[])>();
        private Channel _peer;
        private bool _offered, _open, _gone;
        private byte[] _data = new byte[0];

        public Channel(FakeRtc rtc, int id)
        {
            _rtc = rtc;
            Id = id;
        }

        public byte[] Data => _data;

        public int Offer()
        {
            if (_offered) return RtcNative.EState;
            _offered = true;
            _events.Enqueue((RtcNative.EvDescription, RtcNative.SdpOffer, Encoding.ASCII.GetBytes(_rtc.MakeSdp(Id))));
            return RtcNative.Ok;
        }

        public int SetRemote(string sdp, bool isOffer)
        {
            var marker = "a=x-fake-id:";
            var at = sdp.IndexOf(marker, StringComparison.Ordinal);
            if (at < 0) return RtcNative.EFailed;
            var end = sdp.IndexOf('\r', at);
            var id = int.Parse(sdp.Substring(at + marker.Length, end - at - marker.Length));
            if (!_rtc._byId.TryGetValue(id, out var other) || other._gone) return RtcNative.EFailed;
            _peer = other;
            if (isOffer)
            {
                _events.Enqueue((RtcNative.EvDescription, RtcNative.SdpAnswer, Encoding.ASCII.GetBytes(_rtc.MakeSdp(Id))));
            }
            else
            {
                other._peer = this;
                if (!_rtc.NeverOpen)
                {
                    _events.Enqueue((RtcNative.EvOpen, 0, null));
                    other._events.Enqueue((RtcNative.EvOpen, 0, null));
                    _open = other._open = true;
                }
            }
            return RtcNative.Ok;
        }

        public int FlushDescription() => 0;

        public int Send(byte[] data, int size)
        {
            if (!_open || _gone) return RtcNative.EState;
            if (size > RtcNative.MaxMessage) return RtcNative.ETooLarge;
            var copy = new byte[size];
            Buffer.BlockCopy(data, 0, copy, 0, size);
            if (_peer != null && !_peer._gone) _peer._events.Enqueue((RtcNative.EvMessage, 0, copy));
            return RtcNative.Ok;
        }

        public int Buffered() => 0;

        public bool Poll(out RtcEvent e)
        {
            e = default;
            if (_gone || _events.Count == 0) return false;
            var (kind, code, data) = _events.Dequeue();
            _data = data ?? new byte[0];
            e.Kind = kind;
            e.Code = code;
            e.Size = _data.Length;
            return true;
        }

        public string SelectedPair() => "fake";

        public void Dispose()
        {
            if (_gone) return;
            _gone = true;
            _rtc.Live--;
            if (_peer != null && !_peer._gone) _peer._events.Enqueue((RtcNative.EvClosed, RtcNative.ClosedChannel, null));
        }
    }
}

/// <summary>A host (peer 0 to the joiner) and a joiner (peer 1 to the host) on a simulated clock and relay.</summary>
internal sealed class Pair
{
    public long Now;
    public readonly NetLinks Host, Joiner;
    private readonly Queue<(long at, byte[] data)> _toHost = new Queue<(long, byte[])>(), _toJoiner = new Queue<(long, byte[])>();
    public readonly List<byte[]> HostGot = new List<byte[]>(), JoinerGot = new List<byte[]>();
    public readonly List<string> HostBad = new List<string>(), JoinerBad = new List<string>();
    public readonly List<string> Ended = new List<string>();
    public readonly List<byte[]> RelayToHost = new List<byte[]>(), RelayToJoiner = new List<byte[]>();
    public int RelayDelayMs = 20;
    public bool RelayUp = true;
    public const int JoinerId = 1;

    public Pair(DirectOptions hostOptions, DirectOptions joinerOptions, IRtcFactory hostRtc, IRtcFactory joinerRtc, Func<long> clock = null)
    {
        clock = clock ?? (() => Now);
        Host = new NetLinks(true, hostOptions, hostRtc, (peer, buffer, offset, count) =>
        {
            if (!RelayUp) return false;
            var copy = Copy(buffer, offset, count);
            RelayToJoiner.Add(copy);
            _toJoiner.Enqueue((Now + RelayDelayMs, copy));
            return true;
        }, () => RelayUp, null, clock);
        Joiner = new NetLinks(false, joinerOptions, joinerRtc, (peer, buffer, offset, count) =>
        {
            if (!RelayUp) return false;
            var copy = Copy(buffer, offset, count);
            RelayToHost.Add(copy);
            _toHost.Enqueue((Now + RelayDelayMs, copy));
            return true;
        }, () => RelayUp, null, clock);
        Host.AddPeer(JoinerId);
        Joiner.AddPeer(0);
    }

    private static byte[] Copy(byte[] buffer, int offset, int count)
    {
        var copy = new byte[count];
        Buffer.BlockCopy(buffer, offset, copy, 0, count);
        return copy;
    }

    /// <summary>One frame of both games: relay deliveries, Tick, take (signals to OnSignal, the rest recorded).</summary>
    public void Step(int ms = 16)
    {
        Now += ms;
        while (_toHost.Count > 0 && _toHost.Peek().at <= Now) Host.Route(JoinerId, _toHost.Dequeue().data);
        while (_toJoiner.Count > 0 && _toJoiner.Peek().at <= Now) Joiner.Route(0, _toJoiner.Dequeue().data);
        Host.Tick();
        Joiner.Tick();
        Drain(Host, JoinerId, HostGot, HostBad);
        Drain(Joiner, 0, JoinerGot, JoinerBad);
        while (Host.TryTakeEnded(out var p, out var why)) Ended.Add("host:" + p + ":" + why);
        while (Joiner.TryTakeEnded(out var p, out var why)) Ended.Add("joiner:" + p + ":" + why);
    }

    private static void Drain(NetLinks links, int peer, List<byte[]> got, List<string> bad)
    {
        while (links.TryTake(peer, out var frame))
        {
            if (frame.Length > 0 && LinkWire.IsSignal(frame[0]))
            {
                var why = links.OnSignal(peer, frame);
                if (why != null) bad.Add(why);
            }
            else
            {
                got.Add(frame);
            }
        }
    }

    public void Run(int ms)
    {
        for (var t = 0; t < ms; t += 16) Step();
    }

    public bool RunUntil(Func<bool> condition, int ms)
    {
        for (var t = 0; t < ms; t += 16)
        {
            if (condition()) return true;
            Step();
        }
        return condition();
    }
}
