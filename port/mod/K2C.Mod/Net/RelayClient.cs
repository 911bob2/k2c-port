// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// One WebSocket to the relay (services/relay/PROTOCOL.md, v1): what arrives is parsed and put, in
// order, into a queue the main thread drains; what is sent goes out in order. The socket itself
// is an IRelayTransport: on desktop and Android two background threads of
// ThreadedRelayTransport (one receiving, one sending) over ClientWebSocket; in a browser, which
// has one thread, PolledRelayTransport over the page's WebSocket, driven by Pump() once per frame.
// No Unity or game types: this file also compiles into the stand-alone tests under
// tests/unit/net, which drive it against a real relay and against a fake browser socket.

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Text;
using System.Threading;

namespace K2C.Mod.Net
{
    public sealed class RelayClient
    {
        public enum ItemKind
        {
            Hosted,
            Joined,
            PeerJoined,
            PeerLeft,
            RoomClosed,
            Locked,
            Error,
            /// <summary>Host: the relay turned a joiner away (<see cref="Item.Code"/> says why; <see cref="Item.PeerNet"/>, <see cref="Item.PeerPatch"/> are the joiner's).</summary>
            JoinRefused,
            Binary,
            /// <summary>The socket is gone (always the last item). <see cref="Item.Error"/> says why.</summary>
            Closed,
        }

        public sealed class Item
        {
            public ItemKind Kind;
            public int Peer = -1;
            public byte[] Data;
            public string Code;
            public string Error;
            public int MaxPeers;
            public int CloseCode;
            public string CloseReason;
            /// <summary>hosted/joined: the deployment's STUN servers for the direct path (checked), or null.</summary>
            public string[] Stun;
            /// <summary>
            /// The other side's net tag and patch version, when the relay tells: the host's on a
            /// joiner's net_mismatch error, the joiner's on the host's join_refused. Checked
            /// (RelayProtocol.GetTag); null from a relay that does not send them.
            /// </summary>
            public string PeerNet, PeerPatch;
        }

        /// <summary>One frame to send, or the request to close (handed to the transport in order).</summary>
        internal struct Outgoing
        {
            public byte[] Binary;
            public string Text;
            public bool Close;
        }

        public const int ConnectTimeoutMs = 15000;
        public const int PingIntervalMs = 2000;
        /// <summary>After a requested close, how long the relay may take to answer before the socket is dropped.</summary>
        public const int CloseTimeoutMs = 5000;
        /// <summary>
        /// Received game data waiting for the main thread, at most. Far above what a session
        /// queues (the world sync is paced by acknowledgements, the relay drops a receiver whose
        /// own queue passes 1 MiB), so only a stalled game or a flood reaches it.
        /// </summary>
        public const long MaxPendingBytes = 32L * 1024 * 1024;
        /// <summary>Largest binary message taken from the relay (the payload limit plus the peer byte, with slack).</summary>
        internal const int MaxBinaryMessage = RelayProtocol.MaxPayload + 64;

        private readonly Uri _uri;
        private readonly Action<string> _log;
        private readonly IRelayTransport _transport;
        private readonly ConcurrentQueue<Item> _inbox = new ConcurrentQueue<Item>();
        private readonly Stopwatch _clock = Stopwatch.StartNew();
        private bool _started;
        private volatile bool _open;
        private volatile bool _closed;
        private volatile bool _closeRequested;
        private string _firstFrame;
        // The address the socket connects to: _uri without its user part. A closed server's key
        // is written as "KEY@host"; it travels in the first frame (RelayProtocol.KeyOf), never
        // in the URL of the upgrade, where it would be HTTP basic credentials and end up in logs.
        private readonly Uri _connectUri;

        private long _bytesSent, _bytesReceived, _framesSent, _framesReceived, _pendingBytes;
        private long _lastRttTicks = -1;

        /// <summary>A client on background threads (desktop, Android).</summary>
        public RelayClient(string url, Action<string> log = null) : this(url, log, null) { }

        /// <summary>A client on <paramref name="transport"/>; null for the threaded one.</summary>
        internal RelayClient(string url, Action<string> log, IRelayTransport transport)
        {
            _uri = ParseUrl(url);
            _log = log ?? (_ => { });
            _transport = transport ?? new ThreadedRelayTransport();
            _connectUri = string.IsNullOrEmpty(_uri.UserInfo) ? _uri : new UriBuilder(_uri) { UserName = "", Password = "" }.Uri;
        }

