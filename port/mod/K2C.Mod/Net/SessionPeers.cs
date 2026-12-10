// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using Coatsink.Common;
using K2C.Mod.Hooks;
using K2C.Mod.Hud;
using K2C.Mod.Net.Direct;
using K2C.Mod.Net.Links;
using UnityEngine;

namespace K2C.Mod.Net
{
    /// <summary>What a session knows about one of its peers (docs/port/player-names.md, docs/port/network-overlay.md). Display only.</summary>
    public sealed class PeerInfo
    {
        public int Peer;
        /// <summary>Host for a joiner's host; Client for the host's player; Watcher for a watcher.</summary>
        public SessionRole Role;
        /// <summary>Cleaned on receipt (PlayerNames.Clean); "Player" until the peer said hello, or when it sent none.</summary>
        public string Name = PlayerNames.Default;
        /// <summary>The peer said hello (its name is its own).</summary>
        public bool Named;
        /// <summary>The mod net version from its HELLO; -1 before.</summary>
        public int NetVersion = -1;
        /// <summary>From its INFO frame: patch version (checked shape) and platform; HasInfo false for an older build.</summary>
        public string Patch;
        public byte Platform;
        public bool HasInfo;
        internal float LastRenameNotice = -100f;
    }

    public enum PeerNewsKind
    {
        Joined,
        Left,
        Renamed,
    }

    /// <summary>A peer joined, left or took a new name (for the network panel's notices).</summary>
    public struct PeerNews
    {
        public PeerNewsKind Kind;
        public int Peer;
        public SessionRole Role;
        public string Name;
        /// <summary>Renamed: the name before.</summary>
        public string OldName;
    }

    // The names, the INFO frame, the sampler and the overlay's snapshot. The rules for the wire
    // (docs/port/player-names.md, "On the wire"):
    // - HELLO carries the name, as before; a changed name is sent again with a new HELLO, at most
    //   once a second, and only after this side's first HELLO went out (a HELLO from a peer with no
    //   place yet is a request to play on the host).
    // - INFO (0x19) carries the patch version and the platform. The host sends it right after each
    //   HELLO it sends a peer; a joiner answers it once, only after the host's INFO arrived, so an
    //   older host (whose watcher feed counts an unknown frame as a bad one) never receives it.
    public static partial class Session
    {
        private static readonly Dictionary<int, PeerInfo> _peerInfo = new Dictionary<int, PeerInfo>();
        private static readonly LinkSampler _sampler = new LinkSampler();
        // Joiner: this side's first HELLO went out (ConnectForGame); INFO answered to the host.
        private static bool _helloSent, _infoAnswered;
        private static bool _renamePending;
        private static float _lastHelloAt = -100f;
        private static float _nextBoxCheck;
        private static string _sentName;

        /// <summary>A peer joined, left or took a new name.</summary>
        public static event Action<PeerNews> PeerNewsRaised;

        /// <summary>(relay peer, direct) when the link to a peer changes path (NetLinks.PathChanged).</summary>
        public static event Action<int, bool> PathChanged;

        /// <summary>This player's name (PlayerNameSetting.LocalName).</summary>
        public static string LocalName => PlayerNameSetting.LocalName;

        /// <summary>The platform byte this build sends in INFO.</summary>
        public static byte LocalPlatform
        {
            get
            {
                if (Browser.WebPage.IsWeb || Application.platform == RuntimePlatform.WebGLPlayer) return Framing.PlatformBrowser;
                return Application.platform == RuntimePlatform.Android ? Framing.PlatformAndroid : Framing.PlatformDesktop;
            }
        }

        /// <summary>The once-a-second link sampler (the overlay's history; net_state).</summary>
        internal static LinkSampler Sampler => _sampler;

        /// <summary>What is known about <paramref name="peer"/>, or null.</summary>
        public static PeerInfo PeerInfoOf(int peer) => _peerInfo.TryGetValue(peer, out var info) ? info : null;

