// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The mod's own framing inside relay payloads (docs/port/multiplayer.md, "Transport"). Pure C#: no
// Unity or game types, so it compiles into the stand-alone tests under tests/unit/net.
//
// Every relay payload starts with one kind byte:
//   0x01 DATA        [kind][packet]                       a whole game packet
//   0x02 FRAG_FIRST  [kind][u32 LE total][bytes]          first piece of a larger packet
//   0x03 FRAG_MORE   [kind][bytes]                        next piece; the packet is complete
//                                                         once `total` bytes have arrived
//   0x10 HELLO       [kind][u8 mod net version][UTF-8 player name]
//   0x11 SAMPLE      [kind][u32 seq][i32 day][u8 night][f32 host time]([u32 client pool ops])   state-hash marker
//   0x12 ROLE        [kind][u8 role]           joining side: 1 play, 2 watch
//   0x13 ROLE_REPLY  [kind][u8 answer]         host: 1 player, 2 watcher, 3 offer to watch, 4 full
//   0x14 WATCH       [kind][u8 event][u8 why]  host to a watcher: 1 start joining, 2 end (why below)
//   0x15 WATCHING    [kind][u8 what]           watcher to host: 1 its game is playing
//   0x16 CHEATS      [kind][u8 flags]          host to player and watchers: the cheat policy
//                                              (1 allowed, 2 infinite money, 4 invulnerable, 8 campaign marked)
//   0x17 CHEAT       [kind][u32 id][UTF-8 line]              player or watcher to host: a console line
//   0x18 CHEAT_RESULT [kind][u32 id][u8 status][UTF-8 text]  host to that peer: what became of it
//   0x19 INFO        [kind][u8 info version][u8 platform][ASCII patch version]   once per session and
//                                              peer: what the network overlay shows (docs/port/network-overlay.md)
// HELLO, ROLE, ROLE_REPLY, WATCH, WATCHING, INFO and the three cheat frames are session control: a
// receiver handles them on arrival, even before the game owns the connection.
// Unknown kinds are ignored, so later versions can add frames. A build without the cheat frames
// ignores CHEATS; a joiner sends CHEAT only to a host that sent CHEATS (docs/port/debug-console.md, "Online").
// INFO the same way: the host sends it after its HELLO, a joiner answers only a host that sent
// one (an older host would count an unknown frame from its watcher as a framing error). HELLO
// may come again during a session, with a changed name (docs/port/player-names.md).
// Pieces of one packet are never
// interleaved with other frames: a sender emits them back to back, and the relay keeps the
// order of one sender's frames.

using System;
using System.Collections.Generic;
using System.Text;

namespace K2C.Mod.Net
{
    public static class Framing
    {
        public const byte KindData = 0x01;
        public const byte KindFragFirst = 0x02;
        public const byte KindFragMore = 0x03;
        public const byte KindHello = 0x10;
        public const byte KindSample = 0x11;
        public const byte KindRole = 0x12;
        public const byte KindRoleReply = 0x13;
        public const byte KindWatch = 0x14;
        public const byte KindWatching = 0x15;
        public const byte KindCheats = 0x16;
        public const byte KindCheat = 0x17;
        public const byte KindCheatResult = 0x18;
        public const byte KindInfo = 0x19;

        /// <summary>The INFO layout this build writes; a reader takes any version and the fields it knows.</summary>
        public const byte InfoVersion = 1;
        public const byte PlatformUnknown = 0, PlatformAndroid = 1, PlatformBrowser = 2, PlatformDesktop = 3;

        public const byte CheatAllowed = 1, CheatInfiniteMoney = 2, CheatInvulnerable = 4, CheatMarked = 8;
        /// <summary>A console line on the wire, at most (UTF-8 bytes; a longer CHEAT frame is refused).</summary>
        public const int MaxCheatLineBytes = 200;
        /// <summary>A result text on the wire, at most (UTF-8 bytes; longer ones are cut).</summary>
        public const int MaxCheatTextBytes = 1024;

        public const byte RolePlay = 1, RoleWatch = 2;
        public const byte AnswerPlayer = 1, AnswerWatcher = 2, AnswerOfferWatch = 3, AnswerFull = 4;
        public const byte WatchStart = 1, WatchEnd = 2;
        public const byte EndNone = 0, EndPlayerLeft = 1, EndLandChanged = 2, EndHostStopped = 3, EndFailed = 4;
        public const byte WatchingPlaying = 1;

