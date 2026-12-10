// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using Coatsink.Common;
using UnityEngine;

namespace K2C.Mod.Net
{
    /// <summary>
    /// Host side of watching (docs/port/multiplayer.md, "Watching"). The host game has one client and
    /// never learns about a watcher: this class answers the watcher game's join requests itself,
    /// from a snapshot of the host's world taken in one frame, and then gives it the same stream
    /// the playing client gets (copied by <see cref="RelayConnection"/>) plus the playing client's
    /// own messages. Main thread only.
    /// </summary>
    internal sealed class WatchFeed
    {
        private const int ChunkBytes = 512000;      // the game's world-sync chunk
        private const int DrainBudget = 64 * 1024;  // queued live traffic sent per frame
        private const float JoinTimeout = 240f;
        private const float SnapshotRetrySeconds = 5f;
        /// <summary>
        /// Stream bytes queued for one watcher, at most. A watcher that does not keep up (or
        /// keeps its game from reading) is sent home rather than buffered without end; the
        /// queue holds a few KiB while watching and the stream of a slow join otherwise.
        /// </summary>
        internal const long MaxQueuedBytes = 16L * 1024 * 1024;
        /// <summary>Live traffic waits while the watcher's link holds more than this unacknowledged.</summary>
        internal const long MaxUnackedBytes = 1024 * 1024;

        internal enum Phase
        {
            /// <summary>Accepted; waits until a player has caught up.</summary>
            Waiting,
            /// <summary>Told to start its game's join flow; its handshake is due.</summary>
            Starting,
            /// <summary>Handshake answered; its world-sync request is due.</summary>
            Handshaken,
            /// <summary>Snapshot taken: world chunks go out, live traffic is queued.</summary>
            Syncing,
            /// <summary>Catch-up sent; its ready is due.</summary>
            CatchingUp,
            /// <summary>Watching: queued and live traffic flows.</summary>
            Live,
            /// <summary>Sent home; forgotten when it leaves the room.</summary>
            Ended,
        }

        internal sealed class Watcher
        {
            public int Peer;
            public string Name = "";
            public Phase Phase;
            public float PhaseSince;
            public readonly Reassembler Reassembler = new Reassembler();
            public bool SnapshotWanted;
            public float SnapshotFirstTry;
            public byte[] Island;
            public int ChunkAt;
            public PacketBatch CatchUp, AfterReady;
            public readonly PacketBatch Stream = new PacketBatch();
            public readonly List<byte[]> Queue = new List<byte[]>();
            public int QueueHead;
            public long BytesSent, FramesSent, MessagesCopied, UpstreamMessages, UpstreamDropped, MaxQueueBytes;
            /// <summary>Static requests (WatchRules.IsStaticRequest) asked again after their answer, not run again.</summary>
            public long RequestsRepeated;
            /// <summary>The static requests already answered: the game asks each once per join.</summary>
            public readonly HashSet<short> Answered = new HashSet<short>();
            public long Queued;
            /// <summary>A heartbeat of the packet being read was answered (one answer per packet).</summary>
            public bool BeatAnswered;
            public float WatchingSince = -1f;
            /// <summary>Control frames from it that broke the rules (they count with its framing errors).</summary>
            public int BadFrames;

            public bool Queueing => Phase == Phase.Syncing || Phase == Phase.CatchingUp || Phase == Phase.Live;

            public long QueuedBytes => Queued;

            public void Enqueue(byte[] frame)
            {
                Queue.Add(frame);
                Queued += frame.Length;
            }

            public void Enqueue(List<byte[]> frames)
            {
                foreach (var frame in frames) Enqueue(frame);
            }

            public void ClearQueue()
            {
                Queue.Clear();
                QueueHead = 0;
                Queued = 0;
            }
        }

        private readonly List<Watcher> _watchers = new List<Watcher>();
        private readonly RelayConnection _conn;
        private readonly RelayClient _client;
        private byte[] _in = new byte[4096];
        private int _budget = DrainBudget;
        private bool _anyQueueing;

        public WatchFeed(RelayConnection conn)
        {
            _conn = conn;
            _client = conn.Client;
        }

        public int Count => _watchers.Count;
        public IReadOnlyList<Watcher> Watchers => _watchers;

        public bool Owns(int peer) => Find(peer) != null;

        public bool HasWatcher
        {
            get
            {
                foreach (var w in _watchers)
                    if (w.Phase != Phase.Ended) return true;
                return false;
            }
        }

