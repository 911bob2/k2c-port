// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The PeerLink's buffers. They grow by doubling up to what the link's bounds allow and are then
// reused, so a link in steady state allocates nothing per frame. No Unity or game types.

using System;

namespace K2C.Mod.Net.Links
{
    /// <summary>
    /// The sender's retained frames, oldest first, each stored as it goes on the wire (LDATA
    /// header and frame) in one byte ring. Frames never wrap inside the ring, so each one can be
    /// handed to a path as one contiguous range.
    /// </summary>
    public sealed class SendRing
    {
        private const int InitialBytes = 64 * 1024;
        private const int ShrinkAbove = 1024 * 1024;

        private readonly int _maxPhysical;
        private byte[] _bytes = new byte[InitialBytes];
        private int _tail;
        private int[] _off = new int[64];
        private int[] _len = new int[64];
        private int _head, _count;
        private long _wireBytes;

        /// <param name="maxWireBytes">The most wire bytes the link will ever retain at once.</param>
        public SendRing(long maxWireBytes)
        {
            // One frame of waste at the end of the ring plus the frame being added.
            var max = maxWireBytes + 2L * LinkWire.MaxWire;
            _maxPhysical = (int)Math.Min(int.MaxValue - 64, max);
        }

        public int Count => _count;
        public long WireBytes => _wireBytes;
        public long PayloadBytes => _wireBytes - (long)_count * LinkWire.DataHeader;
        public int Capacity => _bytes.Length;

        /// <summary>Appends <c>[LDATA][seq][frame]</c>.</summary>
        public void Append(uint seq, byte[] frame, int offset, int count)
        {
            var wire = LinkWire.DataHeader + count;
            if (_count == _off.Length) GrowEntries();
            var at = Alloc(wire);
            LinkWire.WriteDataHeader(_bytes, at, seq);
            Buffer.BlockCopy(frame, offset, _bytes, at + LinkWire.DataHeader, count);
            var slot = (_head + _count) & (_off.Length - 1);
            _off[slot] = at;
            _len[slot] = wire;
            _count++;
            _wireBytes += wire;
        }

        /// <summary>The <paramref name="index"/>-th retained frame (0 = oldest) as wire bytes.</summary>
        public void Get(int index, out byte[] array, out int offset, out int length)
        {
            var slot = (_head + index) & (_off.Length - 1);
            array = _bytes;
            offset = _off[slot];
            length = _len[slot];
        }

        public int WireLength(int index) => _len[(_head + index) & (_off.Length - 1)];

        public void PopFront()
        {
            if (_count == 0) throw new InvalidOperationException("ring empty");
            _wireBytes -= _len[_head];
            _head = (_head + 1) & (_off.Length - 1);
            _count--;
            if (_count == 0)
            {
                _head = 0;
                _tail = 0;
                if (_bytes.Length > ShrinkAbove) _bytes = new byte[InitialBytes];
            }
        }

        public void Release()
        {
            _bytes = new byte[0];
            _off = new int[1];
            _len = new int[1];
            _head = _count = _tail = 0;
            _wireBytes = 0;
        }

        private int Alloc(int length)
        {
            if (_count == 0) _tail = 0;
            var start = _count == 0 ? 0 : _off[_head];
            if (_count == 0 || _tail > start)
            {
                // Used: [start, tail). Free: [tail, end) and [0, start).
                if (_bytes.Length - _tail >= length) return Take(_tail, length);
                if (start > length) return Take(0, length); // strictly: tail must stay below start
            }
            else if (start - _tail > length)
            {
                // Wrapped. Used: [start, end) and [0, tail). Free: [tail, start).
                return Take(_tail, length);
            }
            Grow(length);
            return Take(_tail, length);
        }

        private int Take(int at, int length)
        {
            _tail = at + length;
            return at;
        }

        // Copies the retained frames, in order, to the front of a larger (or, at the cap, a fresh)
        // array. Rare: only while a backlog builds up.
        private void Grow(int length)
        {
            var needed = _wireBytes + length;
            var size = Math.Max((long)_bytes.Length * 2, needed);
            if (size > _maxPhysical) size = Math.Max(_maxPhysical, needed);
            var grown = new byte[size];
            var position = 0;
            for (var i = 0; i < _count; i++)
            {
                var slot = (_head + i) & (_off.Length - 1);
                Buffer.BlockCopy(_bytes, _off[slot], grown, position, _len[slot]);
                _off[slot] = position;
                position += _len[slot];
            }
            _bytes = grown;
            _tail = position;
        }

        private void GrowEntries()
        {
            var size = _off.Length * 2;
            var off = new int[size];
            var len = new int[size];
            for (var i = 0; i < _count; i++)
            {
                var slot = (_head + i) & (_off.Length - 1);
                off[i] = _off[slot];
                len[i] = _len[slot];
            }
            _off = off;
            _len = len;
            _head = 0;
        }
    }