        /// <summary>
        /// Refuse to send or reassemble a larger packet. The game's largest message is a world-sync
        /// chunk of 512000 bytes (its own Steam transport cannot write a bigger packet), and a
        /// connection packs one such message per packet; this leaves twice that.
        /// </summary>
        public const int MaxPacket = 1024 * 1024;

        /// <summary>
        /// Splits one game packet into relay payloads of at most <paramref name="maxPayload"/>
        /// bytes each (the relay's limit, peer-id byte excluded).
        /// </summary>
        public static List<byte[]> Split(byte[] packet, int offset, int count, int maxPayload = RelayProtocol.MaxPayload)
        {
            if (maxPayload < 16) throw new ArgumentOutOfRangeException(nameof(maxPayload));
            if (count < 0 || offset < 0 || offset + count > packet.Length) throw new ArgumentOutOfRangeException(nameof(count));
            if (count > MaxPacket) throw new ArgumentException("packet larger than " + MaxPacket + " bytes");
            var frames = new List<byte[]>();
            if (1 + count <= maxPayload)
            {
                var whole = new byte[1 + count];
                whole[0] = KindData;
                Buffer.BlockCopy(packet, offset, whole, 1, count);
                frames.Add(whole);
                return frames;
            }
            var firstData = maxPayload - 5;
            var first = new byte[maxPayload];
            first[0] = KindFragFirst;
            WriteU32(first, 1, (uint)count);
            Buffer.BlockCopy(packet, offset, first, 5, firstData);
            frames.Add(first);
            var position = firstData;
            while (position < count)
            {
                var take = Math.Min(maxPayload - 1, count - position);
                var more = new byte[1 + take];
                more[0] = KindFragMore;
                Buffer.BlockCopy(packet, offset + position, more, 1, take);
                frames.Add(more);
                position += take;
            }
            return frames;
        }

        public static byte[] Hello(int modNetVersion, string name)
        {
            var bytes = Encoding.UTF8.GetBytes(name ?? "");
            var length = Math.Min(bytes.Length, MaxNameBytes);
            var frame = new byte[2 + length];
            frame[0] = KindHello;
            frame[1] = (byte)modNetVersion;
            Buffer.BlockCopy(bytes, 0, frame, 2, length);
            return frame;
        }

        public static bool ReadHello(byte[] frame, int offset, int count, out int modNetVersion, out string name)
        {
            modNetVersion = 0;
            name = null;
            if (count < 2 || frame[offset] != KindHello) return false;
            modNetVersion = frame[offset + 1];
            // The same rule as a typed name (PlayerNames.Clean): markup, control characters, at most
            // 16 visible characters; an empty name is "Player".
            name = PlayerNames.Clean(Encoding.UTF8.GetString(frame, offset + 2, Math.Min(count - 2, MaxNameBytes)));
            return true;
        }

        /// <summary>A player name is at most this many UTF-8 bytes on the wire (longer ones are cut).</summary>
        public const int MaxNameBytes = 64;

        /// <summary>
        /// A received name as it may be shown and logged: no control or invisible formatting
        /// characters (line breaks, direction overrides), no rich-text tags (the game's text
        /// fields interpret &lt;...&gt;), no broken character from the byte cut, trimmed.
        /// </summary>
        public static string CleanName(string name)
        {
            if (string.IsNullOrEmpty(name)) return "";
            var builder = new StringBuilder(name.Length);
            foreach (var c in name)
            {
                if (char.IsControl(c) || c == '<' || c == '>' || c == '�') continue;
                if (char.GetUnicodeCategory(c) == System.Globalization.UnicodeCategory.Format) continue; // e.g. U+202E
                builder.Append(c);
            }
            return builder.ToString().Trim();
        }

        /// <summary>Session-control frames, handled on arrival (see the table at the top).</summary>
        public static bool IsControl(byte kind) => kind == KindHello || (kind >= KindRole && kind <= KindInfo);

