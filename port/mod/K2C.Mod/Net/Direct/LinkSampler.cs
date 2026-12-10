// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The network overlay's history (docs/port/network-overlay.md, "Sampler"): once a second, per
// peer, the round trip, the path in use and the link's byte and resend counters go into one-minute
// rings; minimum, average, maximum, variation and rates come from them. The counters are totals
// (they only grow); a total that went down (a new link) restarts the deltas. Pure C#, no clock of
// its own: the caller passes milliseconds. Compiles into tests/unit/direct and tests/unit/netinfo.

using System;
using System.Collections.Generic;

namespace K2C.Mod.Net.Direct
{
    /// <summary>One second's counters of one peer, as the session reads them.</summary>
    public struct LinkCounters
    {
        /// <summary>Round trip now in milliseconds; negative when none is known.</summary>
        public double RttMs;
        /// <summary>0 none, 1 relay, 2 direct (Links.LinkPath).</summary>
        public int Path;
        /// <summary>Totals since the link began.</summary>
        public long BytesOut, BytesIn, Resent;
    }

    /// <summary>A fixed ring of the last <see cref="Capacity"/> values, oldest first when read.</summary>
    public sealed class Ring
    {
        private readonly double[] _values;
        private int _head, _count;

        public Ring(int capacity)
        {
            if (capacity < 1) throw new ArgumentOutOfRangeException(nameof(capacity));
            _values = new double[capacity];
        }

        public int Capacity => _values.Length;
        public int Count => _count;

        public void Add(double value)
        {
            _values[_head] = value;
            _head = (_head + 1) % _values.Length;
            if (_count < _values.Length) _count++;
        }

        public void Clear() => _head = _count = 0;

        /// <summary>The value <paramref name="age"/> samples back (0: the newest).</summary>
        public double Back(int age)
        {
            if (age < 0 || age >= _count) throw new ArgumentOutOfRangeException(nameof(age));
            var index = (_head - 1 - age) % _values.Length;
            if (index < 0) index += _values.Length;
            return _values[index];
        }

        /// <summary>The value at <paramref name="index"/>, oldest first.</summary>
        public double this[int index] => Back(_count - 1 - index);

        public double Last => _count > 0 ? Back(0) : double.NaN;

        /// <summary>Statistics of the values that are not negative (a negative value is "not known").</summary>
        public RingStats Stats()
        {
            var stats = new RingStats { Min = double.NaN, Max = double.NaN, Average = double.NaN, Variation = double.NaN };
            double sum = 0, diffs = 0, previous = double.NaN;
            var pairs = 0;
            for (var i = 0; i < _count; i++)
            {
                var value = this[i];
                if (value < 0 || double.IsNaN(value))
                {
                    previous = double.NaN; // variation only between neighbouring known seconds
                    continue;
                }
                if (stats.Valid == 0 || value < stats.Min) stats.Min = value;
                if (stats.Valid == 0 || value > stats.Max) stats.Max = value;
                sum += value;
                stats.Valid++;
                if (!double.IsNaN(previous))
                {
                    diffs += Math.Abs(value - previous);
                    pairs++;
                }
                previous = value;
            }
            if (stats.Valid > 0) stats.Average = sum / stats.Valid;
            if (pairs > 0) stats.Variation = diffs / pairs;
            return stats;
        }
    }

    public struct RingStats
    {
        /// <summary>Known values in the window.</summary>
        public int Valid;
        public double Min, Max, Average;
        /// <summary>Mean absolute difference of neighbouring known values (RFC 3550's jitter idea, unsmoothed); NaN with fewer than two.</summary>
        public double Variation;
    }

    /// <summary>One peer's last minute.</summary>
    public sealed class PeerHistory
    {
        public const int Window = 60;

        public readonly Ring Rtt = new Ring(Window);
        public readonly Ring Path = new Ring(Window);
        /// <summary>Bytes per second out and in, and resends per second.</summary>
        public readonly Ring OutRate = new Ring(Window), InRate = new Ring(Window), Resent = new Ring(Window);

        private bool _have;
        private LinkCounters _last;
        private long _lastAt;

        public int Samples => Rtt.Count;

        internal void Add(LinkCounters now, long at)
        {
            Rtt.Add(now.RttMs >= 0 && !double.IsNaN(now.RttMs) ? now.RttMs : -1);
            Path.Add(now.Path);
            if (!_have || at <= _lastAt)
            {
                OutRate.Add(-1);
                InRate.Add(-1);
                Resent.Add(-1);
            }
            else
            {
                var seconds = (at - _lastAt) / 1000.0;
                OutRate.Add(Delta(now.BytesOut, _last.BytesOut) / seconds);
                InRate.Add(Delta(now.BytesIn, _last.BytesIn) / seconds);
                Resent.Add(Delta(now.Resent, _last.Resent));
            }
            _have = true;
            _last = now;
            _lastAt = at;
        }

        // A total that went down belongs to a new link: this second counts from zero.
        private static double Delta(long now, long before) => now >= before ? now - before : now;

        /// <summary>Resends in the window (seconds with a known count).</summary>
        public long ResentInWindow
        {
            get
            {
                long total = 0;
                for (var i = 0; i < Resent.Count; i++)
                    if (Resent[i] > 0) total += (long)Resent[i];
                return total;
            }
        }
    }

    /// <summary>The sampler: <see cref="Due"/> once a second, then <see cref="Add"/> for every peer.</summary>
    public sealed class LinkSampler
    {
        public const long IntervalMs = 1000;

        private readonly Dictionary<int, PeerHistory> _peers = new Dictionary<int, PeerHistory>();
        private long _next = long.MinValue;

        /// <summary>Samples taken (any peer).</summary>
        public long Taken { get; private set; }

        /// <summary>True once per <see cref="IntervalMs"/>; the next is due a second after this one, not after the call.</summary>
        public bool Due(long nowMs)
        {
            if (_next != long.MinValue && nowMs < _next) return false;
            _next = _next == long.MinValue || nowMs - _next > IntervalMs ? nowMs + IntervalMs : _next + IntervalMs;
            return true;
        }

        public void Add(int peer, LinkCounters counters, long nowMs)
        {
            if (!_peers.TryGetValue(peer, out var history))
            {
                history = new PeerHistory();
                _peers[peer] = history;
            }
            history.Add(counters, nowMs);
            Taken++;
        }

        public PeerHistory Get(int peer) => _peers.TryGetValue(peer, out var history) ? history : null;

        public void Remove(int peer) => _peers.Remove(peer);

        /// <summary>Forgets every peer but the ones in <paramref name="keep"/>.</summary>
        public void Keep(ICollection<int> keep)
        {
            var gone = new List<int>();
            foreach (var peer in _peers.Keys)
                if (!keep.Contains(peer)) gone.Add(peer);
            foreach (var peer in gone) _peers.Remove(peer);
        }

        public void Clear()
        {
            _peers.Clear();
            _next = long.MinValue;
        }

        public IEnumerable<int> Peers => _peers.Keys;
    }
}
