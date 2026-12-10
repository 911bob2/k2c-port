// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using K2C.Mod.Net.Direct;
using K2C.Mod.Net.Links;
using UnityEngine;

namespace K2C.Mod.Net
{
    /// <summary>
    /// The game's <c>INetworkConnection</c> on top of one relay WebSocket. Framing of game
    /// messages is the same as the game's message-oriented transport: a packet is a 16-bit
    /// message count followed by <c>[code][payload]</c> per message, serialized with the game's
    /// own writer when <see cref="Send"/> is called and sent when the router next polls. Packets
    /// larger than one relay frame are split and put back together transparently (see Framing).
    /// Everything here runs on Unity's main thread; only <see cref="RelayClient"/> touches the
    /// socket.
    /// On the host it also feeds a watching peer (<see cref="WatchFeed"/>): every message the game
    /// sends and every message of the playing client the game handled is offered to the feed. On a
    /// watcher, game messages other than the join, catch-up and heartbeat ones are withheld.
    /// </summary>
    public sealed class RelayConnection : INetworkConnection
    {
        private const int InitialBuffer = 64 * 1024;
        /// <summary>Framing violations from one peer before it is given up on.</summary>
        public const int MaxFramingErrors = 3;
        /// <summary>
        /// Game data held for a peer the game does not own yet (a player who has not said hello,
        /// or not yet been handed to the game), at most. Its join traffic is a few KiB.
        /// </summary>
        public const int MaxHeldBytes = 1024 * 1024;

        private readonly HashSet<int> _ignored = new HashSet<int>();
        private long _heldBytes;

        private readonly Dictionary<byte, INetworkConnection.NetworkMessageDelegate> _handlers =
            new Dictionary<byte, INetworkConnection.NetworkMessageDelegate>();
        private readonly RelayClient _client;
        private readonly Reassembler _reassembler = new Reassembler();
        private readonly List<RelayClient.Item> _held = new List<RelayClient.Item>();
        private readonly PacketBatch _out = new PacketBatch();
        private byte[] _in = new byte[InitialBuffer];
        private int _peer = -1;
        private int _pendingPeer = -1;
        private bool _disposed;

        /// <summary>Relay control items (everything but binary frames), in arrival order.</summary>
        internal Action<RelayClient.Item> OnControl;
        /// <summary>A HELLO frame: peer id, mod network version, player name.</summary>
        internal Action<int, int, string> OnHello;
        /// <summary>Another session-control frame (ROLE, ROLE_REPLY, WATCH, WATCHING, the cheat frames): peer id, frame.</summary>
        internal Action<int, byte[]> OnSessionFrame;
        /// <summary>A state-hash marker from the host, delivered between the game messages around it.</summary>
        internal Action<Framing.SampleKey> OnSample;
        /// <summary>The game disposed this connection.</summary>
        internal Action<RelayConnection> OnDisposed;
        /// <summary>
        /// A peer broke the rules (repeated framing errors, too much data held for it): peer id
        /// and what happened. Its frames are dropped from then on (<see cref="Ignore"/>).
        /// </summary>
        internal Action<int, string> OnPeerFault;
        /// <summary>Raise the client-connected event on the next poll (after the router took this connection).</summary>
        internal bool RaiseClientConnectOnPoll;
        /// <summary>Host: the watching peer's feed, or null.</summary>
        internal WatchFeed Feed;
        /// <summary>Watcher: send only what <see cref="WatchRules.WatcherMaySend"/> allows.</summary>
        internal bool WithholdGame;
        /// <summary>While set, <see cref="Send"/> adds to this batch instead (the host answering a watcher).</summary>
        internal PacketBatch Capture;
        /// <summary>
        /// The per-peer links every frame to and from a peer goes through (the relay, and a direct
        /// path when there is one). Null only in code that never set one up: everything then goes
        /// straight to the relay, as before the link layer.
        /// </summary>
        internal NetLinks Transport;
        /// <summary>A peer's link ended (not by our own close): peer id and PeerLink.EndReason.</summary>
        internal Action<int, string> OnLinkEnded;

        public long MessagesSent, MessagesReceived, MessagesDropped, PacketsSent, PacketsReceived;
        /// <summary>Watcher: game messages not sent (see <see cref="WithholdGame"/>).</summary>
        public long MessagesWithheld;
        /// <summary>Host: the playing client's pool spawns and despawns (111/112) the game has handled.</summary>
        public uint PeerPoolOpsHandled;
        /// <summary>Client: its own pool spawns and despawns, as sent (see <see cref="PoolOpLedger"/>).</summary>
        public readonly PoolOpLedger PoolOps = new PoolOpLedger();

