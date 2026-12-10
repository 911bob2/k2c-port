// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// A session's per-peer transport under the game's connection (docs/research/direct-path-links.md
// section 7): one PeerLink per peer the relay announced, each with its relay path and, at times,
// a direct path (DirectPeer). RelayConnection routes every binary relay item here and takes every
// frame from here; Session, RelayConnection and WatchFeed send every per-peer frame through Send.
// With a peer that never announces the link layer (an older build, the browser build today) the
// link stays plain: frames go on the relay unchanged and nothing else is sent.
// Main thread only; one clock for every link. No Unity or game types.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Text;
using K2C.Mod.Net.Links;

namespace K2C.Mod.Net.Direct
{
    public sealed class NetLinks
    {
        private readonly PeerLinks _links;
        private readonly Dictionary<int, DirectPeer> _direct = new Dictionary<int, DirectPeer>();
        private readonly List<int> _order = new List<int>();
        private readonly Queue<KeyValuePair<int, string>> _ended = new Queue<KeyValuePair<int, string>>();
        private readonly HashSet<int> _endReported = new HashSet<int>();
        private readonly Func<int, byte[], int, int, bool> _relaySend;
        private readonly Func<long> _clock;
        private readonly Action<string> _log;
        private long _closeOnBurstDefault;

        public readonly bool IsHost;
        public readonly DirectOptions Options;
        /// <summary>Makes direct connections; null when the native library is not there.</summary>
        public IRtcFactory Rtc { get; private set; }

        public NetLinks(bool isHost, DirectOptions options, IRtcFactory rtc, Func<int, byte[], int, int, bool> relaySend,
                        Func<bool> relayUp, Action<string> log = null, Func<long> clock = null)
        {
            IsHost = isHost;
            Options = (options ?? new DirectOptions()).Clone();
            Rtc = rtc;
            _relaySend = relaySend ?? throw new ArgumentNullException(nameof(relaySend));
            _links = new PeerLinks(relaySend, relayUp ?? throw new ArgumentNullException(nameof(relayUp)));
            _log = log ?? (_ => { });
            if (clock == null)
            {
                var watch = Stopwatch.StartNew();
                clock = () => watch.ElapsedMilliseconds;
            }
            _clock = clock;
        }

        public long Now => _clock();

        /// <summary>This side may take a direct path now.</summary>
        public bool LocalDirect => Options.Announce && Options.AllowDirect && Rtc != null;

        /// <summary>The LINK_CAPS flags this side announces.</summary>
        public byte LocalFlags => (byte)((LocalDirect ? DirectWire.FlagDirect : 0) | (Options.Browser ? DirectWire.FlagBrowser : 0));

        internal void Log(string line) => _log(line);

        public IReadOnlyList<int> Peers => _order;

        /// <summary>
        /// A peer's link changed the path this side sends on (peer, true for direct), raised from
        /// <see cref="Tick"/> after the links ran; also when a link ends while direct (to the relay
        /// then). The network overlay redraws at once on it (docs/port/network-overlay.md).
        /// </summary>
        public event Action<int, bool> PathChanged;

        /// <summary>Path changes seen by <see cref="PathChanged"/> since the session began.</summary>
        public long PathChanges { get; private set; }

        private readonly Dictionary<int, bool> _lastDirect = new Dictionary<int, bool>();

        public PeerLink Link(int peer) => _links.Get(peer);

        public DirectPeer Direct(int peer) => _direct.TryGetValue(peer, out var d) ? d : null;

        // ---- membership (from the relay's control items) ----------------------------------------

        /// <summary>The relay announced a peer: the host's peer_joined, the joiner's joined (peer 0).</summary>
        public void AddPeer(int peer)
        {
            RemovePeer(peer, false);
            var link = _links.Add(peer, IsHost ? LinkConfig.ForHost() : LinkConfig.ForJoiner(), Now);
            var direct = new DirectPeer(this, peer, link, IsHost);
            _direct[peer] = direct;
            _order.Add(peer);
            if (_closeOnBurstDefault > 0) direct.Control("close_on_burst", null, _closeOnBurstDefault, Now, out _);
            _endReported.Remove(peer);
        }