        /// <summary>
        /// The peers this side is connected to, in the order the panel lists them: on the host the
        /// player (once handed to the game) and then every watcher still in the game; on a
        /// joiner the host (once it said hello).
        /// </summary>
        public static List<PeerInfo> ConnectedPeers
        {
            get
            {
                var list = new List<PeerInfo>();
                if (_conn == null) return list;
                if (Role == SessionRole.Host)
                {
                    if (_conn.Peer >= 0) list.Add(Info(_conn.Peer, SessionRole.Client));
                    if (_feed != null)
                        foreach (var w in _feed.Watchers)
                            if (w.Phase != WatchFeed.Phase.Ended) list.Add(Info(w.Peer, SessionRole.Watcher));
                }
                else if (_conn.Peer >= 0 && PeerInfoOf(0) != null)
                {
                    list.Add(PeerInfoOf(0));
                }
                return list;
            }
        }

        private static PeerInfo Info(int peer, SessionRole role)
        {
            if (!_peerInfo.TryGetValue(peer, out var info))
            {
                info = new PeerInfo { Peer = peer, Role = role };
                _peerInfo[peer] = info;
            }
            info.Role = role;
            return info;
        }

        private static void ResetPeers()
        {
            _peerInfo.Clear();
            _sampler.Clear();
            _helloSent = _infoAnswered = _renamePending = false;
            _lastHelloAt = -100f;
            _sentName = null;
        }

        private static void RaiseNews(PeerNewsKind kind, PeerInfo info, string oldName = null)
        {
            if (info == null) return;
            Trace.Log("net: peer " + info.Peer + " (" + info.Role + ") " + kind.ToString().ToLowerInvariant() + ": '" + info.Name + "'" +
                      (oldName != null ? " (was '" + oldName + "')" : ""));
            try
            {
                PeerNewsRaised?.Invoke(new PeerNews { Kind = kind, Peer = info.Peer, Role = info.Role, Name = info.Name, OldName = oldName });
            }
            catch (Exception error)
            {
                Debug.LogException(error);
            }
        }

        /// <summary>
        /// A HELLO's name for <paramref name="peer"/> (cleaned again here: the frame reader already
        /// did, but a name never reaches the screen uncleaned). True when it is the peer's first.
        /// Raises Renamed when a peer that had said hello says a different name.
        /// </summary>
        private static bool NoteHello(int peer, SessionRole role, int version, string name)
        {
            var info = Info(peer, role);
            var clean = PlayerNames.Clean(name);
            var first = !info.Named;
            var old = info.Name;
            info.Named = true;
            info.NetVersion = version;
            info.Name = clean;
            if (!first && !string.Equals(old, clean, StringComparison.Ordinal)) RaiseNews(PeerNewsKind.Renamed, info, old);
            _nextBoxCheck = 0f;
            return first;
        }

        // ---- INFO ----------------------------------------------------------------------------------

        private static byte[] InfoFrame() => Framing.Info(LocalPlatform, PatchTag);

        private static void OnInfo(int peer, byte[] frame)
        {
            if (!Framing.ReadInfo(frame, 0, frame.Length, out var platform, out var patch)) return; // malformed: ignored
            PeerInfo info;
            if (Role == SessionRole.Host)
            {
                if (_conn == null) return;
                if (peer == _conn.Peer || peer == _pendingPeer) info = Info(peer, SessionRole.Client);
                else if (_feed != null && _feed.Owns(peer)) info = Info(peer, SessionRole.Watcher);
                else return; // no place in this game
            }
            else
            {
                if (peer != 0 || _conn == null) return;
                info = Info(0, SessionRole.Host);
                if (!_infoAnswered)
                {
                    // The host speaks INFO: it gets ours, once.
                    _infoAnswered = true;
                    _conn.SendControl(InfoFrame());
                }
            }
            info.HasInfo = true;
            info.Platform = platform;
            info.Patch = patch;
            Trace.Log("net: peer " + peer + " runs patch " + (patch ?? "?") + " on " + NetOverlayText.PlatformName(platform).ToLowerInvariant());
        }

        // ---- the local name ------------------------------------------------------------------------

        /// <summary>The Mod page's Name entry changed: the peers hear it with a new HELLO.</summary>
        internal static void OnLocalNameChanged()
        {
            _nextBoxCheck = 0f;
            if (_client == null) return;
            _renamePending = true;
        }

