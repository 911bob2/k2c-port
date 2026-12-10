// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// One direct attempt as a PeerLink path: one WebRTC connection with its one data channel. Made
// for one attempt and never reused (a new attempt is a new object). Polled once per frame on the
// main thread by its owner (DirectPeer) before the link's Tick; the native side only queues.
// For tests it can swallow everything silently in either direction (a channel that dies without
// closing), which only the automation channel switches on. No Unity or game types.

using System;
using K2C.Mod.Net.Links;

namespace K2C.Mod.Net.Direct
{
    public sealed class DirectPath : ILinkPath
    {
        /// <summary>Messages taken from the native side and not yet read by the link, at most (bytes).</summary>
        public const long MaxQueuedBytes = 32L * 1024 * 1024;

        private IRtcChannel _channel;
        private readonly byte[] _scratch = new byte[LinkWire.MaxWire];
        private byte[][] _queue = new byte[64][];
        private int _head, _count;
        private long _queuedBytes;

        public readonly ushort Attempt;
        public readonly bool Offerer;
        public readonly long CreatedAt;

        public DirectPath(IRtcChannel channel, ushort attempt, bool offerer, long now)
        {
            _channel = channel ?? throw new ArgumentNullException(nameof(channel));
            Attempt = attempt;
            Offerer = offerer;
            CreatedAt = now;
        }

        // ---- what happened -----------------------------------------------------------------

        /// <summary>The local description once gathering ended (or was cut short), else null.</summary>
        public string LocalDescription { get; private set; }
        public bool Opened { get; private set; }
        public bool EverOpened { get; private set; }
        /// <summary>The native side reported the connection over (its code in <see cref="ClosedCode"/>).</summary>
        public bool ChannelClosed { get; private set; }
        public int ClosedCode { get; private set; } = -1;
        /// <summary><see cref="Close"/> was called (by the link, the owner or a test).</summary>
        public bool Closed { get; private set; }
        public string LastError { get; private set; }
        public int Errors { get; private set; }
        public long OpenedAt { get; private set; } = -1;
        public string SelectedPair { get; private set; } = "";
        public long MessagesIn, BytesIn, MessagesOut, BytesOut, Refused, Dropped;

        // ---- test switches (automation only) -----------------------------------------------

        /// <summary>Everything arriving is dropped silently (counted in <see cref="SwallowedIn"/>).</summary>
        public bool BlackholeIn;
        /// <summary>Everything sent is dropped silently and reported sent (counted in <see cref="SwallowedOut"/>).</summary>
        public bool BlackholeOut;
        public long SwallowedIn, SwallowedOut;

        // ---- owner ---------------------------------------------------------------------------

        public int Offer() => _channel != null ? _channel.Offer() : RtcNative.EState;
        public int SetRemote(string sdp, bool isOffer) => _channel != null ? _channel.SetRemote(sdp, isOffer) : RtcNative.EState;
        public void FlushDescription() => _channel?.FlushDescription();

        /// <summary>Takes every event the native side queued. Once per frame, before the link's Tick.</summary>
        public void Poll(long now)
        {
            if (_channel == null) return;
            for (var budget = 0; budget < 4096 && _channel.Poll(out var e); budget++)
            {
                switch (e.Kind)
                {
                    case RtcNative.EvDescription:
                        LocalDescription = System.Text.Encoding.ASCII.GetString(_channel.Data, 0, e.Size);
                        break;
                    case RtcNative.EvOpen:
                        Opened = EverOpened = true;
                        OpenedAt = now;
                        SelectedPair = (_channel.SelectedPair() ?? "").Replace('\n', '|');
                        break;
                    case RtcNative.EvMessage:
                        OnMessage(e);
                        break;
                    case RtcNative.EvClosed:
                        ChannelClosed = true;
                        ClosedCode = e.Code;
                        Opened = false;
                        break;
                    case RtcNative.EvError:
                        Errors++;
                        LastError = e.Code + ":" + System.Text.Encoding.ASCII.GetString(_channel.Data, 0, Math.Min(e.Size, 200));
                        break;
                }
                if (_channel == null) return;
            }
        }

        private void OnMessage(RtcEvent e)
        {
            if (BlackholeIn)
            {
                SwallowedIn++;
                return;
            }
            if (e.Code != 0 || e.Size <= 0 || e.Size > LinkWire.MaxWire)
            {
                // Text from a browser's send(string), or a size the shim never hands out: not ours.
                Dropped++;
                return;
            }
            if (_queuedBytes + e.Size > MaxQueuedBytes)
            {
                // The link stopped reading (its caller does not take frames): give the path up.
                LastError = "receive queue over " + MaxQueuedBytes + " bytes";
                Close();
                return;
            }
            var frame = new byte[e.Size];
            Buffer.BlockCopy(_channel.Data, 0, frame, 0, e.Size);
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
            MessagesIn++;
            BytesIn += frame.Length;
        }

        // ---- ILinkPath -----------------------------------------------------------------------

        public bool IsUp => Opened && !ChannelClosed && !Closed;

        public long Buffered
        {
            get
            {
                if (BlackholeOut || _channel == null) return 0;
                var value = _channel.Buffered();
                return value > 0 ? value : 0;
            }
        }

        public bool Send(byte[] buffer, int offset, int count)
        {
            if (!IsUp || count <= 0 || count > LinkWire.MaxWire) return false;
            if (BlackholeOut)
            {
                SwallowedOut++;
                return true;
            }
            var data = buffer;
            if (offset != 0)
            {
                Buffer.BlockCopy(buffer, offset, _scratch, 0, count);
                data = _scratch;
            }
            var result = _channel.Send(data, count);
            if (result != RtcNative.Ok)
            {
                Refused++;
                return false;
            }
            MessagesOut++;
            BytesOut += count;
            return true;
        }

        public bool TryReceive(out byte[] frame)
        {
            if (_count == 0 || Closed)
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
            if (Closed) return;
            Closed = true;
            Opened = false;
            for (var i = 0; i < _queue.Length; i++) _queue[i] = null;
            _head = _count = 0;
            _queuedBytes = 0;
            var channel = _channel;
            _channel = null;
            channel?.Dispose();
        }
    }
}