        /// <summary>An INFO frame: this build's platform and patch version (cleaned, at most RelayProtocol.MaxTag letters).</summary>
        public static byte[] Info(byte platform, string patch)
        {
            var tag = RelayProtocol.CleanTag(patch) ?? "unknown";
            var bytes = Encoding.ASCII.GetBytes(tag);
            var frame = new byte[3 + bytes.Length];
            frame[0] = KindInfo;
            frame[1] = InfoVersion;
            frame[2] = platform;
            Buffer.BlockCopy(bytes, 0, frame, 3, bytes.Length);
            return frame;
        }

        /// <summary>
        /// Reads an INFO frame. The patch version comes back only when it has the shape of one
        /// (<see cref="PatchShape"/>), else null; a platform this build does not know reads as
        /// <see cref="PlatformUnknown"/>. False for a frame too short to be one.
        /// </summary>
        public static bool ReadInfo(byte[] frame, int offset, int count, out byte platform, out string patch)
        {
            platform = PlatformUnknown;
            patch = null;
            if (count < 3 || frame[offset] != KindInfo) return false;
            platform = frame[offset + 2] <= PlatformDesktop ? frame[offset + 2] : PlatformUnknown;
            var length = Math.Min(count - 3, RelayProtocol.MaxTag);
            var text = new StringBuilder(length);
            for (var i = 0; i < length; i++)
            {
                var b = frame[offset + 3 + i];
                if (b < 0x21 || b > 0x7E) return true; // not printable ASCII: no version
                text.Append((char)b);
            }
            patch = PatchShape(text.ToString());
            return true;
        }

        /// <summary>
        /// A patch version as it may be shown: "0.1.0", "v1.2", "0.1.1-dev": one to three numbers of
        /// at most five digits joined by dots, an optional leading v and an optional suffix of
        /// letters, digits and dashes after a dash. Anything else (four dotted numbers could be an
        /// address) gives null.
        /// </summary>
        public static string PatchShape(string text)
        {
            if (string.IsNullOrEmpty(text) || text.Length > RelayProtocol.MaxTag) return null;
            var i = 0;
            if (text[0] == 'v' || text[0] == 'V') i = 1;
            var numbers = 0;
            while (true)
            {
                var start = i;
                while (i < text.Length && text[i] >= '0' && text[i] <= '9') i++;
                if (i == start || i - start > 5) return null;
                numbers++;
                if (i < text.Length && text[i] == '.' && numbers < 3)
                {
                    i++;
                    continue;
                }
                break;
            }
            if (i == text.Length) return text;
            if (text[i] != '-' || i + 1 >= text.Length || text.Length - i - 1 > 16) return null;
            for (var j = i + 1; j < text.Length; j++)
            {
                var c = text[j];
                if (!(c >= '0' && c <= '9' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c == '-')) return null;
            }
            return text;
        }

        /// <summary>The cheat frames (CHEATS, CHEAT, CHEAT_RESULT).</summary>
        public static bool IsCheat(byte kind) => kind >= KindCheats && kind <= KindCheatResult;

        public static byte[] CheatRequest(uint id, string line)
        {
            var bytes = Encoding.UTF8.GetBytes(line ?? "");
            if (bytes.Length > MaxCheatLineBytes) throw new ArgumentException("console line longer than " + MaxCheatLineBytes + " bytes");
            var frame = new byte[5 + bytes.Length];
            frame[0] = KindCheat;
            WriteU32(frame, 1, id);
            Buffer.BlockCopy(bytes, 0, frame, 5, bytes.Length);
            return frame;
        }

        /// <summary>False for a frame that is not a CHEAT frame, or whose line is too long.</summary>
        public static bool ReadCheatRequest(byte[] frame, int offset, int count, out uint id, out string line)
        {
            id = 0;
            line = null;
            if (count < 5 || frame[offset] != KindCheat || count - 5 > MaxCheatLineBytes) return false;
            id = ReadU32(frame, offset + 1);
            line = Encoding.UTF8.GetString(frame, offset + 5, count - 5);
            return true;
        }

        public static byte[] CheatResult(uint id, byte status, string text)
        {
            var bytes = Encoding.UTF8.GetBytes(text ?? "");
            var length = Math.Min(bytes.Length, MaxCheatTextBytes);
            var frame = new byte[6 + length];
            frame[0] = KindCheatResult;
            WriteU32(frame, 1, id);
            frame[5] = status;
            Buffer.BlockCopy(bytes, 0, frame, 6, length);
            return frame;
        }