        private static void SendRename(float now)
        {
            if (!_renamePending || now - _lastHelloAt < 1f || _conn == null || _client == null || !_client.Open) return;
            var name = LocalName;
            if (string.Equals(name, _sentName, StringComparison.Ordinal))
            {
                _renamePending = false;
                return;
            }
            var hello = Framing.Hello(NetVersion, name);
            if (Role == SessionRole.Host)
            {
                if (_conn.Peer >= 0) _conn.SendControl(hello);
                if (_feed != null)
                    foreach (var w in _feed.Watchers)
                        if (w.Phase != WatchFeed.Phase.Ended && PeerInfoOf(w.Peer) != null && PeerInfoOf(w.Peer).Named) _conn.SendTo(w.Peer, hello);
            }
            else
            {
                if (!_helloSent) return; // the first HELLO carries the new name anyway
                _conn.SendControl(hello);
            }
            NoteHelloSent(name);
            _renamePending = false;
            Trace.Log("net: the new name went to the peers");
        }

        private static void NoteHelloSent(string name)
        {
            _sentName = name;
            _lastHelloAt = Time.realtimeSinceStartup;
        }

        // ---- per frame -----------------------------------------------------------------------------

        private static void TickPeers()
        {
            var now = Time.realtimeSinceStartup;
            SendRename(now);
            if (now >= _nextBoxCheck)
            {
                _nextBoxCheck = now + 0.5f;
                SyncUserBox();
            }
            var transport = _conn?.Transport;
            if (transport == null) return;
            var nowMs = (long)(Time.realtimeSinceStartupAsDouble * 1000.0);
            if (!_sampler.Due(nowMs)) return;
            var stats = Stats;
            var keep = new HashSet<int>();
            var peers = transport.Peers;
            for (var i = 0; i < peers.Count; i++)
            {
                var peer = peers[i];
                keep.Add(peer);
                _sampler.Add(peer, Counters(peer, transport, stats), nowMs);
            }
            _sampler.Keep(keep);
        }

        private static bool IsGamePeer(int peer) => _conn != null && peer >= 0 && (Role == SessionRole.Host ? peer == _conn.Peer : peer == 0);

        private static LinkCounters Counters(int peer, NetLinks transport, SessionStats stats)
        {
            var link = transport.Link(peer);
            var counters = new LinkCounters { RttMs = PeerRtt(peer, link, stats), Path = transport.SendsDirect(peer) ? 2 : 1 };
            if (link != null)
            {
                counters.BytesOut = link.Stats.RelayWireBytes + link.Stats.DirectWireBytes;
                counters.BytesIn = link.Stats.RelayWireBytesIn + link.Stats.DirectWireBytesIn;
                counters.Resent = link.Stats.RetransmittedFrames;
            }
            return counters;
        }

        // The round trip to a peer (docs/port/network-overlay-plan.md, "Round-trip times"): the game's
        // heartbeat for the game's peer while it answers; else the direct link's probes; else unknown.
        private static double PeerRtt(int peer, PeerLink link, SessionStats stats)
        {
            if (IsGamePeer(peer) && stats.HeartbeatRttMs >= 0f && stats.HeartbeatAge >= 0f && stats.HeartbeatAge < 3f)
                return stats.HeartbeatRttMs;
            if (link != null && link.SendPath == LinkPath.Direct && link.Stats.LastRttMs >= 0) return link.Stats.LastRttMs;
            return -1;
        }

        private static void OnTransportPath(int peer, bool direct)
        {
            try
            {
                PathChanged?.Invoke(peer, direct);
            }
            catch (Exception error)
            {
                Debug.LogException(error);
            }
        }

        // ---- the game's pause-screen name box ------------------------------------------------------

        /// <summary>
        /// The game's remote-user box in the pause menu (Menu.SetRemoteUserPanel): the router fills
        /// it once as a game connects, before the peers' names arrive, and the host never learns
        /// the player's (Steam told it). Kept current here while a session runs.
        /// </summary>
        private static void SyncUserBox()
        {
            if (_client == null || !SingletonMonoBehaviour<Menu>.InstExists) return;
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            if (menu.remoteUserPanel == null || !menu.remoteUserPanel.gameObject.activeSelf) return;
            if (menu.localUserText == null || menu.remoteUserText == null) return;
            var local = LocalName;
            var remote = UserBoxRemote;
            if (menu.localUserText.text != local || menu.remoteUserText.text != remote) menu.SetRemoteUserPanel(local, remote);
        }