        /// <summary>
        /// The relay said the peer left: what it delivered before is read first (and stays takeable
        /// from the returned link), then the link and any direct path end.
        /// </summary>
        public PeerLink RemovePeer(int peer, bool drainFirst = true)
        {
            if (_direct.TryGetValue(peer, out var direct))
            {
                direct.Shutdown();
                _direct.Remove(peer);
            }
            _order.Remove(peer);
            _lastDirect.Remove(peer);
            return _links.Remove(peer, drainFirst, Now);
        }

        /// <summary>The session ends: every direct connection is freed, every link closed (LEND to the peers).</summary>
        public void Shutdown(bool tellPeers)
        {
            foreach (var pair in _direct) pair.Value.Shutdown();
            foreach (var peer in _order)
            {
                var link = _links.Get(peer);
                if (link != null && !link.Ended) link.Close(tellPeers);
            }
        }

        // ---- the relay's binary items -------------------------------------------------------------

        /// <summary>A binary item from the relay, in relay order. False: no link takes it (drop it).</summary>
        public bool Route(int peer, byte[] payload) => _links.Route(peer, payload);

        /// <summary>
        /// Once per frame, after the relay items of the frame were routed: polls the direct
        /// connections, runs the attempts, then every link.
        /// </summary>
        public void Tick()
        {
            var now = Now;
            for (var i = 0; i < _order.Count; i++)
                if (_direct.TryGetValue(_order[i], out var direct)) direct.Tick(now);
            _links.Tick(now);
            for (var i = 0; i < _order.Count; i++) NotePath(_order[i]);
            for (var i = 0; i < _order.Count; i++)
            {
                var peer = _order[i];
                var link = _links.Get(peer);
                if (link == null || !link.Ended || _endReported.Contains(peer)) continue;
                _endReported.Add(peer);
                _ended.Enqueue(new KeyValuePair<int, string>(peer, link.EndReason));
                _log("link: the link to peer " + peer + " ended (" + link.EndReason + ")");
            }
        }

        private void NotePath(int peer)
        {
            var direct = SendsDirect(peer);
            var known = _lastDirect.TryGetValue(peer, out var before);
            _lastDirect[peer] = direct;
            if (known ? before == direct : !direct) return;
            PathChanges++;
            try
            {
                PathChanged?.Invoke(peer, direct);
            }
            catch (Exception error)
            {
                _log("link: a path listener failed: " + error.Message);
            }
        }

        /// <summary>The next frame a peer's link delivered (in its order), as a whole array.</summary>
        public bool TryTake(int peer, out byte[] frame)
        {
            frame = null;
            var link = _links.Get(peer);
            return link != null && TryTake(link, out frame);
        }

        public static bool TryTake(PeerLink link, out byte[] frame)
        {
            frame = null;
            if (!link.TryTake(out var array, out var offset, out var count)) return false;
            if (offset == 0 && count == array.Length)
            {
                frame = array;
            }
            else
            {
                // A numbered frame keeps its LDATA header in front: one copy, as RelayClient makes one per frame.
                frame = new byte[count];
                Buffer.BlockCopy(array, offset, frame, 0, count);
            }
            return true;
        }

        /// <summary>A link that ended since the last call: the peer and why (PeerLink.EndReason).</summary>
        public bool TryTakeEnded(out int peer, out string reason)
        {
            if (_ended.Count == 0)
            {
                peer = -1;
                reason = null;
                return false;
            }
            var item = _ended.Dequeue();
            peer = item.Key;
            reason = item.Value;
            return true;
        }

        // ---- sending ------------------------------------------------------------------------------

        /// <summary>
        /// One frame to a peer (at most LinkWire.MaxFrame bytes), through its link: plain on the relay
        /// until both sides announced the link layer, numbered on the current path after. A peer the
        /// relay never announced gets it on the relay as before. False when the link has ended.
        /// </summary>
        public bool Send(int peer, byte[] frame, int offset, int count)
        {
            var link = _links.Get(peer);
            if (link == null) return _relaySend(peer, frame, offset, count);
            return link.Send(frame, offset, count);
        }

        public bool Send(int peer, byte[] frame) => Send(peer, frame, 0, frame.Length);

