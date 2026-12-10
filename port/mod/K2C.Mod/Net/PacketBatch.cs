// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;

namespace K2C.Mod.Net
{
    /// <summary>
    /// One game packet being built: a 16-bit message count followed by <c>[code][body]</c> per
    /// message, the layout of the game's message-oriented transports. Messages are serialized
    /// with the game's own writer when they are added.
    /// </summary>
    internal sealed class PacketBatch
    {
        /// <summary>A batch is sent before it grows beyond this, so normal traffic fits one relay frame.</summary>
        public const int FlushThreshold = RelayProtocol.MaxPayload - 1024;
        private const int InitialBuffer = 64 * 1024;

        private byte[] _buffer = new byte[InitialBuffer];
        private int _size = 2;
        private short _count;

        public bool Empty => _count == 0;
        public int Size => _size;
        public short Count => _count;
        /// <summary>The bytes so far (valid up to <see cref="Size"/>).</summary>
        public byte[] Buffer => _buffer;

        /// <summary>Whether a message of about <paramref name="bytes"/> bytes should start a new packet.</summary>
        public bool WouldOverflow(int bytes) => _count > 0 && (_size + bytes + 1 > FlushThreshold || _count == short.MaxValue);

        /// <summary>Serializes one message; false if the game's writer refused it.</summary>
        public bool Add(byte code, MessageBase message, out int start)
        {
            start = _size;
            var size = Math.Max(0, message.Size());
            EnsureCapacity(_size + size + 1 + 256);
            for (var attempt = 0; attempt < 4; attempt++)
            {
                var writer = new NetworkWriter(ref _buffer, _size);
                var ok = writer.Write(code) & message.Serialize(writer);
                if (ok)
                {
                    _size += writer.Writer.Length;
                    _count++;
                    return true;
                }
                EnsureCapacity(_buffer.Length * 2);
            }
            return false;
        }

        /// <summary>Appends one already serialized message (<c>[code][body]</c>).</summary>
        public void AddRaw(byte[] source, int offset, int count)
        {
            EnsureCapacity(_size + count);
            System.Buffer.BlockCopy(source, offset, _buffer, _size, count);
            _size += count;
            _count++;
        }

        /// <summary>Writes the count and returns the packet as relay payloads; the batch is empty afterwards.</summary>
        public List<byte[]> TakeFrames()
        {
            new NetworkWriter(ref _buffer, 0).Write(_count);
            // Pieces of at most one link frame: with the 5-byte LDATA header each still fills at most
            // one relay payload. The reassembler takes pieces of any size, so older peers read them too.
            var frames = Framing.Split(_buffer, 0, _size, Links.LinkWire.MaxFrame);
            Reset();
            return frames;
        }

        public void Reset()
        {
            _size = 2;
            _count = 0;
            if (_buffer.Length > 4 * InitialBuffer) _buffer = new byte[InitialBuffer];
        }

        private void EnsureCapacity(int needed)
        {
            if (_buffer.Length >= needed) return;
            var grown = new byte[Math.Max(needed, _buffer.Length * 2)];
            System.Buffer.BlockCopy(_buffer, 0, grown, 0, _size);
            _buffer = grown;
        }
    }
}