        /// <summary>The other monarch's name for the game's box: the player (host) or the host (joiner), "--" while none.</summary>
        public static string UserBoxRemote
        {
            get
            {
                if (_conn == null || _conn.Peer < 0) return "--";
                var info = PeerInfoOf(Role == SessionRole.Host ? _conn.Peer : 0);
                return info != null && info.Named ? info.Name : "--";
            }
        }

        // ---- the overlay's snapshot ----------------------------------------------------------------

        /// <summary>Everything the network overlay shows, as numbers and enums; no address can be in it.</summary>
        internal static OverlaySnapshot OverlaySnapshot()
        {
            var s = new OverlaySnapshot
            {
                Role = Role == SessionRole.Host ? "HOST" : Role == SessionRole.Watcher ? "WATCHER" : "PLAYER",
                DirectAvailable = DirectSetting.Available,
                ShowsDirect = ShowsDirect,
                ModVersion = PatchTag,
                NetVersion = NetVersion,
                Platform = LocalPlatform,
                RelayHost = NetOverlayText.RelayHostOf(RelayUrl),
            };
            if (_client == null || _conn == null) return s;
            var stats = Stats;
            s.RelayRttMs = stats.RelayRttMs;
            var transport = _conn.Transport;
            var gamePeer = _conn.Peer;
            s.GamePeer = gamePeer >= 0 && (Role != SessionRole.Host || State == SessionState.Connected);
            foreach (var info in ConnectedPeers)
            {
                if (info.Role == SessionRole.Client) s.Players++;
                else if (info.Role == SessionRole.Watcher) s.Watchers++;
                s.Peers.Add(OverlayPeerOf(info, transport, stats));
            }
            if (s.GamePeer)
            {
                var link = transport?.Link(gamePeer);
                s.RttMs = PeerRtt(gamePeer, link, stats);
                s.Stale = stats.HeartbeatAge < 0f || stats.HeartbeatAge >= 3f;
                if (s.Stale && s.RttMs >= 0) s.Stale = false; // the direct link still answers
            }
            else
            {
                s.RttMs = stats.RelayRttMs;
            }
            return s;
        }

        private static OverlayPeer OverlayPeerOf(PeerInfo info, NetLinks transport, SessionStats stats)
        {
            var p = new OverlayPeer
            {
                Peer = info.Peer,
                Role = info.Role == SessionRole.Host ? "HOST" : info.Role == SessionRole.Watcher ? "WATCHER" : "PLAYER",
                Name = info.Name,
                NetVersion = info.NetVersion,
                Patch = info.Patch,
                Platform = info.Platform,
                HasInfo = info.HasInfo,
            };
            var link = transport?.Link(info.Peer);
            p.Path = transport != null && transport.SendsDirect(info.Peer) ? 2 : 1;
            p.RttMs = PeerRtt(info.Peer, link, stats);
            if (link != null)
            {
                p.PeerOnDirect = link.PeerOnDirect;
                p.ToDirect = link.Stats.SwitchesToDirect;
                p.ToRelay = link.Stats.SwitchesToRelay;
                var age = link.LastReceiveAgeMs;
                p.LastReceiveSeconds = age < 0 ? -1 : age / 1000.0;
                switch (link.DirectState)
                {
                    case DirectState.Opening:
                    case DirectState.Confirming:
                        p.State = "trying direct";
                        break;
                    case DirectState.Dead:
                        if (p.Path != 2 && !string.IsNullOrEmpty(link.DirectEndReason)) p.State = "direct ended " + link.DirectEndReason;
                        break;
                }
            }
            else
            {
                p.PeerOnDirect = false;
            }
            var direct = transport?.Direct(info.Peer);
            if (direct != null && direct.Pair.Valid) p.DirectWords = direct.Pair.Words;
            var history = _sampler.Get(info.Peer);
            if (history != null)
            {
                p.Rtt = history.Rtt.Stats();
                p.OutRate = history.OutRate.Last;
                p.InRate = history.InRate.Last;
                p.Resent = history.ResentInWindow;
                var count = history.Rtt.Count;
                p.Graph = new double[count];
                p.GraphPath = new int[count];
                for (var i = 0; i < count; i++)
                {
                    p.Graph[i] = history.Rtt[i];
                    p.GraphPath[i] = (int)history.Path[i];
                }
            }
            else
            {
                p.Rtt = new RingStats { Min = double.NaN, Max = double.NaN, Average = double.NaN, Variation = double.NaN };
            }
            return p;
        }
    }
}
