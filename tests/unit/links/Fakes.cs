// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Simulated paths for the link tests: a clock the test moves, one-direction channels with delay,
// jitter, loss, duplication, reordering and blackholes, path ends that open, close and lose their
// tail like a data channel, and a raw path through which a test plays a hostile peer.

using System;
using System.Collections.Generic;
using K2C.Mod.Net.Links;

internal sealed class SimClock
{
    public long Now;
}

/// <summary>One direction of a path: frames become readable at their arrival time.</summary>
internal sealed class Channel
{
    private struct Item
    {
        public long At;
        public byte[] Data;
    }

    private readonly List<Item> _items = new List<Item>();
    private int _head;
    private long _lastAt;
    private readonly Random _rng;

    public int MinDelay, MaxDelay;
    /// <summary>Order kept (a WebSocket, an ordered SCTP channel). Off: each frame takes its own delay.</summary>
    public bool Fifo = true;
    /// <summary>Contract breakers, per frame: lost in the middle, delivered twice.</summary>
    public double Loss, Dup;
    /// <summary>Everything sent from now on vanishes, silently.</summary>
    public bool Blackhole;

    public int InTransit, InTransitData, MaxInTransit, MaxInTransitData;
    public long InTransitBytes, InTransitDataBytes, MaxInTransitBytes, MaxInTransitDataBytes;
    public long FramesCarried, BytesCarried;

    public Channel(Random rng, int minDelay, int maxDelay)
    {
        _rng = rng;
        MinDelay = minDelay;
        MaxDelay = maxDelay;
    }

    public int Count => _items.Count - _head;

    public void Push(long now, byte[] data)
    {
        if (Blackhole) return;
        if (Loss > 0 && _rng.NextDouble() < Loss) return;
        Add(now, data);
        if (Dup > 0 && _rng.NextDouble() < Dup) Add(now, (byte[])data.Clone());
    }

    private void Add(long now, byte[] data)
    {
        var at = now + (MaxDelay > MinDelay ? _rng.Next(MinDelay, MaxDelay + 1) : MinDelay);
        if (Fifo && at < _lastAt) at = _lastAt;
        _lastAt = Math.Max(_lastAt, at);
        var item = new Item { At = at, Data = data };
        var i = _items.Count;
        _items.Add(item);
        while (i > _head && _items[i - 1].At > at)
        {
            _items[i] = _items[i - 1];
            i--;
        }
        _items[i] = item;
        Account(data, +1);
    }

    private void Account(byte[] data, int sign)
    {
        InTransit += sign;
        InTransitBytes += sign * data.Length;
        if (data.Length > 0 && data[0] == LinkWire.KindData)
        {
            InTransitData += sign;
            InTransitDataBytes += sign * data.Length;
        }
        if (sign > 0)
        {
            FramesCarried++;
            BytesCarried += data.Length;
            if (InTransit > MaxInTransit) MaxInTransit = InTransit;
            if (InTransitBytes > MaxInTransitBytes) MaxInTransitBytes = InTransitBytes;
            if (InTransitData > MaxInTransitData) MaxInTransitData = InTransitData;
            if (InTransitDataBytes > MaxInTransitDataBytes) MaxInTransitDataBytes = InTransitDataBytes;
        }
    }

    /// <summary>The oldest frame whose time has come (and that arrived before <paramref name="cutoff"/>).</summary>
    public bool TryPop(long now, long cutoff, out byte[] data)
    {
        while (_head < _items.Count)
        {
            var item = _items[_head];
            if (item.At > now)
            {
                data = null;
                return false;
            }
            _items[_head] = default;
            _head++;
            if (_head > 1024 && _head * 2 > _items.Count)
            {
                _items.RemoveRange(0, _head);
                _head = 0;
            }
            Account(item.Data, -1);
            if (item.At >= cutoff) continue; // after the path closed: never arrives
            data = item.Data;
            return true;
        }
        data = null;
        return false;
    }

    public void DropAll()
    {
        while (_head < _items.Count)
        {
            Account(_items[_head].Data, -1);
            _items[_head] = default;
            _head++;
        }
        _items.Clear();
        _head = 0;
    }
}

/// <summary>
/// One end of a simulated path. Up from <see cref="OpenAt"/> until it is closed here, closed at
/// the other end (seen after <see cref="CloseDelay"/>), or failed (<see cref="FailAt"/>). Frames
/// that would arrive after the end went down are lost (the tail of a dying channel).
/// </summary>
internal sealed class FakeEnd : ILinkPath
{
    private readonly SimClock _clock;
    public readonly Channel Out, In;
    public FakeEnd Other;
    public long OpenAt;
    public long FailAt = long.MaxValue;
    public int CloseDelay = 50;
    public bool ClosedHere;
    public bool ReportBuffered = true;
    public string Name;

    public FakeEnd(SimClock clock, Channel outgoing, Channel incoming, string name)
    {
        _clock = clock;
        Out = outgoing;
        In = incoming;
        Name = name;
    }