        private Watcher Find(int peer)
        {
            foreach (var w in _watchers)
                if (w.Peer == peer) return w;
            return null;
        }

        // ---- membership ------------------------------------------------------------------------

        public void Add(int peer)
        {
            if (Owns(peer)) return;
            _watchers.Add(new Watcher { Peer = peer, Phase = Phase.Waiting, PhaseSince = Time.realtimeSinceStartup });
            Trace.Log("watch: peer " + peer + " watches (waiting for a playing client)");
        }

        public void SetName(int peer, string name)
        {
            var w = Find(peer);
            if (w != null) w.Name = name ?? "";
        }

        public void Remove(int peer)
        {
            var w = Find(peer);
            if (w == null) return;
            _watchers.Remove(w);
            Refresh();
            Trace.Log("watch: peer " + peer + " left (" + w.Phase + ", " + w.BytesSent + " bytes sent)");
        }

        /// <summary>Starts every waiting watcher (the player has caught up and the world accepts joins).</summary>
        public void StartWaiting()
        {
            foreach (var w in _watchers)
            {
                if (w.Phase != Phase.Waiting) continue;
                SetPhase(w, Phase.Starting);
                _conn.SendTo(w.Peer, Framing.Small(Framing.KindWatch, Framing.WatchStart));
                Trace.Log("watch: peer " + w.Peer + " may join the world now");
            }
        }

        /// <summary>Sends the started watchers home (and the waiting ones with <paramref name="waitingToo"/>).</summary>
        public void EndAll(byte why, bool waitingToo = false)
        {
            foreach (var w in _watchers)
                if (w.Phase != Phase.Ended && (waitingToo || w.Phase != Phase.Waiting))
                    End(w, why);
        }

        private void End(Watcher w, byte why)
        {
            Trace.Log("watch: peer " + w.Peer + " sent home in " + w.Phase + " (" + (Framing.EndError(why) ?? "ended") + ")");
            if (_client.Open) _conn.SendTo(w.Peer, Framing.Small(Framing.KindWatch, Framing.WatchEnd, why));
            SetPhase(w, Phase.Ended);
            w.Island = null;
            w.CatchUp = w.AfterReady = null;
            w.Stream.Reset();
            w.ClearQueue();
            Refresh();
        }

        /// <summary>Sends a watcher home that broke the rules; it is not served again.</summary>
        public void Kick(int peer)
        {
            var w = Find(peer);
            if (w != null && w.Phase != Phase.Ended) End(w, Framing.EndFailed);
        }

        /// <summary>A malformed or misdirected control frame from a watcher; counted like a framing error.</summary>
        public void NoteBadFrame(int peer)
        {
            var w = Find(peer);
            if (w == null || w.Phase == Phase.Ended) return;
            w.BadFrames++;
            if (w.Reassembler.Errors + w.BadFrames >= RelayConnection.MaxFramingErrors) Fault(w);
        }

        // A watcher that broke the rules here: sent home, and the relay removes it from the room
        // (after the WATCH end, which it still gets) so its place does not stay taken.
        private void Fault(Watcher w)
        {
            End(w, Framing.EndFailed);
            _client.Kick(w.Peer);
        }

        private void SetPhase(Watcher w, Phase phase)
        {
            w.Phase = phase;
            w.PhaseSince = Time.realtimeSinceStartup;
            Refresh();
        }

        private void Refresh()
        {
            _anyQueueing = false;
            foreach (var w in _watchers) _anyQueueing |= w.Queueing;
        }

        // ---- the live stream ---------------------------------------------------------------------

        /// <summary>A message the host game just sent to its client (serialized, <c>[code][body]</c>).</summary>
        public void OnHostMessage(byte code, byte[] buffer, int offset, int count)
        {
            if (code == 51)
            {
                // The host changes land: its client re-syncs the new island, which the game
                // cannot do for a second party.
                EndAll(Framing.EndLandChanged);
                return;
            }
            if (_anyQueueing && WatchRules.FansOut(code)) Append(buffer, offset, count);
        }

        /// <summary>A message of the playing client that the host game has just handled.</summary>
        public void OnClientMessage(byte[] buffer, int offset, int count)
        {
            if (!_anyQueueing) return;
            Append(buffer, offset, count);
        }

        private void Append(byte[] buffer, int offset, int count)
        {
            foreach (var w in _watchers)
            {
                if (!w.Queueing) continue;
                if (w.Stream.WouldOverflow(count)) Cut(w);
                w.Stream.AddRaw(buffer, offset, count);
                w.MessagesCopied++;
            }
        }