        public RelayConnection(RelayClient client, bool isHost)
        {
            _client = client;
            IsHost = isHost;
        }

        public bool IsHost { get; }
        public RelayClient Client => _client;
        public int Peer => _peer;
        public int PendingPeer => _pendingPeer;
        public bool Disposed => _disposed;

        public bool IsReady => !_disposed && _peer >= 0 && _client.Open;

        // ---- peers ---------------------------------------------------------------------------

        internal void SetPending(int peer)
        {
            _pendingPeer = peer;
        }

        internal void SetPeer(int peer)
        {
            _peer = peer;
            if (_pendingPeer == peer) _pendingPeer = -1;
            PeerPoolOpsHandled = 0;
            PoolOps.Reset();
            _framingErrors = 0;
            _reassembler.Reset();
            ResetOutgoing();
        }

        internal void ClearPeer(int peer)
        {
            if (_peer == peer)
            {
                _peer = -1;
                _reassembler.Reset();
                ResetOutgoing();
            }
            if (_pendingPeer == peer) _pendingPeer = -1;
            DropHeld(peer);
        }

        /// <summary>Drops everything from <paramref name="peer"/> from now on (and what is held for it).</summary>
        internal void Ignore(int peer)
        {
            if (peer < 0) return;
            _ignored.Add(peer);
            DropHeld(peer);
        }

        internal bool Ignores(int peer) => _ignored.Contains(peer);

        /// <summary>
        /// A control frame that broke the rules (malformed, too long, or a kind this side never
        /// takes from that peer). Counted with the peer's framing errors: three and it is given up
        /// on, as for broken framing. Frames of peers that have no place here are only dropped.
        /// </summary>
        internal void NoteBadFrame(int peer, string what)
        {
            Debug.LogWarning("[K2C] relay connection: bad frame from peer " + peer + ": " + what);
            if (Feed != null && Feed.Owns(peer))
            {
                Feed.NoteBadFrame(peer);
                return;
            }
            if (peer != _peer && peer != _pendingPeer) return;
            if (++_framingErrors < MaxFramingErrors) return;
            Ignore(peer);
            OnPeerFault?.Invoke(peer, "framing");
        }

        private void DropHeld(int peer)
        {
            _held.RemoveAll(item => item.Peer == peer);
            _heldBytes = 0;
            foreach (var item in _held) _heldBytes += item.Data.Length;
        }

        private void Hold(RelayClient.Item item)
        {
            _held.Add(item);
            _heldBytes += item.Data.Length;
            if (_heldBytes <= MaxHeldBytes) return;
            var peer = item.Peer;
            Debug.LogWarning("[K2C] relay connection: more than " + MaxHeldBytes + " bytes held for peer " + peer + "; ignoring it");
            Ignore(peer);
            OnPeerFault?.Invoke(peer, "held_limit");
        }

        private int _framingErrors;

        // ---- INetworkConnection --------------------------------------------------------------

        public void PollMessages() => Pump(true);

        public void RegisterHandler(byte messageCode, INetworkConnection.NetworkMessageDelegate handler) =>
            _handlers[messageCode] = handler;

        public void UnregisterHandler(byte messageCode) => _handlers[messageCode] = null;

        /// <summary>
        /// Real time (<c>Time.realtimeSinceStartup</c>) of the last game message from the other
        /// side that was more than a heartbeat: while a client waits for the host's world and
        /// catch-up, this moves as long as they keep arriving (<see cref="CatchupWait"/>).
        /// </summary>
        public float LastProgress { get; private set; } = -1f;

        /// <summary>The frame (<c>Time.frameCount</c>) in which the game asked the host for the world (message 84).</summary>
        public int WorldRequestFrame { get; private set; } = -1;

        // The game's heartbeat and its answer (NetworkMessageCodes 30, 31) say nothing about progress.
        private static bool IsHeartbeat(byte code) => code == 30 || code == 31;