        /// <summary>
        /// Accepts ws://, wss://, http(s):// (mapped to ws(s)://) and adds /v1/ws when no path is
        /// given. A bare host gets wss:// (encrypted); unencrypted ws:// only when written out.
        /// </summary>
        public static Uri ParseUrl(string url)
        {
            if (string.IsNullOrWhiteSpace(url)) throw new ArgumentException("no relay URL");
            var text = url.Trim();
            if (text.StartsWith("http://", StringComparison.OrdinalIgnoreCase)) text = "ws://" + text.Substring(7);
            else if (text.StartsWith("https://", StringComparison.OrdinalIgnoreCase)) text = "wss://" + text.Substring(8);
            else if (!text.StartsWith("ws://", StringComparison.OrdinalIgnoreCase) && !text.StartsWith("wss://", StringComparison.OrdinalIgnoreCase))
                text = "wss://" + text;
            var uri = new Uri(text);
            if (uri.AbsolutePath == "/" || uri.AbsolutePath.Length == 0)
                uri = new UriBuilder(uri) { Path = "/v1/ws" }.Uri;
            return uri;
        }

        /// <summary>A relay address fit for logs and reports: any user name and password removed.</summary>
        public static string SafeUrl(Uri uri)
        {
            if (uri == null) return "";
            if (string.IsNullOrEmpty(uri.UserInfo)) return uri.ToString();
            return new UriBuilder(uri) { UserName = "", Password = "" }.Uri.ToString();
        }

        /// <summary><see cref="SafeUrl(Uri)"/> of a typed address; "(invalid address)" when it does not parse.</summary>
        public static string SafeUrl(string url)
        {
            if (string.IsNullOrWhiteSpace(url)) return "";
            try
            {
                return SafeUrl(ParseUrl(url));
            }
            catch (Exception)
            {
                return "(invalid address)";
            }
        }

        /// <summary>The relay address without credentials.</summary>
        public string Url => SafeUrl(_uri);
        public bool Open => _open && !_closed;
        /// <summary>The key of a closed server from the address ("KEY@host"), for the first frame; null when none. Never logged.</summary>
        public string Key => RelayProtocol.KeyOf(_uri);
        public bool Closed => _closed;
        public long BytesSent => Interlocked.Read(ref _bytesSent);
        public long BytesReceived => Interlocked.Read(ref _bytesReceived);
        public long FramesSent => Interlocked.Read(ref _framesSent);
        public long FramesReceived => Interlocked.Read(ref _framesReceived);
        /// <summary>Last application-ping round trip to the relay in milliseconds, or -1.</summary>
        public double RttMs
        {
            get
            {
                var ticks = Interlocked.Read(ref _lastRttTicks);
                return ticks < 0 ? -1 : ticks * 1000.0 / Stopwatch.Frequency;
            }
        }

        /// <summary>Items waiting for the main thread.</summary>
        public int Pending => _inbox.Count;

        /// <summary>Connects and sends <paramref name="firstFrame"/> (a host or join object), all in the background.</summary>
        public void Start(string firstFrame)
        {
            if (_started) throw new InvalidOperationException("already started");
            _started = true;
            _firstFrame = firstFrame;
            _transport.Start(this);
        }

        /// <summary>
        /// Moves the socket on: a no-op for the threaded transport; for the polled one (browser)
        /// it takes what arrived, sends what is queued and the pings, and applies the deadlines.
        /// Main thread, once per frame (<see cref="PumpAll"/> does it for every live client).
        /// </summary>
        public void Pump() => _transport.Pump();

        /// <summary>Pumps every client on a polled transport that has not finished, closing ones included.</summary>
        public static void PumpAll() => PolledRelayTransport.PumpAll();

        public bool TryDequeue(out Item item)
        {
            if (!_inbox.TryDequeue(out item)) return false;
            if (item.Kind == ItemKind.Binary && item.Data != null) Interlocked.Add(ref _pendingBytes, -item.Data.Length);
            return true;
        }

        /// <summary>Binary payload bytes received and not yet taken by <see cref="TryDequeue"/>.</summary>
        public long PendingBytes => Interlocked.Read(ref _pendingBytes);

        /// <summary>A breach of the relay protocol by the other end; the connection is closed.</summary>
        internal sealed class ProtocolViolation : Exception
        {
            public ProtocolViolation(string message) : base(message) { }
        }

        public bool TryPeek(out Item item) => _inbox.TryPeek(out item);

