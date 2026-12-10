// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Pure helpers for relay protocol v1 (services/relay/PROTOCOL.md): join codes, error identifiers and the
// small JSON control frames. No Unity or game types here, so the file also compiles into the
// stand-alone tests under tests/unit/net.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace K2C.Mod.Net
{
    public static class RelayProtocol
    {
        public const int Proto = 1;
        public const string App = "k2c";
        /// <summary>Largest payload of one binary frame (after the peer-id byte), relay default.</summary>
        public const int MaxPayload = 65536;
        public const int MaxTextFrame = 4096;
        /// <summary>
        /// What a code is made of (services/relay/PROTOCOL.md, section 5): no two of these look alike.
        /// 0/O and 1/I/L are not used at all; of 8/B, 5/S, 2/Z and 6/G only the digit is.
        /// </summary>
        public const string CodeAlphabet = "23456789ACDEFHJKMNPQRTVWXY";
        public const int CodeLength = 6;

        /// <summary>
        /// The relay's normalisation: letters upper-cased, spaces, tabs and '-' removed, and the
        /// letters B, S, Z and G (never in a code) read as the digits they are mistaken for.
        /// </summary>
        public static string NormalizeCode(string code)
        {
            if (code == null) return "";
            var builder = new StringBuilder(code.Length);
            foreach (var c in code)
            {
                if (c == ' ' || c == '\t' || c == '-') continue;
                var upper = c >= 'a' && c <= 'z' ? (char)(c - 32) : c;
                switch (upper)
                {
                    case 'B': upper = '8'; break;
                    case 'S': upper = '5'; break;
                    case 'Z': upper = '2'; break;
                    case 'G': upper = '6'; break;
                }
                builder.Append(upper);
            }
            return builder.ToString();
        }

        /// <summary>True when a normalised code has the right length and alphabet.</summary>
        public static bool IsWellFormedCode(string normalized)
        {
            if (normalized == null || normalized.Length != CodeLength) return false;
            foreach (var c in normalized)
                if (CodeAlphabet.IndexOf(c) < 0) return false;
            return true;
        }

        /// <summary>A code as shown to players: "K7M-P3Q".</summary>
        public static string DisplayCode(string code)
        {
            var normalized = NormalizeCode(code);
            return normalized.Length == CodeLength ? normalized.Substring(0, 3) + "-" + normalized.Substring(3) : normalized;
        }

        /// <summary>
        /// The compatibility tag sent as <c>net</c>: game version, the game's network protocol
        /// version and the mod's network version. Printable ASCII, at most 32 characters.
        /// </summary>
        public static string NetTag(string gameVersion, int gameProtocol, int modNetVersion)
        {
            var builder = new StringBuilder();
            foreach (var c in gameVersion ?? "")
                if (c >= 0x21 && c <= 0x7E && c != '/') builder.Append(c);
            var version = builder.Length > 0 ? builder.ToString() : "unknown";
            var tag = version + "/p" + gameProtocol.ToString(CultureInfo.InvariantCulture) + "/m" +
                      modNetVersion.ToString(CultureInfo.InvariantCulture);
            return tag.Length <= 32 ? tag : tag.Substring(tag.Length - 32);
        }

        // ---- error identifiers ---------------------------------------------------------------

        /// <summary>Stable short identifiers for everything that can end or refuse a session.</summary>
        public static class Errors
        {
            public const string RoomNotFound = "room_not_found";
            public const string RoomFull = "room_full";
            public const string NetMismatch = "net_mismatch";
            public const string AppMismatch = "app_mismatch";
            public const string RateLimited = "rate_limited";
            public const string ServerFull = "server_full";
            public const string ServerBusy = "server_busy";
            public const string BadRequest = "bad_request";
            public const string UnsupportedProto = "unsupported_proto";
            public const string PayloadTooLarge = "payload_too_large";
            public const string Kicked = "kicked";
            public const string Unreachable = "unreachable";
            public const string Forbidden = "forbidden";
            public const string Timeout = "timeout";
            public const string HostLeft = "host_left";
            public const string IdleTimeout = "idle_timeout";
            public const string Shutdown = "shutdown";
            public const string ConnectionLost = "connection_lost";
            public const string BadUrl = "bad_url";
            public const string Protocol = "protocol_error";
            /// <summary>A closed server: the handshake carried no key or a wrong one (PROTOCOL.md, "Closed servers").</summary>
            public const string KeyRequired = "key_required";
        }

        /// <summary>Maps a relay <c>error</c> code (section 3.3) to our identifier.</summary>
        public static string MapRelayError(string code)
        {
            switch (code)
            {
                case Errors.RoomNotFound:
                case Errors.RoomFull:
                case Errors.NetMismatch:
                case Errors.AppMismatch:
                case Errors.RateLimited:
                case Errors.ServerFull:
                case Errors.BadRequest:
                case Errors.UnsupportedProto:
                case Errors.PayloadTooLarge:
                case Errors.Kicked:
                case Errors.KeyRequired:
                    return code;
                default:
                    return Errors.Protocol;
            }
        }

        /// <summary>Maps a <c>room_closed</c> reason (section 6.5).</summary>
        public static string MapRoomClosed(string reason)
        {
            switch (reason)
            {
                case "host_left": return Errors.HostLeft;
                case "idle_timeout": return Errors.IdleTimeout;
                case "shutdown": return Errors.Shutdown;
                default: return Errors.ConnectionLost;
            }
        }

        /// <summary>Maps a WebSocket close (code and reason string) when no JSON told us more.</summary>
        public static string MapClose(int code, string reason)
        {
            if (code == 4000 && !string.IsNullOrEmpty(reason)) return MapRelayError(reason);
            if (code == 4001) return MapRoomClosed(reason);
            if (code == 1009) return Errors.PayloadTooLarge;
            if (code == 1001) return Errors.Shutdown;
            return Errors.ConnectionLost;
        }

        /// <summary>Maps the HTTP status of a refused upgrade (section 2.1); 0 when unknown.</summary>
        public static string MapHttpStatus(int status)
        {
            switch (status)
            {
                case 429: return Errors.RateLimited;
                case 503: return Errors.ServerBusy;
                case 403:
                case 401: return Errors.Forbidden;
                default: return Errors.Unreachable;
            }
        }

        /// <summary>Finds an HTTP status such as '429' in a connect exception message; 0 if none.</summary>
        public static int FindHttpStatus(string message)
        {
            if (string.IsNullOrEmpty(message)) return 0;
            foreach (var status in new[] { 429, 503, 403, 401, 404, 400, 502 })
                if (message.Contains("'" + status + "'") || message.Contains(" " + status + " ") || message.EndsWith(" " + status))
                    return status;
            return 0;
        }

        // ---- control frames -------------------------------------------------------------------

        /// <summary>
        /// The host's first frame. <paramref name="patch"/> (the patch version, shown to a joiner
        /// who is refused for its version) and <paramref name="key"/> (a closed server's key) are
        /// optional members that older relays ignore; null or empty leaves each out.
        /// </summary>
        public static string HostFrame(string net, int maxPeers, string patch = null, string key = null) =>
            "{\"op\":\"host\",\"proto\":" + Proto + ",\"app\":" + Quote(App) + ",\"net\":" + Quote(net) +
            ",\"max_peers\":" + maxPeers + Optional(patch, key) + "}";

        /// <summary>The joiner's first frame; <paramref name="patch"/> and <paramref name="key"/> as in <see cref="HostFrame"/>.</summary>
        public static string JoinFrame(string net, string code, string patch = null, string key = null) =>
            "{\"op\":\"join\",\"proto\":" + Proto + ",\"app\":" + Quote(App) + ",\"net\":" + Quote(net) +
            ",\"code\":" + Quote(code) + Optional(patch, key) + "}";

        private static string Optional(string patch, string key)
        {
            var clean = string.IsNullOrEmpty(patch) ? null : CleanTag(patch);
            return (clean != null ? ",\"patch\":" + Quote(clean) : "") +
                   (string.IsNullOrEmpty(key) ? "" : ",\"key\":" + Quote(key));
        }

        /// <summary>Longest version text carried in a control frame (net tag, patch version).</summary>
        public const int MaxTag = 32;

        /// <summary>
        /// A version text as it may travel in a control frame: printable ASCII without blanks,
        /// at most <see cref="MaxTag"/> characters; other characters are dropped, and null comes
        /// back when nothing is left.
        /// </summary>
        public static string CleanTag(string value)
        {
            if (string.IsNullOrEmpty(value)) return null;
            var builder = new StringBuilder();
            foreach (var c in value)
                if (c >= 0x21 && c <= 0x7E && c != '"' && c != '\\' && builder.Length < MaxTag) builder.Append(c);
            return builder.Length > 0 ? builder.ToString() : null;
        }

        /// <summary>
        /// A version text read from a frame of the relay (<c>host_net</c>, <c>host_patch</c>,
        /// <c>net</c>, <c>patch</c>): the member when it is a string that <see cref="CleanTag"/>
        /// leaves unchanged, else null. What comes from the network is shown to the player, so
        /// anything odd counts as absent.
        /// </summary>
        public static string GetTag(Dictionary<string, object> obj, string key)
        {
            var value = GetString(obj, key);
            return value != null && value == CleanTag(value) ? value : null;
        }

        // ---- who has to update ----------------------------------------------------------------

        /// <summary>Why two builds do not play together, as far as their net tags tell.</summary>
        public enum Mismatch
        {
            /// <summary>The tags do not say (one is missing or not in the known form).</summary>
            Unknown,
            /// <summary>The game versions differ: both need the same game version.</summary>
            GameDiffers,
            /// <summary>The host's patch speaks an older protocol: the host has to update.</summary>
            HostOlder,
            /// <summary>The joiner's patch speaks an older protocol: the joiner has to update.</summary>
            JoinerOlder,
        }

        /// <summary>The parts of a net tag "<game>/p<n>/m<n>"; false when <paramref name="tag"/> is not one.</summary>
        public static bool TryParseNetTag(string tag, out string game, out int gameProtocol, out int modProtocol)
        {
            game = null;
            gameProtocol = modProtocol = 0;
            if (string.IsNullOrEmpty(tag)) return false;
            var parts = tag.Split('/');
            if (parts.Length != 3 || parts[0].Length == 0 || parts[1].Length < 2 || parts[2].Length < 2 ||
                parts[1][0] != 'p' || parts[2][0] != 'm')
                return false;
            if (!int.TryParse(parts[1].Substring(1), NumberStyles.None, CultureInfo.InvariantCulture, out gameProtocol) ||
                !int.TryParse(parts[2].Substring(1), NumberStyles.None, CultureInfo.InvariantCulture, out modProtocol))
                return false;
            game = parts[0];
            return true;
        }

        /// <summary>
        /// Which side has to change so that a joiner with <paramref name="joinerNet"/> can play
        /// with a host with <paramref name="hostNet"/>: first the game version (and the game's own
        /// network protocol, which follows it), then the patch's protocol number.
        /// </summary>
        public static Mismatch WhoUpdates(string joinerNet, string hostNet)
        {
            if (!TryParseNetTag(joinerNet, out var joinerGame, out var joinerGameProtocol, out var joinerMod) ||
                !TryParseNetTag(hostNet, out var hostGame, out var hostGameProtocol, out var hostMod))
                return Mismatch.Unknown;
            if (joinerGame != hostGame || joinerGameProtocol != hostGameProtocol) return Mismatch.GameDiffers;
            if (hostMod < joinerMod) return Mismatch.HostOlder;
            if (joinerMod < hostMod) return Mismatch.JoinerOlder;
            return Mismatch.Unknown;
        }

        /// <summary>The game version of a net tag, or null.</summary>
        public static string GameOf(string tag) => TryParseNetTag(tag, out var game, out _, out _) ? game : null;

        /// <summary>
        /// A closed server's key from the address the player typed ("KEY@host"): the user part,
        /// unescaped; null when there is none. A "user:password" form gives the whole of it.
        /// </summary>
        public static string KeyOf(Uri relay)
        {
            if (relay == null || string.IsNullOrEmpty(relay.UserInfo)) return null;
            try
            {
                var key = Uri.UnescapeDataString(relay.UserInfo);
                return key.Length > 0 ? key : null;
            }
            catch (Exception)
            {
                return null;
            }
        }

        public static string PingFrame(long t) => "{\"op\":\"ping\",\"t\":" + t.ToString(CultureInfo.InvariantCulture) + "}";

        /// <summary>Host only: asks the relay to remove client <paramref name="peer"/> (section 6.4; older relays ignore it).</summary>
        public static string KickFrame(int peer) => "{\"op\":\"kick\",\"peer\":" + peer.ToString(CultureInfo.InvariantCulture) + "}";

        public static string LockFrame(bool locked) => "{\"op\":\"lock\",\"locked\":" + (locked ? "true" : "false") + "}";

        public static string Quote(string value)
        {
            var builder = new StringBuilder(value.Length + 2);
            builder.Append('"');
            foreach (var c in value)
            {
                if (c == '"') builder.Append("\\\"");
                else if (c == '\\') builder.Append("\\\\");
                else if (c < 0x20) builder.Append("\\u").Append(((int)c).ToString("x4"));
                else builder.Append(c);
            }
            builder.Append('"');
            return builder.ToString();
        }

        /// <summary>Deepest nesting of objects and arrays <see cref="ParseObject"/> accepts.</summary>
        public const int MaxJsonDepth = 16;

        /// <summary>
        /// Parses one flat JSON object as the relay sends them. Values become string, double,
        /// bool, null or List&lt;object&gt; (of the same); nested objects are skipped as null, except a
        /// top-level "ice" object (a Dictionary, read by <see cref="GetStun"/>).
        /// Returns null when the text is not a JSON object, is longer than a control frame may
        /// be, or nests deeper than <see cref="MaxJsonDepth"/> (the parser recurses, and the
        /// text comes from the network).
        /// </summary>
        public static Dictionary<string, object> ParseObject(string text)
        {
            if (text == null || text.Length > MaxTextFrame) return null;
            try
            {
                var index = 0;
                SkipSpace(text, ref index);
                if (index >= text.Length || text[index] != '{') return null;
                var value = ParseValue(text, ref index, 0) as Dictionary<string, object>;
                SkipSpace(text, ref index);
                return index == text.Length ? value : null;
            }
            catch (FormatException)
            {
                return null;
            }
            catch (IndexOutOfRangeException)
            {
                return null;
            }
            catch (ArgumentOutOfRangeException)
            {
                return null;
            }
            catch (OverflowException)
            {
                return null; // a number out of range (Mono's double.Parse throws)
            }
        }

        public static string GetString(Dictionary<string, object> obj, string key) =>
            obj != null && obj.TryGetValue(key, out var value) ? value as string : null;

        public static double GetNumber(Dictionary<string, object> obj, string key, double fallback) =>
            obj != null && obj.TryGetValue(key, out var value) && value is double number ? number : fallback;

        public static bool GetBool(Dictionary<string, object> obj, string key, bool fallback) =>
            obj != null && obj.TryGetValue(key, out var value) && value is bool flag ? flag : fallback;

        /// <summary>STUN servers a relay announces at most (services/relay/PROTOCOL.md 3.1).</summary>
        public const int MaxStun = 2;

        /// <summary>
        /// The deployment's STUN servers from <c>hosted</c>/<c>joined</c> (<c>"ice":{"stun":[...]}</c>),
        /// each checked as the relay checks it (<see cref="IsStunUrl"/>); the rest ignored. Null when none.
        /// </summary>
        public static string[] GetStun(Dictionary<string, object> obj)
        {
            if (obj == null || !obj.TryGetValue("ice", out var ice) || !(ice is Dictionary<string, object> iceObj)) return null;
            if (!iceObj.TryGetValue("stun", out var list) || !(list is List<object> items)) return null;
            var found = new List<string>();
            foreach (var item in items)
                if (item is string url && IsStunUrl(url) && found.Count < MaxStun) found.Add(url);
            return found.Count > 0 ? found.ToArray() : null;
        }

        /// <summary>"stun:" with a host name or an IPv4 address and an optional port 1-65535; nothing else.</summary>
        public static bool IsStunUrl(string url)
        {
            if (url == null || url.Length > 255 || !url.StartsWith("stun:", StringComparison.Ordinal)) return false;
            var rest = url.Substring(5);
            var colon = rest.IndexOf(':');
            var host = colon < 0 ? rest : rest.Substring(0, colon);
            if (colon >= 0)
            {
                var port = rest.Substring(colon + 1);
                if (port.Length == 0 || port.Length > 5 || port[0] == '0') return false;
                foreach (var c in port)
                    if (c < '0' || c > '9') return false;
                if (int.Parse(port, CultureInfo.InvariantCulture) > 65535) return false;
            }
            if (host.Length == 0 || host.Length > 253 || host[0] == '.' || host[host.Length - 1] == '.') return false;
            var digitsOnly = true;
            foreach (var label in host.Split('.'))
            {
                if (label.Length == 0 || label.Length > 63 || label[0] == '-' || label[label.Length - 1] == '-') return false;
                foreach (var c in label)
                {
                    if (!(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '-' || c == '_')) return false;
                    if (c < '0' || c > '9') digitsOnly = false;
                }
            }
            if (!digitsOnly) return true;
            // All digits and dots: an IPv4 address, written out in full.
            var parts = host.Split('.');
            if (parts.Length != 4) return false;
            foreach (var part in parts)
                if (part.Length > 3 || int.Parse(part, CultureInfo.InvariantCulture) > 255) return false;
            return true;
        }

        private static void SkipSpace(string text, ref int index)
        {
            while (index < text.Length && (text[index] == ' ' || text[index] == '\t' || text[index] == '\n' || text[index] == '\r'))
                index++;
        }

        private static object ParseValue(string text, ref int index, int depth)
        {
            SkipSpace(text, ref index);
            var c = text[index];
            if ((c == '{' || c == '[') && depth >= MaxJsonDepth) throw new FormatException("nested too deeply");
            if (c == '{')
            {
                var result = new Dictionary<string, object>();
                index++;
                SkipSpace(text, ref index);
                if (text[index] == '}')
                {
                    index++;
                    return result;
                }
                while (true)
                {
                    SkipSpace(text, ref index);
                    if (text[index] != '"') throw new FormatException("key expected");
                    var key = ParseString(text, ref index);
                    SkipSpace(text, ref index);
                    if (text[index] != ':') throw new FormatException("':' expected");
                    index++;
                    var value = ParseValue(text, ref index, depth + 1);
                    // Nested objects are dropped, except the top level's "ice" (hosted/joined, GetStun).
                    result[key] = value is Dictionary<string, object> && !(depth == 0 && key == "ice") ? null : value;
                    SkipSpace(text, ref index);
                    if (text[index] == ',')
                    {
                        index++;
                        continue;
                    }
                    if (text[index] == '}')
                    {
                        index++;
                        return result;
                    }
                    throw new FormatException("',' or '}' expected");
                }
            }
            if (c == '[')
            {
                var list = new List<object>();
                index++;
                SkipSpace(text, ref index);
                if (text[index] == ']')
                {
                    index++;
                    return list;
                }
                while (true)
                {
                    list.Add(ParseValue(text, ref index, depth + 1));
                    SkipSpace(text, ref index);
                    if (text[index] == ',')
                    {
                        index++;
                        continue;
                    }
                    if (text[index] == ']')
                    {
                        index++;
                        return list;
                    }
                    throw new FormatException("',' or ']' expected");
                }
            }
            if (c == '"') return ParseString(text, ref index);
            if (string.CompareOrdinal(text, index, "true", 0, 4) == 0)
            {
                index += 4;
                return true;
            }
            if (string.CompareOrdinal(text, index, "false", 0, 5) == 0)
            {
                index += 5;
                return false;
            }
            if (string.CompareOrdinal(text, index, "null", 0, 4) == 0)
            {
                index += 4;
                return null;
            }
            var start = index;
            while (index < text.Length && "+-0123456789.eE".IndexOf(text[index]) >= 0) index++;
            if (index == start) throw new FormatException("value expected");
            return double.Parse(text.Substring(start, index - start), NumberStyles.Float, CultureInfo.InvariantCulture);
        }

        private static string ParseString(string text, ref int index)
        {
            index++; // opening quote
            var builder = new StringBuilder();
            while (true)
            {
                var c = text[index++];
                if (c == '"') return builder.ToString();
                if (c != '\\')
                {
                    builder.Append(c);
                    continue;
                }
                var escape = text[index++];
                switch (escape)
                {
                    case '"': builder.Append('"'); break;
                    case '\\': builder.Append('\\'); break;
                    case '/': builder.Append('/'); break;
                    case 'b': builder.Append('\b'); break;
                    case 'f': builder.Append('\f'); break;
                    case 'n': builder.Append('\n'); break;
                    case 'r': builder.Append('\r'); break;
                    case 't': builder.Append('\t'); break;
                    case 'u':
                        builder.Append((char)int.Parse(text.Substring(index, 4), NumberStyles.HexNumber, CultureInfo.InvariantCulture));
                        index += 4;
                        break;
                    default: throw new FormatException("bad escape");
                }
            }
        }
    }
}