        public void Send(byte messageCode, MessageBase message, bool checkQueue = true)
        {
            if (messageCode == 84)
            {
                WorldRequestFrame = Time.frameCount;
                LastProgress = Time.realtimeSinceStartup;
            }
            if (Capture != null && message != null)
            {
                if (!Capture.Add(messageCode, message, out _))
                    Debug.LogError("[K2C] relay connection: could not serialize message " + messageCode + " for a watcher");
                return;
            }
            if (_disposed || _peer < 0 || message == null)
            {
                MessagesDropped++;
                return;
            }
            if (WithholdGame && !WatcherMaySend(messageCode, message))
            {
                MessagesWithheld++;
                Trace.Once("watch.withheld." + messageCode, "watch: withholding the game's message " + messageCode +
                           (message is StaticRPCMessage call ? " (static call " + call.rpcCode + ")" : ""));
                return;
            }
            if (_out.WouldOverflow(Math.Max(0, message.Size()))) Flush();
            // The game's writer, exactly as its own transports use it: the message is serialized
            // now, so later changes to the message object do not matter.
            if (!_out.Add(messageCode, message, out var start))
            {
                MessagesDropped++;
                Debug.LogError("[K2C] relay connection: could not serialize message " + messageCode);
                return;
            }
            MessagesSent++;
            if (Feed != null) Feed.OnHostMessage(messageCode, _out.Buffer, start, _out.Size - start);
            if (!IsHost && (messageCode == 111 || messageCode == 112)) RecordPoolOp(message);
        }

        private void RecordPoolOp(MessageBase message)
        {
            var pool = -1;
            var delta = 0;
            try
            {
                if (message is PoolSpawnMessage spawn)
                {
                    pool = spawn.spawnInfo.poolID;
                    delta = 1;
                }
                else if (message is PoolDespawnMessage despawn)
                {
                    // Sent right after the object went back to its pool; its id still resolves.
                    var clone = NetworkPostbox.Instance.GetObjectFromID(despawn.despawnInfo.dynSyncID, CRPCType.Dynamic);
                    var owner = clone != null ? Pool.GetPoolByInstance(clone) : null;
                    if (owner != null)
                    {
                        pool = owner.syncID;
                        delta = -1;
                    }
                }
            }
            catch (Exception error)
            {
                Trace.Once("poolops.error", "poolops: could not resolve a pool op: " + error.Message);
            }
            if (delta == 0) Trace.Once("poolops.unknown", "poolops: a pool op of an unknown pool (counted, not adjusted)");
            PoolOps.Record(pool, delta);
        }

        private static bool WatcherMaySend(byte code, MessageBase message)
        {
            if (!WatchRules.WatcherMaySend(code)) return false;
            return code != 70 || (message is StaticRPCMessage call && WatchRules.IsStaticRequest(call.rpcCode));
        }

        /// <summary>
        /// Called by the router when the game ends the connection. Like the game's UDP transport,
        /// this raises no connect/disconnect event (the router has already handled its side).
        /// </summary>
        public void Dispose()
        {
            if (_disposed) return;
            _disposed = true;
            _held.Clear();
            OnDisposed?.Invoke(this);
        }

        /// <summary>Marks the connection dead without telling anyone (the session ended it).</summary>
        internal void Kill()
        {
            _disposed = true;
            _held.Clear();
        }

        // ---- receiving ------------------------------------------------------------------------