    /// <summary>
    /// Frames that arrived ahead of the next one to deliver, indexed by sequence number. Holds
    /// only sequence numbers in <c>(next, next + capacity)</c>, so slots never collide.
    /// </summary>
    public sealed class ReorderTable
    {
        private byte[][] _slots = new byte[64][];
        private long[] _seqs = new long[64];
        private int _count;
        private long _bytes;

        public int Count => _count;
        /// <summary>Payload bytes held (LDATA header excluded).</summary>
        public long Bytes => _bytes;
        public int Capacity => _slots.Length;

        public bool Contains(long seq)
        {
            var slot = (int)(seq & (_slots.Length - 1));
            return _slots[slot] != null && _seqs[slot] == seq;
        }

        /// <summary>Stores a frame; the caller has checked <c>next &lt; seq &lt; next + bound</c> and that it is new.</summary>
        public void Put(long seq, long next, byte[] frame)
        {
            while (seq - next >= _slots.Length) Grow();
            var slot = (int)(seq & (_slots.Length - 1));
            _slots[slot] = frame;
            _seqs[slot] = seq;
            _count++;
            _bytes += frame.Length - LinkWire.DataHeader;
        }

        public bool TryTake(long seq, out byte[] frame)
        {
            var slot = (int)(seq & (_slots.Length - 1));
            frame = _slots[slot];
            if (frame == null || _seqs[slot] != seq)
            {
                frame = null;
                return false;
            }
            _slots[slot] = null;
            _count--;
            _bytes -= frame.Length - LinkWire.DataHeader;
            return true;
        }

        public void Clear()
        {
            for (var i = 0; i < _slots.Length; i++) _slots[i] = null;
            _count = 0;
            _bytes = 0;
        }

        private void Grow()
        {
            var size = _slots.Length * 2;
            var slots = new byte[size][];
            var seqs = new long[size];
            for (var i = 0; i < _slots.Length; i++)
            {
                if (_slots[i] == null) continue;
                var slot = (int)(_seqs[i] & (size - 1));
                slots[slot] = _slots[i];
                seqs[slot] = _seqs[i];
            }
            _slots = slots;
            _seqs = seqs;
        }
    }

    /// <summary>Delivered frames waiting for the caller: (array, offset, count), in order.</summary>
    public sealed class OutputQueue
    {
        private byte[][] _arrays = new byte[64][];
        private int[] _offsets = new int[64];
        private int[] _counts = new int[64];
        private int _head, _count;
        private long _bytes;

        public int Count => _count;
        public long Bytes => _bytes;

        public void Push(byte[] array, int offset, int count)
        {
            if (_count == _arrays.Length) Grow();
            var slot = (_head + _count) & (_arrays.Length - 1);
            _arrays[slot] = array;
            _offsets[slot] = offset;
            _counts[slot] = count;
            _count++;
            _bytes += count;
        }

        public bool TryPop(out byte[] array, out int offset, out int count)
        {
            if (_count == 0)
            {
                array = null;
                offset = count = 0;
                return false;
            }
            array = _arrays[_head];
            offset = _offsets[_head];
            count = _counts[_head];
            _arrays[_head] = null;
            _head = (_head + 1) & (_arrays.Length - 1);
            _count--;
            _bytes -= count;
            return true;
        }

        private void Grow()
        {
            var size = _arrays.Length * 2;
            var arrays = new byte[size][];
            var offsets = new int[size];
            var counts = new int[size];
            for (var i = 0; i < _count; i++)
            {
                var slot = (_head + i) & (_arrays.Length - 1);
                arrays[i] = _arrays[slot];
                offsets[i] = _offsets[slot];
                counts[i] = _counts[slot];
            }
            _arrays = arrays;
            _offsets = offsets;
            _counts = counts;
            _head = 0;
        }
    }

    /// <summary>A FIFO of ints (the wire sizes of LDATA frames in flight on the relay).</summary>
    public sealed class IntFifo
    {
        private int[] _items = new int[64];
        private int _head, _count;

        public int Count => _count;

        public void Push(int value)
        {
            if (_count == _items.Length)
            {
                var grown = new int[_items.Length * 2];
                for (var i = 0; i < _count; i++) grown[i] = _items[(_head + i) & (_items.Length - 1)];
                _items = grown;
                _head = 0;
            }
            _items[(_head + _count) & (_items.Length - 1)] = value;
            _count++;
        }

        public int Pop()
        {
            if (_count == 0) throw new InvalidOperationException("fifo empty");
            var value = _items[_head];
            _head = (_head + 1) & (_items.Length - 1);
            _count--;
            return value;
        }

        public void Clear() => _head = _count = 0;
    }
}