    public static void Pair(SimClock clock, Random rng, int minDelay, int maxDelay, string name, out FakeEnd a, out FakeEnd b)
    {
        var ab = new Channel(rng, minDelay, maxDelay);
        var ba = new Channel(rng, minDelay, maxDelay);
        a = new FakeEnd(clock, ab, ba, name + ".a");
        b = new FakeEnd(clock, ba, ab, name + ".b");
        a.Other = b;
        b.Other = a;
    }

    public bool IsUp => !ClosedHere && _clock.Now >= OpenAt && _clock.Now < FailAt;
    public long Buffered => ReportBuffered ? Out.InTransitBytes : 0;

    public bool Send(byte[] buffer, int offset, int count)
    {
        if (!IsUp) return false;
        var copy = new byte[count];
        Buffer.BlockCopy(buffer, offset, copy, 0, count);
        Out.Push(_clock.Now, copy);
        return true;
    }

    public bool TryReceive(out byte[] frame)
    {
        if (ClosedHere)
        {
            frame = null;
            return false;
        }
        return In.TryPop(_clock.Now, FailAt, out frame);
    }

    public void Close()
    {
        if (ClosedHere) return;
        ClosedHere = true;
        In.DropAll();
        // The other end learns of it after a while (the shim resets the stream first).
        var seen = _clock.Now + CloseDelay;
        if (Other != null && seen < Other.FailAt) Other.FailAt = seen;
    }

    /// <summary>Both ends go down (ICE failure, a network change), each seeing it at its own time.</summary>
    public void Fail(long here, long there)
    {
        if (here < FailAt) FailAt = here;
        if (Other != null && there < Other.FailAt) Other.FailAt = there;
    }
}

/// <summary>A path a test drives by hand: it pushes what the "peer" sends and reads what the link sent.</summary>
internal sealed class RawPath : ILinkPath
{
    public readonly Queue<byte[]> Inbound = new Queue<byte[]>();
    public readonly List<byte[]> Sent = new List<byte[]>();
    public bool Up = true;
    public bool Closed;
    public long BufferedValue;

    public bool IsUp => Up && !Closed;
    public long Buffered => BufferedValue;

    public bool Send(byte[] buffer, int offset, int count)
    {
        if (!IsUp) return false;
        var copy = new byte[count];
        Buffer.BlockCopy(buffer, offset, copy, 0, count);
        Sent.Add(copy);
        return true;
    }

    public bool TryReceive(out byte[] frame)
    {
        if (Closed || Inbound.Count == 0)
        {
            frame = null;
            return false;
        }
        frame = Inbound.Dequeue();
        return true;
    }

    public void Close() => Closed = true;

    public void Push(params byte[] frame) => Inbound.Enqueue(frame);

    public int CountSent(byte kind)
    {
        var n = 0;
        foreach (var frame in Sent)
            if (frame.Length > 0 && frame[0] == kind) n++;
        return n;
    }

    public byte[] LastSent(byte kind)
    {
        for (var i = Sent.Count - 1; i >= 0; i--)
            if (Sent[i].Length > 0 && Sent[i][0] == kind) return Sent[i];
        return null;
    }
}

/// <summary>
/// A loopback pair that recycles arrays, so a test can measure what the link itself allocates:
/// data arrays come back through <see cref="Return"/> once the consumer is done with them; control
/// frames (consumed inside Tick) are reclaimed by <see cref="ReclaimControl"/> after the Tick.
/// </summary>
internal sealed class PooledEnd : ILinkPath
{
    private readonly Dictionary<int, Stack<byte[]>> _pool;
    private readonly Queue<byte[]> _in = new Queue<byte[]>();
    private readonly List<byte[]> _handedControl = new List<byte[]>();
    public PooledEnd Other;

    public PooledEnd(Dictionary<int, Stack<byte[]>> pool) => _pool = pool;

    public bool IsUp => true;
    public long Buffered => 0;

    public bool Send(byte[] buffer, int offset, int count)
    {
        var array = Rent(count);
        Buffer.BlockCopy(buffer, offset, array, 0, count);
        Other._in.Enqueue(array);
        return true;
    }

    public bool TryReceive(out byte[] frame)
    {
        if (_in.Count == 0)
        {
            frame = null;
            return false;
        }
        frame = _in.Dequeue();
        if (frame[0] != LinkWire.KindData) _handedControl.Add(frame);
        return true;
    }

    public void Close() { }

    public byte[] Rent(int size)
    {
        if (!_pool.TryGetValue(size, out var stack))
        {
            stack = new Stack<byte[]>(64);
            _pool[size] = stack;
        }
        return stack.Count > 0 ? stack.Pop() : new byte[size];
    }

    public void Return(byte[] array) => _pool[array.Length].Push(array);

    public void ReclaimControl()
    {
        foreach (var array in _handedControl) Return(array);
        _handedControl.Clear();
    }
}