        /// <summary>
        /// Handles everything the relay delivered. With <paramref name="dispatch"/> false (the
        /// router does not own this connection yet) control items are still handled, but game
        /// data is held back, in order, until a dispatching pump.
        /// </summary>
        internal void Pump(bool dispatch)
        {
            if (_disposed) return;
            if (dispatch && RaiseClientConnectOnPoll)
            {
                RaiseClientConnectOnPoll = false;
                INetworkConnection.InvokeClient_OnConnect();
                if (_disposed) return;
            }
            // Only when there is something of the game's peer to release: what is held for a
            // waiting player stays where it is (no copy per poll).
            if (dispatch && _peer >= 0 && HasHeld(_peer))
            {
                var held = _held.ToArray();
                _held.Clear();
                _heldBytes = 0;
                for (var i = 0; i < held.Length; i++)
                {
                    var item = held[i];
                    if (item.Peer == _peer) HandleBinary(item);
                    else if (item.Peer == _pendingPeer)
                    {
                        _held.Add(item);
                        _heldBytes += item.Data.Length;
                    }
                    if (_disposed) return;
                }
            }
            // Every binary item goes to its peer's link (Transport), which hands the frames back in the
            // peer's order, whichever path they came on. A control item comes after everything the
            // relay delivered before it, so the links are emptied first (relay order); peer_left
            // reads what the leaving peer's link still holds (docs/research/direct-path-links.md 7).
            var budget = 4096;
            while (budget-- > 0 && _client.TryDequeue(out var item))
            {
                if (item.Kind == RelayClient.ItemKind.Binary)
                {
                    if (Transport == null) Deliver(item, dispatch);
                    else if (!Transport.Route(item.Peer, item.Data)) MessagesDropped++; // no link for it, or it ended
                }
                else
                {
                    if (Transport != null)
                    {
                        Transport.Tick();
                        DeliverLinks(dispatch);
                        if (_disposed) return;
                        if (item.Kind == RelayClient.ItemKind.PeerJoined && IsHost) Transport.AddPeer(item.Peer);
                        else if (item.Kind == RelayClient.ItemKind.Joined && !IsHost) Transport.AddPeer(0);
                        else if (item.Kind == RelayClient.ItemKind.PeerLeft && IsHost)
                        {
                            var link = Transport.RemovePeer(item.Peer);
                            while (link != null && NetLinks.TryTake(link, out var frame))
                            {
                                Deliver(new RelayClient.Item { Kind = RelayClient.ItemKind.Binary, Peer = item.Peer, Data = frame }, dispatch);
                                if (_disposed) return;
                            }
                        }
                    }
                    OnControl?.Invoke(item);
                }
                if (_disposed) return;
            }
            if (Transport != null)
            {
                Transport.Tick();
                DeliverLinks(dispatch);
                if (_disposed) return;
                while (Transport.TryTakeEnded(out var peer, out var reason))
                {
                    OnLinkEnded?.Invoke(peer, reason);
                    if (_disposed) return;
                }
            }
            Flush();
        }

        /// <summary>Every frame the links have delivered, peer by peer, each peer's in its order.</summary>
        private void DeliverLinks(bool dispatch)
        {
            var peers = Transport.Peers;
            for (var i = 0; i < peers.Count; i++)
            {
                var peer = peers[i];
                while (Transport.TryTake(peer, out var frame))
                {
                    Deliver(new RelayClient.Item { Kind = RelayClient.ItemKind.Binary, Peer = peer, Data = frame }, dispatch);
                    if (_disposed) return;
                }
            }
        }

        private void Deliver(RelayClient.Item item, bool dispatch)
        {
            if (_ignored.Contains(item.Peer))
            {
                MessagesDropped++;
            }
            else if (Transport != null && item.Data.Length > 0 && LinkWire.IsSignal(item.Data[0]))
            {
                // LINK_CAPS and RTC_*: the direct path's signalling, at any time, never held.
                var bad = Transport.OnSignal(item.Peer, item.Data);
                if (bad != null) NoteBadFrame(item.Peer, bad);
            }
            else if (IsSessionControl(item) && !HasHeld(item.Peer))
            {
                HandleBinary(item); // HELLO, ROLE, ...: from any peer, also before the game owns us
            }
            else if (Feed != null && Feed.Owns(item.Peer))
            {
                Feed.Receive(item.Peer, item.Data);
            }
            else if (item.Peer == _peer && dispatch && !HasHeld(item.Peer))
            {
                HandleBinary(item);
            }
            else if (item.Peer == _peer || item.Peer == _pendingPeer)
            {
                Hold(item);
            }
            else
            {
                MessagesDropped++;
            }
        }

        private static bool IsSessionControl(RelayClient.Item item) => item.Data.Length > 0 && Framing.IsControl(item.Data[0]);

        private bool HasHeld(int peer)
        {
            foreach (var held in _held)
                if (held.Peer == peer) return true;
            return false;
        }

