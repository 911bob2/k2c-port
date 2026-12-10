// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// One way of reaching one peer, as a PeerLink sees it: the relay (through RelayClient) or one
// direct data channel (through the native shim or the browser's jslib). A path is reliable and
// ordered while it is up (a WebSocket through the relay; an ordered, reliable SCTP channel); the
// link checks that and ends when a path breaks it. No Unity or game types.

using System;

namespace K2C.Mod.Net.Links
{
    public interface ILinkPath
    {
        /// <summary>The path can carry frames now (relay: socket open; direct: channel open).</summary>
        bool IsUp { get; }

        /// <summary>Bytes handed to the path and not yet on the wire (direct: the channel's buffered amount).</summary>
        long Buffered { get; }

        /// <summary>
        /// Sends one frame. The path copies the bytes (or is done with them) before it returns.
        /// False when it refuses (down, or its buffer is full); the link tries again later.
        /// </summary>
        bool Send(byte[] buffer, int offset, int count);

        /// <summary>
        /// The oldest frame that arrived, or false. The array is the whole frame and belongs to
        /// the link from then on (the path never touches it again).
        /// </summary>
        bool TryReceive(out byte[] frame);

        /// <summary>The link is done with this path (direct: free the peer connection). Called once.</summary>
        void Close();
    }

    /// <summary>
    /// A path whose arrivals are pushed in by its owner: the relay's per-peer path, filled by the
    /// pump that drains <c>RelayClient.TryDequeue</c> and sends through a delegate. Bounded: past
    /// <see cref="MaxQueuedBytes"/> it faults (goes down), as RelayClient does past 32 MiB.
    /// </summary>
    public sealed class QueuedPath : ILinkPath
    {
        private readonly Func<byte[], int, int, bool> _send;
        private readonly Func<bool> _isUp;
        private byte[][] _queue = new byte[16][];
        private int _head, _count;
        private long _queuedBytes;
        private bool _closed, _faulted;

        public const long DefaultMaxQueuedBytes = 32L * 1024 * 1024;
        public readonly long MaxQueuedBytes;

        public QueuedPath(Func<byte[], int, int, bool> send, Func<bool> isUp, long maxQueuedBytes = DefaultMaxQueuedBytes)
        {
            _send = send ?? throw new ArgumentNullException(nameof(send));
            _isUp = isUp ?? throw new ArgumentNullException(nameof(isUp));
            MaxQueuedBytes = maxQueuedBytes;
        }

        public bool IsUp => !_closed && !_faulted && _isUp();
        public bool Faulted => _faulted;
        public long Buffered => 0;
        public int Queued => _count;
        public long QueuedBytes => _queuedBytes;

        public bool Send(byte[] buffer, int offset, int count) => IsUp && _send(buffer, offset, count);

        /// <summary>Owner: one frame arrived (the array is handed over). False if it was dropped (closed or faulted).</summary>
        public bool Enqueue(byte[] frame)
        {
            if (_closed || _faulted || frame == null) return false;
            if (_queuedBytes + frame.Length > MaxQueuedBytes)
            {
                _faulted = true;
                Clear();
                return false;
            }
            if (_count == _queue.Length)
            {
                var grown = new byte[_queue.Length * 2][];
                for (var i = 0; i < _count; i++) grown[i] = _queue[(_head + i) % _queue.Length];
                _queue = grown;
                _head = 0;
            }
            _queue[(_head + _count) % _queue.Length] = frame;
            _count++;
            _queuedBytes += frame.Length;
            return true;
        }

        public bool TryReceive(out byte[] frame)
        {
            if (_count == 0 || _closed)
            {
                frame = null;
                return false;
            }
            frame = _queue[_head];
            _queue[_head] = null;
            _head = (_head + 1) % _queue.Length;
            _count--;
            _queuedBytes -= frame.Length;
            return true;
        }

        public void Close()
        {
            _closed = true;
            Clear();
        }

        private void Clear()
        {
            for (var i = 0; i < _queue.Length; i++) _queue[i] = null;
            _head = _count = 0;
            _queuedBytes = 0;
        }
    }
}