        /// <summary>A SAMPLE marker after everything sent so far.</summary>
        public void OnMarker(byte[] frame)
        {
            foreach (var w in _watchers)
            {
                if (!w.Queueing) continue;
                Cut(w);
                w.Enqueue(frame);
                Drain(w);
            }
        }

        /// <summary>After the host connection's own flush: the collected messages become a packet.</summary>
        public void Flush()
        {
            foreach (var w in _watchers)
            {
                if (!w.Queueing) continue;
                Cut(w);
                Drain(w);
            }
        }

        private static void Cut(Watcher w)
        {
            if (!w.Stream.Empty) w.Enqueue(w.Stream.TakeFrames());
        }

        private void Drain(Watcher w)
        {
            if (w.Phase == Phase.Ended) return;
            var queued = w.QueuedBytes;
            if (queued > w.MaxQueueBytes) w.MaxQueueBytes = queued;
            if (queued > MaxQueuedBytes)
            {
                Debug.LogWarning("[K2C] watch: peer " + w.Peer + " has " + queued + " bytes queued in " + w.Phase + "; sent home");
                Fault(w);
                return;
            }
            if (w.Phase != Phase.Live) return;
            // On a numbered link its unacknowledged bytes bound it too: nothing piles up in the link
            // while the queue above already holds what waits (direct-path.md 6.5).
            while (w.QueueHead < w.Queue.Count && _budget > 0 && _conn.UnackedBytes(w.Peer) <= MaxUnackedBytes)
            {
                var frame = w.Queue[w.QueueHead++];
                w.Queued -= frame.Length;
                Send(w, frame);
                _budget -= frame.Length;
            }
            if (w.QueueHead >= w.Queue.Count) w.ClearQueue();
        }

        private void Send(Watcher w, byte[] frame)
        {
            _conn.SendTo(w.Peer, frame);
            w.BytesSent += frame.Length;
            w.FramesSent++;
        }

        private void SendNow(Watcher w, PacketBatch batch)
        {
            if (batch == null || batch.Empty) return;
            foreach (var frame in batch.TakeFrames()) Send(w, frame);
        }

        /// <summary>Per frame: snapshot retries, time-outs, paced sending.</summary>
        public void Tick()
        {
            _budget = DrainBudget;
            var now = Time.realtimeSinceStartup;
            for (var i = 0; i < _watchers.Count; i++)
            {
                var w = _watchers[i];
                if (w.Phase == Phase.Handshaken && w.SnapshotWanted) TrySnapshot(w);
                var joining = w.Phase == Phase.Starting || w.Phase == Phase.Handshaken || w.Phase == Phase.Syncing ||
                              w.Phase == Phase.CatchingUp;
                if (joining && now - w.PhaseSince > JoinTimeout)
                {
                    Debug.LogWarning("[K2C] watch: peer " + w.Peer + " stuck in " + w.Phase + "; sent home");
                    End(w, Framing.EndFailed);
                    continue;
                }
                if (w.Queueing)
                {
                    Cut(w);
                    Drain(w);
                }
            }
        }

        // ---- the watcher's game -------------------------------------------------------------------

        /// <summary>Game data from a watcher. Never reaches the host game: the feed answers it.</summary>
        public void Receive(int peer, byte[] data)
        {
            var w = Find(peer);
            if (w == null || w.Phase == Phase.Ended || data.Length == 0) return;
            byte[] packet;
            int offset, length;
            try
            {
                if (!w.Reassembler.Feed(data, 0, data.Length, out packet, out offset, out length)) return;
            }
            catch (FormatException error)
            {
                Debug.LogWarning("[K2C] watch: framing error from peer " + peer + ": " + error.Message);
                if (w.Reassembler.Errors + w.BadFrames >= RelayConnection.MaxFramingErrors) Fault(w);
                return;
            }
            if (length < 2) return;
            if (offset != 0)
            {
                if (_in.Length < length) _in = new byte[Math.Max(length, _in.Length * 2)];
                Buffer.BlockCopy(packet, offset, _in, 0, length);
                packet = _in;
            }
            var reader = new NetworkReader(ref packet, length);
            int count = reader.ReadShort();
            w.BeatAnswered = false;
            for (var i = 0; i < count && w.Phase != Phase.Ended; i++)
            {
                var code = reader.ReadByte();
                w.UpstreamMessages++;
                try
                {
                    if (!Handle(w, code, reader))
                    {
                        // Not a message a watcher sends: the rest of the packet cannot be parsed.
                        w.UpstreamDropped += count - i;
                        Trace.Once("watch.upstream." + code, "watch: dropped message " + code + " from a watcher (and the rest of its packet)");
                        return;
                    }
                }
                catch (Exception error)
                {
                    w.UpstreamDropped += count - i;
                    Debug.LogException(error);
                    return;
                }
            }
        }