        private void HandleBinary(RelayClient.Item item)
        {
            var data = item.Data;
            if (data.Length == 0) return;
            switch (data[0])
            {
                case Framing.KindData:
                case Framing.KindFragFirst:
                case Framing.KindFragMore:
                    byte[] packet;
                    int offset, length;
                    try
                    {
                        if (!_reassembler.Feed(data, 0, data.Length, out packet, out offset, out length)) return;
                    }
                    catch (FormatException error)
                    {
                        Debug.LogWarning("[K2C] relay connection: framing error from peer " + item.Peer + ": " + error.Message);
                        if (++_framingErrors >= MaxFramingErrors)
                        {
                            Ignore(item.Peer);
                            OnPeerFault?.Invoke(item.Peer, "framing");
                        }
                        return;
                    }
                    PacketsReceived++;
                    Dispatch(packet, offset, length);
                    break;
                case Framing.KindHello:
                    if (Framing.ReadHello(data, 0, data.Length, out var version, out var name))
                        OnHello?.Invoke(item.Peer, version, name);
                    break;
                case Framing.KindSample:
                    if (Framing.ReadSample(data, 0, data.Length, out var key)) OnSample?.Invoke(key);
                    break;
                case Framing.KindRole:
                case Framing.KindRoleReply:
                case Framing.KindWatch:
                case Framing.KindWatching:
                case Framing.KindCheats:
                case Framing.KindCheat:
                case Framing.KindCheatResult:
                case Framing.KindInfo:
                    OnSessionFrame?.Invoke(item.Peer, data);
                    break;
                default:
                    break; // a frame kind of a later mod version
            }
        }

        // Same reading loop as the game's transports, but a missing handler or a throwing one
        // ends this packet (its remaining bytes can no longer be parsed) instead of escaping
        // into the router's polling loop.
        private void Dispatch(byte[] packet, int offset, int length)
        {
            if (length < 2) return;
            if (offset != 0)
            {
                if (_in.Length < length) _in = new byte[Math.Max(length, _in.Length * 2)];
                Buffer.BlockCopy(packet, offset, _in, 0, length);
                packet = _in;
            }
            var reader = new NetworkReader(ref packet, length);
            int count = reader.ReadShort();
            var feed = IsHost ? Feed : null;
            for (var i = 0; i < count; i++)
            {
                var start = feed != null ? reader._reader.GetBytesRead() : 0;
                var code = reader.ReadByte();
                if (!_handlers.TryGetValue(code, out var handler) || handler == null)
                {
                    MessagesDropped += count - i;
                    Debug.LogWarning("[K2C] relay connection: no handler for message " + code + "; " + (count - i) +
                                     " message(s) of this packet dropped");
                    return;
                }
                MessagesReceived++;
                if (!IsHeartbeat(code)) LastProgress = Time.realtimeSinceStartup;
                if (IsHost && (code == 111 || code == 112)) PeerPoolOpsHandled++;
                try
                {
                    WatcherView.StreamDespawn = WithholdGame && code == 112;
                    handler(reader);
                }
                catch (Exception error)
                {
                    MessagesDropped += count - i - 1;
                    Debug.LogException(error);
                    return;
                }
                finally
                {
                    WatcherView.StreamDespawn = false;
                }
                // The playing client's own traffic, in the order the host game handled it.
                if (feed != null && WatchRules.Forwards(code))
                    feed.OnClientMessage(packet, start, reader._reader.GetBytesRead() - start);
                if (_disposed) return;
            }
        }

        // ---- sending --------------------------------------------------------------------------

        /// <summary>Sends the messages collected since the last poll as one packet.</summary>
        internal void Flush()
        {
            if (_out.Empty || _disposed || _peer < 0)
            {
                if (_peer < 0) ResetOutgoing();
            }
            else
            {
                foreach (var frame in _out.TakeFrames()) SendTo(_peer, frame);
                PacketsSent++;
            }
            if (Feed != null && !_disposed) Feed.Flush();
        }

        /// <summary>
        /// Sends one of the mod's own frames after everything the game queued before it; with
        /// <paramref name="toWatcher"/> a watching peer gets it at the same point of its stream.
        /// </summary>
        internal void SendControl(byte[] frame, bool toWatcher = false)
        {
            if (_disposed || _peer < 0) return;
            Flush();
            SendTo(_peer, frame);
            if (toWatcher) Feed?.OnMarker(frame);
        }

        /// <summary>
        /// One frame to a peer through its link (the one way every per-peer frame leaves: game
        /// packets, the session's frames, a watcher's stream), so that they keep one order.
        /// </summary>
        internal void SendTo(int peer, byte[] frame)
        {
            if (Transport != null) Transport.Send(peer, frame);
            else _client.SendBinary(peer, frame);
        }

        /// <summary>Payload bytes sent to a peer and not yet acknowledged by it (0 on a plain link).</summary>
        internal long UnackedBytes(int peer) => Transport != null ? Transport.UnackedBytes(peer) : 0;

        private void ResetOutgoing() => _out.Reset();
    }
}