        /// <summary>Payload bytes given to a peer's link and not yet acknowledged (WatchFeed paces on it).</summary>
        public long UnackedBytes(int peer)
        {
            var link = _links.Get(peer);
            return link != null ? link.UnackedBytes : 0;
        }

        // ---- signalling ---------------------------------------------------------------------------

        /// <summary>Host: the peer was given its place (player or watcher): announce the link layer.</summary>
        public void OfferCaps(int peer)
        {
            if (IsHost && _direct.TryGetValue(peer, out var direct) && !direct.CapsSent) direct.SendCaps(Now);
        }

        /// <summary>A signalling frame (LINK_CAPS, RTC_*) from a peer. Returns why it is malformed, or null.</summary>
        public string OnSignal(int peer, byte[] frame)
        {
            if (frame == null || frame.Length == 0) return null;
            if (!_direct.TryGetValue(peer, out var direct)) return null; // a peer the relay never announced
            if (!IsHost && peer != 0) return null;
            return direct.OnSignal(frame, Now);
        }

        /// <summary>The player's setting, or the library's presence, changed.</summary>
        public void SetAllowDirect(bool allow, IRtcFactory rtc)
        {
            var before = LocalFlags;
            Options.AllowDirect = allow;
            if (rtc != null) Rtc = rtc;
            if (LocalFlags == before) return;
            var now = Now;
            foreach (var pair in _direct) pair.Value.LocalChanged(now);
        }

        // ---- the path in use (network panel, tests) -------------------------------------------------

        /// <summary>Whether frames to <paramref name="peer"/> travel on the direct path now (this side's choice).</summary>
        public bool SendsDirect(int peer)
        {
            var link = _links.Get(peer);
            return link != null && !link.Ended && link.SendPath == LinkPath.Direct;
        }

        /// <summary>net_path controls for one peer, or every peer with -1. Returns what was done, or null with an error.</summary>
        public string Control(int peer, string what, string direction, long value, out string error)
        {
            error = null;
            var done = new StringBuilder();
            var asked = 0;
            var succeeded = 0;
            string firstFailure = null;
            if (what == "close_on_burst" && peer < 0)
            {
                // Also for peers that join later: the burst under test is often the newcomer's world sync.
                _closeOnBurstDefault = Math.Max(1, value);
                asked++;
                succeeded++;
                done.Append("peers joining later too");
            }
            foreach (var p in _order)
            {
                if (peer >= 0 && p != peer) continue;
                if (!_direct.TryGetValue(p, out var direct)) continue;
                asked++;
                var result = direct.Control(what, direction, value, Now, out var failure);
                if (done.Length > 0) done.Append("; ");
                done.Append("peer ").Append(p).Append(": ").Append(result ?? failure);
                if (result != null) succeeded++;
                else if (firstFailure == null) firstFailure = failure;
            }
            if (asked == 0)
            {
                error = peer >= 0 ? "no link to peer " + peer : "no links";
                return null;
            }
            // With every peer asked, it is enough that one of them could do it.
            if (succeeded == 0)
            {
                error = firstFailure;
                return null;
            }
            return done.ToString();
        }

        /// <summary>The whole state as a JSON object (automation net_path status).</summary>
        public string Describe()
        {
            var json = new StringBuilder(2048);
            json.Append('{');
            Json.Field(json, "host", IsHost, first: true);
            Json.Field(json, "announce", Options.Announce);
            Json.Field(json, "allow_direct", Options.AllowDirect);
            Json.Field(json, "library", Rtc != null);
            Json.Field(json, "local_direct", LocalDirect);
            Json.Field(json, "stun", Options.Stun ?? "");
            Json.Field(json, "bind", Options.Bind ?? "");
            Json.Field(json, "offer_host", Options.OfferHost);
            json.Append(",\"peers\":[");
            for (var i = 0; i < _order.Count; i++)
            {
                if (!_direct.TryGetValue(_order[i], out var direct)) continue;
                if (i > 0) json.Append(',');
                json.Append('{');
                direct.Describe(json);
                json.Append('}');
            }
            json.Append("]}");
            return json.ToString();
        }
    }
}