        /// <summary>Queues a binary frame <c>[dst][payload]</c>. Thread-safe; never blocks.</summary>
        public void SendBinary(int destination, byte[] payload) => SendBinary(destination, payload, 0, payload.Length);

        public void SendBinary(int destination, byte[] payload, int offset, int count)
        {
            if (_closed || _closeRequested) return;
            if (count > RelayProtocol.MaxPayload) throw new ArgumentException("payload larger than the relay accepts: " + count);
            var frame = new byte[count + 1];
            frame[0] = (byte)destination;
            Buffer.BlockCopy(payload, offset, frame, 1, count);
            _transport.Enqueue(new Outgoing { Binary = frame });
        }

        /// <summary>
        /// Host: asks the relay to remove client <paramref name="peer"/> from the room. A relay that
        /// knows the op answers "kicked" (counted in <see cref="KicksConfirmed"/>) and then
        /// "peer_left"; an older one ignores it and the member stays.
        /// </summary>
        public void Kick(int peer)
        {
            if (peer <= 0 || peer > 255) return;
            SendText(RelayProtocol.KickFrame(peer));
        }

        /// <summary>Kicks the relay confirmed.</summary>
        public int KicksConfirmed => Volatile.Read(ref _kicksConfirmed);

        private int _kicksConfirmed;

        public void SendText(string text)
        {
            if (_closed || _closeRequested) return;
            _transport.Enqueue(new Outgoing { Text = text });
        }

        /// <summary>Starts a normal close (1000). The Closed item follows once the socket is gone.</summary>
        public void Close()
        {
            if (_closed || _closeRequested) return;
            _closeRequested = true;
            _transport.Enqueue(new Outgoing { Close = true });
            _transport.Close();
        }

        // ---- for the transports ---------------------------------------------------------------

        /// <summary>The address to open the socket at: without the key (see <see cref="Key"/>).</summary>
        internal Uri Uri => _connectUri;
        internal void Log(string message) => _log(message);
        internal bool CloseRequested => _closeRequested;
        internal bool IsOpenFlag => _open;

        /// <summary>The socket is open: the first frame goes out before anything else.</summary>
        internal void MarkOpen()
        {
            _open = true;
            SendText(_firstFrame);
        }

        /// <summary>A whole text message arrived.</summary>
        internal void ReceivedText(byte[] message, int length)
        {
            Interlocked.Add(ref _bytesReceived, length);
            Interlocked.Increment(ref _framesReceived);
            OnText(Encoding.UTF8.GetString(message, 0, length));
        }

        /// <summary>A whole binary message <c>[src][payload]</c> arrived. Throws <see cref="ProtocolViolation"/> past the backlog limit.</summary>
        internal void ReceivedBinary(byte[] message, int length)
        {
            Interlocked.Add(ref _bytesReceived, length);
            Interlocked.Increment(ref _framesReceived);
            if (length < 1) return;
            // The main thread is not keeping up (or a peer floods us): stop reading rather than
            // queue without end. The relay's own slow-consumer limit is smaller, so in practice
            // it drops us first.
            if (Interlocked.Add(ref _pendingBytes, length - 1) > MaxPendingBytes)
            {
                Interlocked.Add(ref _pendingBytes, -(length - 1)); // not queued
                throw new ProtocolViolation("more than " + MaxPendingBytes + " bytes received and not yet handled");
            }
            var data = new byte[length - 1];
            Buffer.BlockCopy(message, 1, data, 0, data.Length);
            _inbox.Enqueue(new Item { Kind = ItemKind.Binary, Peer = message[0], Data = data });
        }

        /// <summary>One frame of <paramref name="bytes"/> went out.</summary>
        internal void CountSent(int bytes)
        {
            Interlocked.Add(ref _bytesSent, bytes);
            Interlocked.Increment(ref _framesSent);
        }

        /// <summary>The application-level ping (its time is read back from the pong for the round trip).</summary>
        internal string NextPingFrame() => RelayProtocol.PingFrame(_clock.ElapsedMilliseconds);

        /// <summary>The socket is going away: <see cref="Open"/> turns false (the Closed item follows).</summary>
        internal void MarkDown() => _open = false;

        /// <summary>The socket is gone: the Closed item, always the last one.</summary>
        internal void MarkClosed(string error, int closeCode, string closeReason)
        {
            _open = false;
            _closed = true;
            _inbox.Enqueue(new Item { Kind = ItemKind.Closed, Error = error, CloseCode = closeCode, CloseReason = closeReason });
        }