        private bool Handle(Watcher w, byte code, NetworkReader reader)
        {
            switch (code)
            {
                case 40:
                {
                    var info = new ClientInfoMessage();
                    info.Deserialize(reader);
                    OnHandshake(w, info);
                    return true;
                }
                case 84:
                    if (w.Phase == Phase.Handshaken && !w.SnapshotWanted)
                    {
                        w.SnapshotWanted = true;
                        w.SnapshotFirstTry = Time.realtimeSinceStartup;
                        TrySnapshot(w);
                    }
                    return true;
                case 86:
                    if (w.Phase == Phase.Syncing) SendChunk(w);
                    return true;
                case 42:
                    if (w.Phase == Phase.Syncing)
                    {
                        w.Island = null;
                        SendNow(w, w.CatchUp);
                        w.CatchUp = null;
                        SetPhase(w, Phase.CatchingUp);
                    }
                    return true;
                case 46:
                    if (w.Phase == Phase.CatchingUp)
                    {
                        // Captured with the snapshot, so it belongs before the queued traffic.
                        SendNow(w, w.AfterReady);
                        w.AfterReady = null;
                        SetPhase(w, Phase.Live);
                        Trace.Log("watch: peer " + w.Peer + " is ready; " + w.Queue.Count + " queued frame(s) follow");
                        Cut(w);
                        Drain(w);
                    }
                    return true;
                case 30:
                {
                    var beat = new IntMessage();
                    beat.Deserialize(reader);
                    if (w.BeatAnswered) return true; // the game beats about once a second; more in one packet is noise
                    w.BeatAnswered = true;
                    var answer = new PacketBatch();
                    answer.Add(31, new IntMessage(beat.value), out _);
                    SendNow(w, answer);
                    return true;
                }
                case 31:
                    new IntMessage().Deserialize(reader);
                    return true;
                case 70:
                {
                    var call = new StaticRPCMessage();
                    call.Deserialize(reader); // the payload is now in the game's ByteBuffer
                    if (WatchRules.IsStaticRequest(call.rpcCode) && w.Queueing)
                    {
                        // The game asks each of these once per join; a repeat is not run again
                        // (the host's handler would run, and its answer be queued, per request).
                        if (!w.Answered.Add(call.rpcCode))
                        {
                            w.RequestsRepeated++;
                            Trace.Once("watch.repeat." + call.rpcCode, "watch: static request " + call.rpcCode + " repeated by a watcher; ignored");
                            return true;
                        }
                        // The host's own handler answers; the answer joins this watcher's stream.
                        var answer = Capture(() => NetworkBigBoss.Instance.postbox.RecvCRPCStatic(call.rpcCode));
                        Cut(w);
                        if (!answer.Empty) w.Enqueue(answer.TakeFrames());
                        Drain(w);
                    }
                    return true;
                }
                default:
                    return false;
            }
        }

        private PacketBatch Capture(Action body)
        {
            var batch = new PacketBatch();
            var previous = _conn.Capture;
            _conn.Capture = batch;
            try
            {
                body();
            }
            catch (Exception error)
            {
                Debug.LogException(error);
            }
            finally
            {
                _conn.Capture = previous;
            }
            return batch;
        }

        private void OnHandshake(Watcher w, ClientInfoMessage info)
        {
            if (w.Phase != Phase.Starting) return;
            if (info.clientNetworkProtocolVersion != NetworkBigBoss.NetworkProtocolVersion)
            {
                End(w, Framing.EndFailed);
                return;
            }
            var router = Session.Router;
            var answer = Capture(() =>
            {
                _conn.Send(41, new NullMessage());
                router.SendPlayerData(); // both monarchs' appearance (43)
                var save = CampaignSaveData.current;
                var challenge = ChallengeData.Current;
                var options = challenge != null ? challenge.customChallengeDataOptionsString ?? "" : "";
                _conn.Send(50, new WorldInfoMessage(BiomeHolder.Inst.BiomeIndex, (int)save.difficultyLevel, save.challengeId, options));
            });
            SendNow(w, answer);
            SetPhase(w, Phase.Handshaken);
        }

