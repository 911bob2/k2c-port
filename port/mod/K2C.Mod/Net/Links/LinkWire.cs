// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The link layer's frames (docs/research/direct-path-links.md, "Wire format"). They sit beside the
// mod's own kinds (Framing.cs: 0x01-0x03 game data, 0x10-0x18 session control) and the signalling
// kinds of direct-path.md 5.2 (0x20, 0x28-0x2B). All integers little-endian, like Framing.
//
//   0x21 LDATA        [kind][u32 seq][frame]                 a numbered frame, either path
//   0x23 ACK          [kind][u32 delivered][u32 relay count] cumulative; either path
//   0x24 PROBE        [kind][u32 nonce][u32 sender ms][u32 first][u32 last seq sent on this path]
//                                                            direct only (first, last: 0 = none yet)
//   0x25 PROBE_REPLY  [kind][the PROBE's nonce and ms]       direct path only
//   0x26 PATH         [kind][u8 1 relay / 2 direct][u32 seq] relay only: the sender's switch
//   0x27 LEND         [kind][u8 reason]                      relay only: this side ended the link
//
// 0x22 stays free. Link frames are never numbered and never handed to the game.
// No Unity or game types: compiles into tests/unit/links.

namespace K2C.Mod.Net.Links
{
    public static class LinkWire
    {
        public const byte KindData = 0x21;
        public const byte KindAck = 0x23;
        public const byte KindProbe = 0x24;
        public const byte KindProbeReply = 0x25;
        public const byte KindPath = 0x26;
        public const byte KindEnd = 0x27;

        /// <summary>LINK_CAPS of direct-path.md 5.2; signalling, passed through untouched.</summary>
        public const byte KindCaps = 0x20;
        public const byte FirstSignal = 0x28, LastSignal = 0x2F;

        public const int DataHeader = 5;
        public const int AckSize = 9;
        public const int ProbeSize = 17;
        public const int ProbeReplySize = 9;
        public const int PathSize = 6;
        public const int EndSize = 2;

        public const byte PathRelay = 1, PathDirect = 2;

        /// <summary>A relay payload is at most this (services/relay/PROTOCOL.md); a direct message as well.</summary>
        public const int MaxWire = 65536;
        /// <summary>The largest frame the game may hand to the link: one relay payload less the LDATA header.</summary>
        public const int MaxFrame = MaxWire - DataHeader;

        /// <summary>A kind this layer consumes itself (0x21-0x27).</summary>
        public static bool IsLinkKind(byte kind) => kind >= KindData && kind <= KindEnd;

        /// <summary>Signalling (LINK_CAPS, RTC_*): unnumbered, relay only, passed to the caller as is.</summary>
        public static bool IsSignal(byte kind) => kind == KindCaps || (kind >= FirstSignal && kind <= LastSignal);

        // ---- end reasons (LEND's byte; also PeerLink.EndCode) --------------------------------

        public const byte EndClosed = 1;          // this side closed it (left, peer_left, session over)
        public const byte EndBacklog = 2;         // more unacknowledged than the bound
        public const byte EndAckTimeout = 3;      // the peer acknowledged nothing for too long
        public const byte EndPeerSilent = 4;      // nothing at all from the peer for too long
        public const byte EndRelayLost = 5;       // the relay path went down
        public const byte EndSeqExhausted = 6;    // u32 sequence space used up
        public const byte EndMalformed = 10;      // a frame shorter than its kind needs, an empty LDATA
        public const byte EndTooLarge = 11;       // a frame above MaxWire
        public const byte EndBadSeq = 12;         // a sequence number no honest sender sends on that path
        public const byte EndSeqAhead = 13;       // further ahead than the reorder window
        public const byte EndReorderBytes = 14;   // reorder buffer bytes above the bound
        public const byte EndBadAck = 15;         // acknowledges what was never sent
        public const byte EndBadPath = 16;        // PATH out of turn
        public const byte EndForeignKind = 17;    // a kind that has no business on that path
        public const byte EndPlainAfterNumbered = 18; // an unnumbered game frame after numbering began
        public const byte EndDupFlood = 19;       // more duplicates than one resend round can produce
        public const byte EndPeerEnded = 32;      // the peer sent LEND (its reason is in PeerEndCode)

        public static string EndName(byte code)
        {
            switch (code)
            {
                case EndClosed: return "closed";
                case EndBacklog: return "backlog";
                case EndAckTimeout: return "ack_timeout";
                case EndPeerSilent: return "peer_silent";
                case EndRelayLost: return "relay_lost";
                case EndSeqExhausted: return "seq_exhausted";
                case EndMalformed: return "malformed";
                case EndTooLarge: return "frame_too_large";
                case EndBadSeq: return "bad_seq";
                case EndSeqAhead: return "seq_ahead";
                case EndReorderBytes: return "reorder_bytes";
                case EndBadAck: return "bad_ack";
                case EndBadPath: return "bad_path";
                case EndForeignKind: return "foreign_kind";
                case EndPlainAfterNumbered: return "plain_after_numbered";
                case EndDupFlood: return "dup_flood";
                case EndPeerEnded: return "peer_ended";
                default: return "unknown";
            }
        }

        // ---- encoding (into a caller's buffer; no allocation) --------------------------------

        public static void WriteU32(byte[] buffer, int offset, uint value)
        {
            buffer[offset] = (byte)value;
            buffer[offset + 1] = (byte)(value >> 8);
            buffer[offset + 2] = (byte)(value >> 16);
            buffer[offset + 3] = (byte)(value >> 24);
        }

        public static uint ReadU32(byte[] buffer, int offset) =>
            (uint)(buffer[offset] | buffer[offset + 1] << 8 | buffer[offset + 2] << 16 | buffer[offset + 3] << 24);

        public static int WriteDataHeader(byte[] buffer, int offset, uint seq)
        {
            buffer[offset] = KindData;
            WriteU32(buffer, offset + 1, seq);
            return DataHeader;
        }

        public static int WriteAck(byte[] buffer, uint delivered, uint relayCount)
        {
            buffer[0] = KindAck;
            WriteU32(buffer, 1, delivered);
            WriteU32(buffer, 5, relayCount);
            return AckSize;
        }

        public static int WriteProbe(byte[] buffer, uint nonce, uint millis, uint firstSeqOnPath, uint lastSeqOnPath)
        {
            buffer[0] = KindProbe;
            WriteU32(buffer, 1, nonce);
            WriteU32(buffer, 5, millis);
            WriteU32(buffer, 9, firstSeqOnPath);
            WriteU32(buffer, 13, lastSeqOnPath);
            return ProbeSize;
        }

        public static int WritePath(byte[] buffer, byte path, uint seq)
        {
            buffer[0] = KindPath;
            buffer[1] = path;
            WriteU32(buffer, 2, seq);
            return PathSize;
        }

        public static int WriteEnd(byte[] buffer, byte reason)
        {
            buffer[0] = KindEnd;
            buffer[1] = reason;
            return EndSize;
        }
    }
}
