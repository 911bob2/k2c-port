// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The signalling frames of the direct path (docs/research/direct-path.md 5.2, docs/port/multiplayer.md
// "Direct path"). They travel on the relay only, unnumbered (PeerLink.SendSignal), and the relay
// does not read them. Integers little-endian, like Framing.
//
//   0x20 LINK_CAPS   [kind][u8 version][u8 flags][u16 largest message, 0 = 65536]
//   0x28 RTC_OFFER   [kind][u16 attempt][SDP, UTF-8]     host to joiner
//   0x29 RTC_ANSWER  [kind][u16 attempt][SDP, UTF-8]     joiner to host
//   0x2A             reserved (trickle)
//   0x2B RTC_END     [kind][u16 attempt][u8 reason]      either side
//   0x2C-0x2F        reserved; ignored
//
// No Unity or game types: compiles into tests/unit/direct.

using System;
using System.Text;
using K2C.Mod.Net.Links;

namespace K2C.Mod.Net.Direct
{
    public static class DirectWire
    {
        public const byte KindCaps = LinkWire.KindCaps;
        public const byte KindOffer = 0x28;
        public const byte KindAnswer = 0x29;
        public const byte KindCandidate = 0x2A;
        public const byte KindEnd = 0x2B;

        /// <summary>The link layer's version this build speaks (LINK_CAPS).</summary>
        public const byte LinkVersion = 1;

        public const byte FlagDirect = 1;   // this side may take a direct path now
        public const byte FlagBrowser = 2;  // this side is the browser build (no native library)

        public const int CapsSize = 5;
        public const int EndSize = 4;
        public const int SignalHeader = 3;
        /// <summary>A description, at most (direct-path.md 5.3); a longer one is a framing error.</summary>
        public const int MaxSdp = 16 * 1024;

        public const byte EndFailed = 1, EndNotNow = 2, EndLimit = 3, EndRetry = 4, EndClosed = 5;

        public static string EndName(byte reason)
        {
            switch (reason)
            {
                case EndFailed: return "failed";
                case EndNotNow: return "not_now";
                case EndLimit: return "limit";
                case EndRetry: return "retry";
                case EndClosed: return "closed";
                default: return "unknown";
            }
        }

        public static byte[] Caps(byte flags)
        {
            // 0 for the largest message: 65536 does not fit a u16, and it is what both paths carry.
            return new byte[] { KindCaps, LinkVersion, flags, 0, 0 };
        }

        /// <summary>False when the frame is not a well-formed LINK_CAPS. A later version may append bytes.</summary>
        public static bool ReadCaps(byte[] frame, int offset, int count, out byte version, out byte flags, out int maxMessage)
        {
            version = flags = 0;
            maxMessage = 0;
            if (frame == null || count < CapsSize || frame[offset] != KindCaps) return false;
            version = frame[offset + 1];
            flags = frame[offset + 2];
            var size = frame[offset + 3] | frame[offset + 4] << 8;
            maxMessage = size == 0 ? LinkWire.MaxWire : size;
            return version >= 1;
        }

        public static byte[] Description(byte kind, ushort attempt, string sdp)
        {
            var bytes = Encoding.UTF8.GetBytes(sdp ?? "");
            var frame = new byte[SignalHeader + bytes.Length];
            frame[0] = kind;
            frame[1] = (byte)attempt;
            frame[2] = (byte)(attempt >> 8);
            Buffer.BlockCopy(bytes, 0, frame, SignalHeader, bytes.Length);
            return frame;
        }

        /// <summary>
        /// An offer or answer. False (with <paramref name="why"/>) when malformed: too short,
        /// attempt 0, a description over <see cref="MaxSdp"/> or not plain printable ASCII lines.
        /// </summary>
        public static bool ReadDescription(byte[] frame, int offset, int count, out ushort attempt, out string sdp, out string why)
        {
            attempt = 0;
            sdp = null;
            why = null;
            if (count < SignalHeader + 1)
            {
                why = "description frame of " + count + " bytes";
                return false;
            }
            attempt = (ushort)(frame[offset + 1] | frame[offset + 2] << 8);
            if (attempt == 0)
            {
                why = "attempt 0";
                return false;
            }
            var length = count - SignalHeader;
            if (length > MaxSdp)
            {
                why = "description of " + length + " bytes (at most " + MaxSdp + ")";
                return false;
            }
            // SDP is ASCII (RFC 8866 allows UTF-8 in a few free-text fields we never need).
            for (var i = offset + SignalHeader; i < offset + count; i++)
            {
                var c = frame[i];
                if (c != '\r' && c != '\n' && (c < 0x20 || c > 0x7E))
                {
                    why = "description with byte " + c;
                    return false;
                }
            }
            sdp = Encoding.ASCII.GetString(frame, offset + SignalHeader, length);
            return true;
        }

        public static byte[] End(ushort attempt, byte reason) =>
            new byte[] { KindEnd, (byte)attempt, (byte)(attempt >> 8), reason };

        public static bool ReadEnd(byte[] frame, int offset, int count, out ushort attempt, out byte reason)
        {
            attempt = 0;
            reason = 0;
            if (count < EndSize || frame[offset] != KindEnd) return false;
            attempt = (ushort)(frame[offset + 1] | frame[offset + 2] << 8);
            reason = frame[offset + 3];
            return true;
        }
    }
}