        /// <summary>Reads a CHEAT_RESULT frame; the text comes back cleaned (<see cref="CleanText"/>).</summary>
        public static bool ReadCheatResult(byte[] frame, int offset, int count, out uint id, out byte status, out string text)
        {
            id = 0;
            status = 0;
            text = null;
            if (count < 6 || frame[offset] != KindCheatResult) return false;
            id = ReadU32(frame, offset + 1);
            status = frame[offset + 5];
            text = CleanText(Encoding.UTF8.GetString(frame, offset + 6, Math.Min(count - 6, MaxCheatTextBytes)));
            return true;
        }

        /// <summary>
        /// Received text as it may be shown in several lines: like <see cref="CleanName"/>, but line
        /// breaks stay.
        /// </summary>
        public static string CleanText(string text)
        {
            if (string.IsNullOrEmpty(text)) return "";
            var lines = text.Replace("\r\n", "\n").Split('\n');
            for (var i = 0; i < lines.Length; i++) lines[i] = CleanName(lines[i]);
            return string.Join("\n", lines).Trim();
        }

        /// <summary>A two- or three-byte control frame: [kind][a] or [kind][a][b].</summary>
        public static byte[] Small(byte kind, byte a) => new[] { kind, a };

        public static byte[] Small(byte kind, byte a, byte b) => new[] { kind, a, b };

        /// <summary>Reads a frame written by <see cref="Small(byte, byte)"/>; a missing second byte reads as 0.</summary>
        public static bool ReadSmall(byte[] frame, int offset, int count, byte kind, out byte a, out byte b)
        {
            a = b = 0;
            if (count < 2 || frame[offset] != kind) return false;
            a = frame[offset + 1];
            if (count >= 3) b = frame[offset + 2];
            return true;
        }

        /// <summary>The error a join gets for a WATCH end reason.</summary>
        public static string EndError(byte why)
        {
            switch (why)
            {
                case EndPlayerLeft: return "player_left";
                case EndLandChanged: return "land_changed";
                case EndHostStopped: return "host_left";
                case EndNone: return null;
                default: return "watch_failed";
            }
        }

        public struct SampleKey
        {
            public uint Seq;
            public int Day;
            public bool Night;
            public float HostTime;
            /// <summary>
            /// How many pool spawns and despawns (game messages 111/112) of the playing client the
            /// host game had handled at this marker. Lets the client leave out the ones still on
            /// their way (StateHash). Absent in frames of older builds.
            /// </summary>
            public uint PeerPoolOps;
            public bool HasPeerPoolOps;
        }

        public const int SampleSize = 14, SampleSizeWithPoolOps = 18;

        public static byte[] Sample(SampleKey key)
        {
            var frame = new byte[key.HasPeerPoolOps ? SampleSizeWithPoolOps : SampleSize];
            frame[0] = KindSample;
            WriteU32(frame, 1, key.Seq);
            WriteU32(frame, 5, unchecked((uint)key.Day));
            frame[9] = (byte)(key.Night ? 1 : 0);
            WriteU32(frame, 10, unchecked((uint)BitConverter.ToInt32(BitConverter.GetBytes(key.HostTime), 0)));
            if (key.HasPeerPoolOps) WriteU32(frame, 14, key.PeerPoolOps); // older readers ignore it
            return frame;
        }

        public static bool ReadSample(byte[] frame, int offset, int count, out SampleKey key)
        {
            key = default;
            if (count < SampleSize || frame[offset] != KindSample) return false;
            key.Seq = ReadU32(frame, offset + 1);
            key.Day = unchecked((int)ReadU32(frame, offset + 5));
            key.Night = frame[offset + 9] != 0;
            key.HostTime = BitConverter.ToSingle(BitConverter.GetBytes(unchecked((int)ReadU32(frame, offset + 10))), 0);
            if (count >= SampleSizeWithPoolOps)
            {
                key.PeerPoolOps = ReadU32(frame, offset + 14);
                key.HasPeerPoolOps = true;
            }
            return true;
        }