        // The world as the host has it now: island objects with their network ids, the catch-up
        // the game gives a joining client, and what it gives once that client is ready. All of it
        // is taken in this frame, and from this frame on the live stream is queued, so the watcher
        // replays exactly the changes after the snapshot.
        private void TrySnapshot(Watcher w)
        {
            var save = CampaignSaveData.current;
            var managers = SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst : null;
            var island = save?.CurrentIsland;
            if (island == null || managers == null || managers.kingdom == null || managers.kingdom.playerTwo == null)
            {
                End(w, Framing.EndFailed);
                return;
            }
            island.land = save.CurrentLand;
            island.biome = save.BiomeIndex;
            if (!island.TrySaveToStream(out var bytes) || bytes == null)
            {
                // The game is saving; the same retry the game's own sync does.
                if (Time.realtimeSinceStartup - w.SnapshotFirstTry > SnapshotRetrySeconds) End(w, Framing.EndFailed);
                return;
            }
            w.SnapshotWanted = false;
            w.Island = bytes;
            w.ChunkAt = 0;
            w.CatchUp = Capture(() => WriteCatchUp(managers));
            w.AfterReady = Capture(() => WriteAfterReady(managers));
            w.Stream.Reset();
            w.ClearQueue();
            w.Answered.Clear();
            SetPhase(w, Phase.Syncing);
            Trace.Log("watch: snapshot for peer " + w.Peer + ": island " + bytes.Length + " bytes, catch-up " +
                      w.CatchUp.Size + " bytes");
            SendChunk(w);
        }

        private void SendChunk(Watcher w)
        {
            if (w.Island == null || w.ChunkAt >= w.Island.Length) return;
            var take = Math.Min(ChunkBytes, w.Island.Length - w.ChunkAt);
            var chunk = new PacketBatch();
            chunk.Add(85, new WorldSyncMessage(w.Island.Length, w.ChunkAt, take, w.Island), out _);
            w.ChunkAt += take;
            SendNow(w, chunk);
        }

        private void WriteCatchUp(Managers managers)
        {
            var router = Session.Router;
            // Every synchronised pool, with the state of each active object.
            var pools = managers.pools.GetPoolStatuses();
            for (var i = 0; i < pools.Length; i++) router.SendPoolCatchup(pools[i]);
            // Emblem, clocks, moon, challenge ranks.
            router.SendEmblemData();
            router.SendTimedateCatchup();
            router.SendIslandTimedateCatchup();
            router.SendRedMoonCatchup();
            router.SendChallengeRankUpMessage();
            // Weather blend, then quests.
            managers.blender.WriteBlenderState();
            StaticPostbox.CallStaticRPCRemotely(1023);
            QuestManager.SendQuestCatchup();
            // Scheduled weather and music (read, not consumed).
            foreach (var weather in managers.director.ExtractQueuedWeatherEvents())
                _conn.Send(81, new WeatherCatchupMessage(weather));
            foreach (var track in managers.director.ExtractQueuedTrackEvents())
                _conn.Send(82, new MusicTrackCatchupMessage(track));
            // No appearance choice for a watcher.
            router.SendAllowPlayerReroll(false);
            // Player two where the playing client has it (the watcher's hook keeps it remote).
            ByteBuffer.PrepWriteBuffer();
            ByteBuffer.Write(managers.kingdom.playerTwo.transform.position.x);
            StaticPostbox.CallStaticRPCRemotely(1003);
            _conn.Send(45, new NullMessage());
        }

        private void WriteAfterReady(Managers managers)
        {
            var router = Session.Router;
            router.SendEmblemData();
            managers.kingdom.CatchupTech();
            managers.kingdom.CatchupMerchant();
            router.SendCurrentRegionInfo();
            managers.world.SendTimescale();
        }

        /// <summary>The watcher's game is playing (it reset its own time scale on the way).</summary>
        public void OnWatcherPlaying(int peer)
        {
            var w = Find(peer);
            if (w == null || w.Phase != Phase.Live) return;
            w.WatchingSince = Time.realtimeSinceStartup;
            var managers = SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst : null;
            if (managers != null && managers.world != null)
            {
                var answer = Capture(() => managers.world.SendTimescale());
                Cut(w);
                if (!answer.Empty) w.Enqueue(answer.TakeFrames());
                Drain(w);
            }
            Trace.Log("watch: peer " + peer + " is watching");
        }
    }
}