        private void OnText(string text)
        {
            var obj = RelayProtocol.ParseObject(text);
            var op = RelayProtocol.GetString(obj, "op");
            switch (op)
            {
                case "hosted":
                    _inbox.Enqueue(new Item
                    {
                        Kind = ItemKind.Hosted, Code = RelayProtocol.GetString(obj, "code"), Peer = 0,
                        MaxPeers = (int)RelayProtocol.GetNumber(obj, "max_peers", 0), Stun = RelayProtocol.GetStun(obj),
                    });
                    break;
                case "joined":
                    _inbox.Enqueue(new Item { Kind = ItemKind.Joined, Peer = (int)RelayProtocol.GetNumber(obj, "peer", -1), Stun = RelayProtocol.GetStun(obj) });
                    break;
                case "peer_joined":
                    _inbox.Enqueue(new Item { Kind = ItemKind.PeerJoined, Peer = (int)RelayProtocol.GetNumber(obj, "peer", -1) });
                    break;
                case "peer_left":
                    _inbox.Enqueue(new Item { Kind = ItemKind.PeerLeft, Peer = (int)RelayProtocol.GetNumber(obj, "peer", -1) });
                    break;
                case "room_closed":
                {
                    var reason = RelayProtocol.GetString(obj, "reason");
                    _inbox.Enqueue(new Item { Kind = ItemKind.RoomClosed, CloseReason = reason, Error = RelayProtocol.MapRoomClosed(reason) });
                    break;
                }
                case "kicked":
                    Interlocked.Increment(ref _kicksConfirmed);
                    _log("relay: removed peer " + (int)RelayProtocol.GetNumber(obj, "peer", -1) + " from the room");
                    break;
                case "locked":
                    _inbox.Enqueue(new Item { Kind = ItemKind.Locked, Code = RelayProtocol.GetBool(obj, "locked", false) ? "true" : "false" });
                    break;
                case "error":
                {
                    var code = RelayProtocol.GetString(obj, "code");
                    _log("relay: error " + code + ": " + RelayProtocol.GetString(obj, "message"));
                    _inbox.Enqueue(new Item
                    {
                        Kind = ItemKind.Error, Code = code, Error = RelayProtocol.MapRelayError(code),
                        PeerNet = RelayProtocol.GetTag(obj, "host_net"), PeerPatch = RelayProtocol.GetTag(obj, "host_patch"),
                    });
                    break;
                }
                case "join_refused":
                    // Host only, from relays that know it: a joiner was turned away for its version.
                    _inbox.Enqueue(new Item
                    {
                        Kind = ItemKind.JoinRefused, Code = RelayProtocol.GetString(obj, "code"),
                        PeerNet = RelayProtocol.GetTag(obj, "net"), PeerPatch = RelayProtocol.GetTag(obj, "patch"),
                    });
                    break;
                case "pong":
                {
                    var t = RelayProtocol.GetNumber(obj, "t", -1);
                    if (t >= 0)
                    {
                        var now = _clock.ElapsedTicks;
                        var sent = (long)(t * Stopwatch.Frequency / 1000.0);
                        Interlocked.Exchange(ref _lastRttTicks, Math.Max(0, now - sent));
                    }
                    break;
                }
                default:
                    break; // unknown ops are ignored (forward compatibility)
            }
        }

        internal static string Flatten(Exception error)
        {
            var builder = new StringBuilder();
            for (var current = error; current != null; current = current.InnerException)
            {
                if (builder.Length > 0) builder.Append(" <- ");
                builder.Append(current.GetType().Name).Append(": ").Append(current.Message);
            }
            return builder.ToString();
        }
    }

    /// <summary>
    /// The socket under a <see cref="RelayClient"/>. The client calls <see cref="Start"/> once,
    /// then <see cref="Enqueue"/> for every frame and for the close request (in order), and
    /// <see cref="Close"/> right after enqueuing the close. The transport reports back through the
    /// client's internal methods: MarkOpen, ReceivedText, ReceivedBinary, CountSent, MarkClosed.
    /// </summary>
    internal interface IRelayTransport
    {
        void Start(RelayClient client);
        /// <summary>Never blocks.</summary>
        void Enqueue(RelayClient.Outgoing item);
        /// <summary>A close was requested (already enqueued).</summary>
        void Close();
        /// <summary>Main thread, once per frame; nothing to do for a threaded transport.</summary>
        void Pump();
    }
}