        internal static void WriteU32(byte[] buffer, int offset, uint value)
        {
            buffer[offset] = (byte)value;
            buffer[offset + 1] = (byte)(value >> 8);
            buffer[offset + 2] = (byte)(value >> 16);
            buffer[offset + 3] = (byte)(value >> 24);
        }

        internal static uint ReadU32(byte[] buffer, int offset) =>
            (uint)(buffer[offset] | buffer[offset + 1] << 8 | buffer[offset + 2] << 16 | buffer[offset + 3] << 24);
    }

    /// <summary>
    /// Puts DATA / FRAG_FIRST / FRAG_MORE payloads from one sender back together. Feed every
    /// payload in arrival order; <see cref="Feed"/> returns true with a complete packet.
    /// </summary>
    public sealed class Reassembler
    {
        /// <summary>Bytes reserved when a fragmented packet starts; the buffer grows as pieces arrive.</summary>
        public const int InitialBuffer = 64 * 1024;

        private byte[] _buffer;
        private int _total;
        private int _have;

        /// <summary>Framing violations seen so far (the caller decides when to give up on the sender).</summary>
        public int Errors { get; private set; }

        /// <summary>True while a fragmented packet is partly received.</summary>
        public bool Pending => _buffer != null;

        public void Reset()
        {
            _buffer = null;
            _total = _have = 0;
        }

        /// <summary>
        /// Consumes one payload. Returns true when <paramref name="packet"/> (first
        /// <paramref name="length"/> bytes, starting at <paramref name="packetOffset"/>) holds a
        /// complete game packet. Throws <see cref="FormatException"/> on a framing violation; the
        /// reassembler is reset in that case.
        /// </summary>
        public bool Feed(byte[] payload, int offset, int count, out byte[] packet, out int packetOffset, out int length)
        {
            try
            {
                return FeedOne(payload, offset, count, out packet, out packetOffset, out length);
            }
            catch (FormatException)
            {
                Errors++;
                throw;
            }
        }

        private bool FeedOne(byte[] payload, int offset, int count, out byte[] packet, out int packetOffset, out int length)
        {
            packet = null;
            packetOffset = length = 0;
            if (count < 1) throw new FormatException("empty payload");
            switch (payload[offset])
            {
                case Framing.KindData:
                    if (_buffer != null)
                    {
                        Reset();
                        throw new FormatException("whole packet inside a fragmented one");
                    }
                    packet = payload;
                    packetOffset = offset + 1;
                    length = count - 1;
                    return true;
                case Framing.KindFragFirst:
                {
                    if (_buffer != null)
                    {
                        Reset();
                        throw new FormatException("new fragmented packet before the previous one ended");
                    }
                    if (count < 5) throw new FormatException("short first fragment");
                    var total = (long)Framing.ReadU32(payload, offset + 1);
                    if (total <= count - 5 || total > Framing.MaxPacket) throw new FormatException("bad fragmented length " + total);
                    _total = (int)total;
                    // Not the announced size at once: a sender could announce the maximum in every
                    // first piece and never follow up.
                    _buffer = new byte[Math.Min(_total, Math.Max(InitialBuffer, count - 5))];
                    _have = count - 5;
                    Buffer.BlockCopy(payload, offset + 5, _buffer, 0, _have);
                    return false;
                }
                case Framing.KindFragMore:
                {
                    if (_buffer == null) throw new FormatException("continuation without a first fragment");
                    var take = count - 1;
                    if (_have + take > _total)
                    {
                        Reset();
                        throw new FormatException("fragments exceed the announced length");
                    }
                    if (_have + take > _buffer.Length)
                    {
                        var grown = new byte[(int)Math.Min(_total, Math.Max((long)_have + take, (long)_buffer.Length * 2))];
                        Buffer.BlockCopy(_buffer, 0, grown, 0, _have);
                        _buffer = grown;
                    }
                    Buffer.BlockCopy(payload, offset + 1, _buffer, _have, take);
                    _have += take;
                    if (_have < _total) return false;
                    packet = _buffer;
                    length = _total;
                    _buffer = null;
                    _total = _have = 0;
                    return true;
                }
                default:
                    throw new FormatException("not a data frame: kind " + payload[offset]);
            }
        }
    }
}
