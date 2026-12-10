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
using UnityEngine;

namespace K2C.Mod.Net
{
    public enum SessionState
    {
        /// <summary>No session.</summary>
        Idle,
        /// <summary>Opening the relay connection and waiting for the room.</summary>
        Connecting,
        /// <summary>Host: the room exists and the game hosts; no client is playing yet.</summary>
        Hosting,
        /// <summary>Client or watcher: in the room; the game's own join flow is running.</summary>
        Joining,
        /// <summary>Host: a client has caught up. Client: playing in the host's world. Watcher: watching it.</summary>
        Connected,
        /// <summary>Watcher: in the room, waiting until a player has joined the host's world.</summary>
        Waiting,
        /// <summary>The last session failed or ended unexpectedly; see <see cref="Session.LastError"/>.</summary>
        Failed,
    }

    public enum SessionRole
    {
        None,
        Host,
        /// <summary>The playing client (player two).</summary>
        Client,
        /// <summary>A third participant who watches the host's world and cannot act on it.</summary>
        Watcher,
    }

    /// <summary>What a joining player wants (docs/port/multiplayer.md, "Watching").</summary>
    public enum JoinIntent
    {
        /// <summary>Play; a room with its player already fails with <c>room_full</c>.</summary>
        Play,
        /// <summary>Watch (also before a player is there: the watcher waits).</summary>
        Watch,
        /// <summary>Play; when the room has its player, raise <see cref="Session.WatchOffered"/> and wait for an answer.</summary>
        PlayOrAsk,
    }

    /// <summary>Counters for diagnostics (automation <c>net_state</c>).</summary>
    public struct SessionStats
    {
        public double RelayRttMs;
        public long BytesSent, BytesReceived, FramesSent, FramesReceived;
        public long MessagesSent, MessagesReceived, MessagesDropped, PacketsSent, PacketsReceived;
        /// <summary>Watcher: game messages its game wanted to send and the mod withheld.</summary>
        public long MessagesWithheld;
        /// <summary>Seconds since the game's router last got a heartbeat answer; -1 when not applicable.</summary>
        public float HeartbeatAge;
        /// <summary>The router's own heartbeat round trip in milliseconds; -1 when not applicable.</summary>
        public float HeartbeatRttMs;
    }

    /// <summary>
    /// Online co-op through the K2C relay: the public API for menus (and automation). Call
    /// everything from Unity's main thread. Hosting needs a running game (the world to share);
    /// joining starts the game's own join flow from a running game or from the title screen.
    /// </summary>
    public static partial class Session
    {
        /// <summary>
        /// The patch's protocol version: the version of the mod's own frames on the relay, the
        /// "m" part of the compatibility tag. Two builds play together only with the same number
        /// (k2c/version.py PROTOCOL_VERSION must equal it; a unit test compares the two).
        /// </summary>
        public const int ModNetVersion = 1;

        /// <summary>
        /// <see cref="ModNetVersion"/>, or in a test instance (automation on) the number in
        /// K2C_NET_VERSION, which lets the rig put two "different patches" in one room.
        /// </summary>
        public static int NetVersion => ModEnv.NetVersionOverride ?? ModNetVersion;

        /// <summary>The patch version as sent in the handshake (docs/port/relay-client-needs.md 1).</summary>
        public static string PatchTag => RelayProtocol.CleanTag(ModEnv.ModVersion) ?? "unknown";
        /// <summary>Address the game's join flow is given; the ConnectToIP hook recognises it.</summary>
        public const string ConnectMarker = "k2c-relay";
        /// <summary>The game supports exactly two players; a room also holds one watcher (WatchRules.RoomPeers).</summary>
        public const int MaxPlayers = 2;

        private const float HostStartTimeout = 15f;
        private const float JoinTimeout = 240f;
        // A host without the ROLE frames (an earlier build of the same m1 tag) never answers one.
        private const float RoleReplyTimeout = 10f;
        /// <summary>
        /// Host: how long a peer given the player's place may take to connect its game (the
        /// hello its join flow sends at the connect step: leaving its own world and loading).
        /// </summary>
        internal static readonly float PendingHelloTimeout = ReadSeconds("K2C_NET_PENDING_TIMEOUT", 120f, 5f, 600f);

        // A test knob (the rig sets it to see the timeout without waiting two minutes; in a
        // browser the page's config gives it). No Android property: there it stays the default.
        private static float ReadSeconds(string variable, float fallback, float min, float max)
        {
            try
            {
                var text = ModEnv.Get(variable, null);
                if (!string.IsNullOrEmpty(text) &&
                    float.TryParse(text, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out var value))
                    return Mathf.Clamp(value, min, max);
            }
            catch (Exception)
            {
                // no environment access: the default
            }
            return fallback;
        }

        private static RelayClient _client;
        private static RelayConnection _conn;
        private static bool _awaitGameHost;
        // The game's own hosting routine (the menu's "allow joining") is waiting for its lobby.
        private static bool _gameAwaitsLobby;
        // That routine must be told the lobby failed; done on the next frame.
        private static bool _lobbyFailPending;
        // The player switched hosting off (or pressed disconnect) in the game's menu.
        private static bool _stopRequested;
        private static float _deadline;
        private static bool _gameHosting;
        private static bool _gameJoinStarted;
        private static bool _sawJoinFlow; // the game's JoiningGame program state was reached
        private static bool _ending;
        private static bool _leaving;
        private static int _pendingPeer = -1;
        private static bool _pendingHello;
        private static float _pendingSince;
        private static uint _sampleSeq;
        private static SessionStats _lastStats;
        private static WatchFeed _feed;               // host: the watching peer, if any
        private static JoinIntent _intent;
        private static bool _offerPending;            // asked whether to watch instead
        private static bool _watchStartPending;       // watcher: told to join the world
        private static bool _watcherViewApplied;
        private static float _roleDeadline = -1f;     // joining: when to stop waiting for ROLE_REPLY

        public static SessionState State { get; private set; } = SessionState.Idle;
        public static SessionRole Role { get; private set; } = SessionRole.None;
        /// <summary>The room's join code (normalised, e.g. "K7MP3Q"), or null.</summary>
        public static string Code { get; private set; }
        /// <summary>The code as players should see it ("K7M-P3Q"), or null.</summary>
        public static string DisplayCode => Code == null ? null : RelayProtocol.DisplayCode(Code);
        /// <summary>Short stable identifier of the last failure (see RelayProtocol.Errors and docs/port/multiplayer.md).</summary>
        public static string LastError { get; private set; }
        /// <summary>
        /// With a <c>net_mismatch</c> as <see cref="LastError"/>: the host's net tag and patch
        /// version when the relay told them (checked text of at most 32 characters), else null.
        /// </summary>
        public static string LastErrorHostNet { get; private set; }
        public static string LastErrorHostPatch { get; private set; }
        public static string RelayUrl { get; private set; }
        /// <summary>Name the remote player sent, or null.</summary>
        public static string RemoteName { get; private set; }
        /// <summary>Remote players in the game right now (0 or 1; a watcher is not counted).</summary>
        public static int PeerCount => _conn != null && _conn.Peer >= 0 ? 1 : 0;
        /// <summary>Host: watchers in the room (waiting, joining or watching).</summary>
        public static int WatcherCount
        {
            get
            {
                if (_feed == null) return 0;
                var count = 0;
                foreach (var w in _feed.Watchers)
                    if (w.Phase != WatchFeed.Phase.Ended) count++;
                return count;
            }
        }
        /// <summary>Host: the watcher's progress (Waiting, Starting, ..., Live), or "".</summary>
        public static string WatcherPhase
        {
            get
            {
                if (_feed == null) return "";
                foreach (var w in _feed.Watchers)
                    if (w.Phase != WatchFeed.Phase.Ended) return w.Phase.ToString();
                return "";
            }
        }
        internal static WatchFeed Feed => _feed;
        /// <summary>True on a watcher: the hooks keep player two remote and the camera on the host's monarch.</summary>
        public static bool IsWatching => Role == SessionRole.Watcher && _client != null;
        /// <summary>A watch offer is waiting for <see cref="AcceptWatch"/> or <see cref="Leave"/>.</summary>
        public static bool WatchOfferPending => _offerPending;

        /// <summary>(previous, current) after every state change.</summary>
        public static event Action<SessionState, SessionState> StateChanged;
        /// <summary>A request could not even start (no relay known, busy, malformed code, ...); the argument is the error.</summary>
        public static event Action<string> Refused;
        /// <summary>(relay peer id, joined) when a remote player joins or leaves the game.</summary>
        public static event Action<int, bool> PeerChanged;
        /// <summary>A join with <see cref="JoinIntent.PlayOrAsk"/> found the room's player there: offer to watch.</summary>
        public static event Action WatchOffered;
        /// <summary>
        /// Host: the relay turned a joiner away for its version (relay code, the joiner's net
        /// tag, the joiner's patch version; the last two null when not told). Display only.
        /// </summary>
        public static event Action<string, string, string> JoinRefused;
        /// <summary>
        /// A state-hash sample point: on the host when it sends a marker, on the client when the
        /// marker arrives (after every game message the host sent before it). Second argument:
        /// the role of this side.
        /// </summary>
        public static event Action<Framing.SampleKey, SessionRole> SamplePoint;

        /// <summary>
        /// The compatibility tag sent to the relay; peers must present the same. The game version
        /// is the one baked in at build time (ModEnv.GameVersion), so a phone and a PC built from
        /// the same game copy present the same tag.
        /// </summary>
        public static string NetTag => RelayProtocol.NetTag(ModEnv.GameVersion, NetworkBigBoss.NetworkProtocolVersion, NetVersion);

        /// <summary>
        /// The relay to use when none is given: K2C_RELAY / debug.k2c.relay, else the player's
        /// choice, else the build default (RelaySettings); empty when none is known.
        /// </summary>
        public static string DefaultRelayUrl => RelaySettings.Effective;

        public static bool Busy => _client != null;

        // ---- public API ------------------------------------------------------------------------

        /// <summary>Whether a host session could start now; <paramref name="why"/> says why not.</summary>
        public static bool CanHost(out string why)
        {
            why = null;
            if (Busy) why = "busy";
            else if (!RouterReady(out why)) { }
            else if (NetworkBigBoss.IsOnline) why = "already_online";
            else if (ProgramDirector.state != ProgramDirector.State.RunningGame || !ProgramDirector.IsMainSceneActive() ||
                     !SingletonMonoBehaviour<Managers>.InstExists || SingletonMonoBehaviour<Managers>.Inst.game == null ||
                     !SingletonMonoBehaviour<Managers>.Inst.game.InPlayableState)
                why = "game_not_ready";
            return why == null;
        }

        /// <summary>Whether a join could start now; <paramref name="why"/> says why not.</summary>
        public static bool CanJoin(out string why)
        {
            why = null;
            if (Busy) why = "busy";
            else if (!RouterReady(out why)) { }
            else if (NetworkBigBoss.IsOnline) why = "already_online";
            else if (JoinRoute() == null) why = "game_not_ready";
            return why == null;
        }

        /// <summary>Opens a room on the relay and makes the running game host it. False (with LastError) if it cannot start.</summary>
        public static bool Host(string relayUrl = null)
        {
            if (!CanHost(out var why)) return Refuse(why);
            if (!Open(relayUrl, SessionRole.Host)) return false;
            _client.Start(RelayProtocol.HostFrame(NetTag, WatchRules.RoomPeers, PatchTag, _client.Key));
            return true;
        }

        /// <summary>
        /// Joins the room with <paramref name="code"/>: as the player (the game's join flow runs), or
        /// as a watcher (<paramref name="intent"/>). False (with LastError) if it cannot start.
        /// </summary>
        public static bool Join(string relayUrl, string code, JoinIntent intent = JoinIntent.Play)
        {
            var normalized = RelayProtocol.NormalizeCode(code);
            if (!CanJoin(out var why)) return Refuse(why);
            if (!RelayProtocol.IsWellFormedCode(normalized)) return Refuse(RelayProtocol.Errors.RoomNotFound);
            if (!Open(relayUrl, intent == JoinIntent.Watch ? SessionRole.Watcher : SessionRole.Client)) return false;
            _intent = intent;
            Code = normalized;
            _client.Start(RelayProtocol.JoinFrame(NetTag, normalized, PatchTag, _client.Key));
            return true;
        }

        public static bool Join(string code) => Join(null, code);

        /// <summary>Answers a watch offer with yes (<see cref="Leave"/> is the no).</summary>
        public static bool AcceptWatch()
        {
            if (!_offerPending || _conn == null) return false;
            _offerPending = false;
            _intent = JoinIntent.Watch;
            _deadline = Time.realtimeSinceStartup + 30f;
            _conn.SendControl(Framing.Small(Framing.KindRole, Framing.RoleWatch));
            Trace.Log("net: asked to watch instead");
            return true;
        }

        /// <summary>Ends the session the way the game's own "disconnect" does. Safe to call in any state.</summary>
        public static void Leave()
        {
            if (_client == null)
            {
                if (State == SessionState.Failed) SetState(SessionState.Idle);
                return;
            }
            _leaving = true;
            End(null, gameSide: true);
        }

        public static SessionStats Stats
        {
            get
            {
                if (_client == null) return _lastStats;
                var stats = new SessionStats
                {
                    RelayRttMs = _client.RttMs,
                    BytesSent = _client.BytesSent, BytesReceived = _client.BytesReceived,
                    FramesSent = _client.FramesSent, FramesReceived = _client.FramesReceived,
                    HeartbeatAge = -1f, HeartbeatRttMs = -1f,
                };
                if (_conn != null)
                {
                    stats.MessagesSent = _conn.MessagesSent;
                    stats.MessagesReceived = _conn.MessagesReceived;
                    stats.MessagesDropped = _conn.MessagesDropped;
                    stats.PacketsSent = _conn.PacketsSent;
                    stats.PacketsReceived = _conn.PacketsReceived;
                    stats.MessagesWithheld = _conn.MessagesWithheld;
                }
                var router = Router;
                if (router != null && IsAttached && router.lastHeartBeatRecvTime > 0f)
                {
                    stats.HeartbeatAge = Time.unscaledTime - router.lastHeartBeatRecvTime;
                    stats.HeartbeatRttMs = router.lastHeartBeatRTT * 1000f;
                }
                return stats;
            }
        }

        /// <summary>
        /// Host only, with a caught-up client: sends a state-hash marker after everything the game
        /// has sent so far and raises <see cref="SamplePoint"/> here; the client raises it when the
        /// marker arrives. Returns the key, or null when no sample could be taken.
        /// </summary>
        public static Framing.SampleKey? RequestSample()
        {
            if (Role != SessionRole.Host || State != SessionState.Connected || _conn == null || !_conn.IsReady) return null;
            var director = SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst.director : null;
            if (director == null) return null;
            var key = new Framing.SampleKey
            {
                Seq = ++_sampleSeq, Day = director.TotalDaysInReign, Night = director.IsNight, HostTime = Time.time,
                PeerPoolOps = _conn.PeerPoolOpsHandled, HasPeerPoolOps = true,
            };
            _conn.SendControl(Framing.Sample(key), toWatcher: true);
            SamplePoint?.Invoke(key, SessionRole.Host);
            return key;
        }

        // ---- internals: lifecycle --------------------------------------------------------------

        internal static UNetRouter Router => NetworkBigBoss.Instance != null ? NetworkBigBoss.UNetRouter : null;

        /// <summary>True while the game's router polls our connection itself.</summary>
        /// <summary>The connection of a join of ours that the game's join flow is using, else null.</summary>
        internal static RelayConnection JoiningConnection =>
            (Role == SessionRole.Client || Role == SessionRole.Watcher) && State == SessionState.Joining && IsAttached ? _conn : null;

        internal static bool IsAttached
        {
            get
            {
                var router = Router;
                return router != null && _conn != null && ReferenceEquals(router.connection, _conn);
            }
        }

        private static bool RouterReady(out string why)
        {
            why = null;
            if (NetworkBigBoss.Instance == null) why = "game_not_ready";
            else if (NetworkBigBoss.UNetRouter == null) why = "networking_disabled";
            return why == null;
        }

        private static bool Refuse(string why)
        {
            LastError = why;
            Trace.Log("net: refused: " + why);
            try
            {
                Refused?.Invoke(why);
            }
            catch (Exception error)
            {
                Debug.LogException(error);
            }
            return false;
        }

        private static bool Open(string relayUrl, SessionRole role)
        {
            var url = string.IsNullOrEmpty(relayUrl) ? DefaultRelayUrl : relayUrl;
            try
            {
                _client = NewClient(url);
            }
            catch (Exception error)
            {
                Trace.Log("net: bad relay URL '" + RelayClient.SafeUrl(url) + "': " + error.Message);
                return Refuse(string.IsNullOrEmpty(url) ? "no_relay" : RelayProtocol.Errors.BadUrl);
            }
            RelayUrl = _client.Url;
            Role = role;
            Code = null;
            LastError = null;
            LastErrorHostNet = LastErrorHostPatch = null;
            RemoteName = null;
            _awaitGameHost = _gameHosting = _gameJoinStarted = _sawJoinFlow = _ending = _leaving = _pendingHello = false;
            _gameAwaitsLobby = _stopRequested = false;
            _offerPending = _watchStartPending = _watcherViewApplied = false;
            _roleDeadline = -1f;
            _intent = JoinIntent.Play;
            _pendingPeer = -1;
            _sampleSeq = 0;
            ResetPeers();
            _conn = new RelayConnection(_client, role == SessionRole.Host)
            {
                OnControl = OnControl, OnHello = OnHello, OnSample = OnSample, OnDisposed = OnDisposed,
                OnSessionFrame = OnSessionFrame, WithholdGame = role == SessionRole.Watcher, OnPeerFault = OnPeerFault,
                OnLinkEnded = OnLinkEnded,
            };
            var client = _client;
            var options = DirectSetting.Options();
            _conn.Transport = new Direct.NetLinks(role == SessionRole.Host, options, DirectSetting.Factory(options.Announce && options.AllowDirect),
                (peer, data, offset, count) =>
                {
                    // As before the links: handed to the client unless it is closed.
                    client.SendBinary(peer, data, offset, count);
                    return !client.Closed;
                },
                () => client.Open, line => Trace.Log(line));
            _conn.Transport.PathChanged += OnTransportPath;
            _pathLabel.Reset();
            _feed = null;
            if (role == SessionRole.Host)
            {
                _feed = new WatchFeed(_conn);
                _conn.Feed = _feed;
            }
            _deadline = Time.realtimeSinceStartup + RelayClient.ConnectTimeoutMs / 1000f + 10f;
            Trace.Log("net: " + (role == SessionRole.Host ? "hosting" : role == SessionRole.Watcher ? "joining to watch" : "joining") +
                      " through " + RelayUrl + " (net " + NetTag + ")");
            SetState(SessionState.Connecting);
            return true;
        }

        // The one place where the relay socket is chosen: the page's WebSocket in a browser (one
        // thread, pumped per frame by Tick), else ClientWebSocket on background threads.
        private static RelayClient NewClient(string url)
        {
            if (Application.platform == RuntimePlatform.WebGLPlayer)
            {
#if K2C_WEB
                return new RelayClient(url, message => Debug.LogWarning("[k2c-web] " + message),
                                       new PolledRelayTransport(new K2C.Mod.Web.Net.BrowserSocket(), () => Time.realtimeSinceStartupAsDouble));
#else
                Debug.LogError("[k2c-web] this build of the mod has no browser WebSocket (built without K2CTarget=web): co-op cannot connect");
#endif
            }
            return new RelayClient(url, message => Debug.LogWarning("[K2C] " + message));
        }

        private static void SetState(SessionState next)
        {
            var previous = State;
            if (previous == next) return;
            State = next;
            if (next == SessionState.Idle) Role = SessionRole.None;
            Trace.Log("net: " + previous + " -> " + next + (next == SessionState.Failed ? " (" + LastError + ")" : ""));
            try
            {
                StateChanged?.Invoke(previous, next);
            }
            catch (Exception error)
            {
                Debug.LogException(error);
            }
        }

        private static void RaisePeer(int peer, bool joined)
        {
            try
            {
                PeerChanged?.Invoke(peer, joined);
            }
            catch (Exception error)
            {
                Debug.LogException(error);
            }
        }

        /// <summary>
        /// Ends the session. <paramref name="error"/> null means a requested end. With
        /// <paramref name="gameSide"/> the game is taken through its own disconnect handling.
        /// </summary>
        private static void End(string error, bool gameSide)
        {
            if (_client == null || _ending) return;
            _ending = true;
            var client = _client;
            var conn = _conn;
            if (error != null && LastError == null) LastError = error;
            if (gameSide)
            {
                try
                {
                    var router = Router;
                    if (router != null)
                    {
                        if (Role == SessionRole.Host && router.IsHost())
                        {
                            // As the game's own menu does when the host stops: the router handles
                            // its side and disposes the connection.
                            NetworkBigBoss.Instance.Disconnect(null);
                        }
                        else if ((Role == SessionRole.Client || Role == SessionRole.Watcher) && router.IsClient() &&
                                 ReferenceEquals(router.connection, conn))
                        {
                            // A lost host is not a disconnect the player asked for: during the
                            // join flow this signals ForceDisconnect so the flow stops at once.
                            router.Disconnect(null, _leaving);
                        }
                    }
                }
                catch (Exception failure)
                {
                    Debug.LogException(failure);
                }
            }
            _lastStats = Stats;
            // Watchers are told why before the room closes under them.
            _feed?.EndAll(Framing.EndHostStopped, waitingToo: true);
            _offerPending = _watchStartPending = false;
            if (_gameAwaitsLobby)
            {
                _gameAwaitsLobby = false;
                _lobbyFailPending = true;
            }
            // Direct connections are freed and the links closed (LEND) while the relay still carries them.
            try
            {
                conn?.Transport?.Shutdown(tellPeers: true);
            }
            catch (Exception failure)
            {
                Debug.LogException(failure);
            }
            conn?.Kill();
            client.Close();
            var hadPeer = conn != null && conn.Peer >= 0;
            _client = null;
            _conn = null;
            _feed = null;
            _awaitGameHost = false;
            _ending = false;
            _sampler.Clear();
            if (hadPeer) RaisePeer(conn.Peer, false);
            SteamHooks.RemoteName = "--";
            if (error == null)
            {
                SetState(SessionState.Idle);
            }
            else
            {
                SetState(SessionState.Failed);
            }
        }

        /// <summary>Per frame, from the bootstrap object.</summary>
        internal static void Tick()
        {
            FrameThrottle.Tick();
            Ui.NetPanel.Tick();
            Cheats.CheatRunner.Tick();
            if (_lobbyFailPending)
            {
                _lobbyFailPending = false;
                try
                {
                    // The hosting routine's own "lobby creation failed" path: it returns false and
                    // the menu shows hosting as off.
                    Router?.SteamCreateLobbyFailed();
                }
                catch (Exception error)
                {
                    Debug.LogException(error);
                }
            }
            // Browser: the relay sockets are read and written here (closing ones too); nothing
            // happens for the threaded sockets of the other platforms.
            RelayClient.PumpAll();
            if (_client == null) return;
            if (_conn != null && !IsAttached) _conn.Pump(false);
            if (_client == null) return;
            UpdatePathLabel();
            TickPeers();
            var now = Time.realtimeSinceStartup;
            var router = Router;
            if (router == null)
            {
                End("game_not_ready", gameSide: false);
                return;
            }

            if (Role == SessionRole.Host)
            {
                if (_awaitGameHost && now > _deadline)
                {
                    End("host_failed", gameSide: true);
                    return;
                }
                if (!_gameHosting && router.IsHost() && !_awaitGameHost && Code != null)
                {
                    _gameHosting = true;
                    SetState(SessionState.Hosting);
                }
                if (_gameHosting && !router.IsHost())
                {
                    // The game stopped hosting: the player switched it off in the menu, or the
                    // game did by itself (e.g. its heartbeat timed out).
                    End(_stopRequested ? null : "disconnected", gameSide: false);
                    return;
                }
                // A switch-off the player cancelled (the game asks before dropping a client).
                if (_stopRequested && _gameHosting && router.IsHost() && !Menu.IsMenuShown) _stopRequested = false;
                if (_pendingPeer >= 0 && _pendingHello) TryAttach();
                if (_pendingPeer >= 0 && !_pendingHello && now - _pendingSince > PendingHelloTimeout)
                {
                    // Accepted to play but its game never connected: the place goes to the next.
                    Debug.LogWarning("[K2C] net: peer " + _pendingPeer + " was given the player's place but did not connect within " +
                                     PendingHelloTimeout + " s");
                    RefusePeer(_pendingPeer);
                }
                if (_gameHosting)
                {
                    var connected = _conn != null && _conn.Peer >= 0 && router.HasClientCaughtUp();
                    if (connected && State == SessionState.Hosting) SetState(SessionState.Connected);
                    else if (!connected && State == SessionState.Connected)
                    {
                        SetState(SessionState.Hosting);
                        _feed?.EndAll(Framing.EndPlayerLeft); // there is no stream to watch any more
                    }
                    // A watcher joins the world once the player has, and while the world takes joins.
                    if (State == SessionState.Connected && _feed != null && NetworkBigBoss.Instance.joinAvailable)
                        _feed.StartWaiting();
                }
                _feed?.Tick();
            }
            else if (Role == SessionRole.Client || Role == SessionRole.Watcher)
            {
                if (State == SessionState.Connecting && _roleDeadline > 0f && now > _roleDeadline && !_offerPending)
                {
                    // No answer: a host without roles. It takes a player as before, but no watcher.
                    _roleDeadline = -1f;
                    if (_intent == JoinIntent.Watch)
                    {
                        End("watch_failed", gameSide: false);
                        return;
                    }
                    Trace.Log("net: the host did not answer the role request; joining as the player");
                    Role = SessionRole.Client;
                    _conn.WithholdGame = false;
                    StartGameJoin();
                    if (_client == null) return;
                }
                if (_watchStartPending && JoinRoute() != null)
                {
                    _watchStartPending = false;
                    StartGameJoin();
                    if (_client == null) return;
                }
                else if (_watchStartPending && now > _deadline)
                {
                    End("game_not_ready", gameSide: false); // this game never got to a point where it could join
                    return;
                }
                if (State == SessionState.Joining)
                {
                    var inJoinFlow = ProgramDirector.state == ProgramDirector.State.JoiningGame;
                    if (inJoinFlow) _sawJoinFlow = true;
                    if (router.IsClient() && router.HasClientCaughtUp() && ClientPlaying())
                        SetState(SessionState.Connected);
                    else if (_sawJoinFlow && !inJoinFlow)
                        End("join_failed", gameSide: true); // the game gave up its join flow
                    else if (now > _deadline && !CatchupWait.Progressing(_conn, now))
                        End("join_timeout", gameSide: true); // a slow host's catch-up may run past it while it keeps coming
                }
                if (Role == SessionRole.Watcher && State == SessionState.Connected && !_watcherViewApplied)
                {
                    _watcherViewApplied = WatcherView.Apply();
                    if (_watcherViewApplied)
                        _conn?.SendControl(Framing.Small(Framing.KindWatching, Framing.WatchingPlaying));
                }
            }
            if (_stopRequested && Role == SessionRole.Host && !_gameHosting && !_gameAwaitsLobby && State == SessionState.Connecting)
            {
                End(null, gameSide: false); // switched off while the room was still opening
                return;
            }
            if (State == SessionState.Connecting && now > _deadline && !_awaitGameHost)
                End(RelayProtocol.Errors.Timeout, gameSide: false);
        }

        /// <summary>The application is quitting.</summary>
        internal static void Shutdown()
        {
            if (_client == null) return;
            _leaving = true;
            End(null, gameSide: false);
        }

        private static bool ClientPlaying()
        {
            if (!SingletonMonoBehaviour<Managers>.InstExists) return false;
            var game = SingletonMonoBehaviour<Managers>.Inst.game;
            return game != null && ProgramDirector.state == ProgramDirector.State.JoiningGame &&
                   game.state == Game.State.NetworkClientPlaying;
        }

        // ---- internals: relay events -----------------------------------------------------------

        private static void OnControl(RelayClient.Item item)
        {
            switch (item.Kind)
            {
                case RelayClient.ItemKind.Hosted:
                    if (Role != SessionRole.Host) return;
                    Code = item.Code;
                    SetStun(item.Stun);
                    Trace.Log("net: room " + DisplayCode + " is open");
                    if (_gameAwaitsLobby) FinishLobbyForGame();
                    else StartGameHosting();
                    break;
                case RelayClient.ItemKind.Joined:
                    if (Role != SessionRole.Client && Role != SessionRole.Watcher) return;
                    Trace.Log("net: joined room " + DisplayCode + " as peer " + item.Peer + "; asking to " +
                              (_intent == JoinIntent.Watch ? "watch" : "play"));
                    SetStun(item.Stun);
                    _conn.SetPeer(0);
                    // The host says whether we play or watch (ROLE_REPLY, OnSessionFrame).
                    _conn.SendControl(Framing.Small(Framing.KindRole, _intent == JoinIntent.Watch ? Framing.RoleWatch : Framing.RolePlay));
                    _roleDeadline = Time.realtimeSinceStartup + RoleReplyTimeout;
                    break;
                case RelayClient.ItemKind.PeerJoined:
                    if (Role != SessionRole.Host) return;
                    Trace.Log("net: peer " + item.Peer + " entered the room");
                    break;
                case RelayClient.ItemKind.PeerLeft:
                    if (Role != SessionRole.Host) return;
                    OnPeerLeft(item.Peer);
                    break;
                case RelayClient.ItemKind.RoomClosed:
                case RelayClient.ItemKind.Error:
                    if (LastError == null && !_leaving)
                    {
                        LastError = item.Error;
                        LastErrorHostNet = item.PeerNet;
                        LastErrorHostPatch = item.PeerPatch;
                    }
                    break;
                case RelayClient.ItemKind.JoinRefused:
                    if (Role != SessionRole.Host) return;
                    Trace.Log("net: the relay turned a joiner away (" + (item.Code ?? "?") + "; its net " + (item.PeerNet ?? "?") +
                              ", patch " + (item.PeerPatch ?? "?") + ")");
                    try
                    {
                        JoinRefused?.Invoke(item.Code, item.PeerNet, item.PeerPatch);
                    }
                    catch (Exception error)
                    {
                        Trace.Once("net.joinrefused", "net: a join-refused listener failed: " + error.Message);
                    }
                    break;
                case RelayClient.ItemKind.Closed:
                    End(_leaving ? null : LastError ?? item.Error ?? RelayProtocol.Errors.ConnectionLost, gameSide: true);
                    break;
            }
        }

        private static void OnHello(int peer, int version, string name)
        {
            // Untrusted: bounded and cleaned on receipt (docs/port/player-names.md).
            name = PlayerNames.Clean(name);
            if (Role == SessionRole.Host && _feed != null && _feed.Owns(peer))
            {
                _feed.SetName(peer, name);
                var first = NoteHello(peer, SessionRole.Watcher, version, name);
                Trace.Log("net: watcher " + peer + " is '" + name + "' (mod net v" + version + ")");
                // A later HELLO is a new name: nothing to answer.
                if (!first) return;
                // Answered like the player's: the watcher shows whose game it watches.
                var local = LocalName;
                _conn.SendTo(peer, Framing.Hello(NetVersion, local));
                _conn.SendTo(peer, InfoFrame());
                NoteHelloSent(local);
                SendCheatStateTo(peer);
                RaiseNews(PeerNewsKind.Joined, PeerInfoOf(peer));
                return;
            }
            if (Role == SessionRole.Host && peer != _pendingPeer && peer != _conn.Peer)
            {
                // A joiner without ROLE frames (an earlier build) says HELLO when its join flow
                // connects: that is a request to play.
                if (_conn.Peer >= 0 || _pendingPeer >= 0) return;
                Trace.Log("net: peer " + peer + " said hello without a role request; taken as the player");
                _pendingPeer = peer;
                _pendingSince = Time.realtimeSinceStartup;
                _conn.SetPending(peer);
            }
            RemoteName = name;
            SteamHooks.RemoteName = RemoteName;
            NoteHello(peer, Role == SessionRole.Host ? SessionRole.Client : SessionRole.Host, version, name);
            Trace.Log("net: peer " + peer + " is '" + RemoteName + "' (mod net v" + version + ")");
            if (Role == SessionRole.Host && peer == _pendingPeer)
            {
                _pendingHello = true;
                TryAttach();
            }
        }

        /// <summary>
        /// Playing client, at a host marker that carries the count: per pool sync id, the net
        /// change of this client's own spawns and despawns the host had not handled yet (see
        /// <see cref="PoolOpLedger"/>). Null otherwise.
        /// </summary>
        public static Dictionary<int, int> PendingPoolOps(Framing.SampleKey key)
        {
            if (Role != SessionRole.Client || _conn == null || !key.HasPeerPoolOps) return null;
            return _conn.PoolOps.Pending(key.PeerPoolOps);
        }

        private static void OnSample(Framing.SampleKey key)
        {
            if (Role != SessionRole.Client && Role != SessionRole.Watcher) return;
            try
            {
                SamplePoint?.Invoke(key, Role);
            }
            catch (Exception error)
            {
                Debug.LogException(error);
            }
        }

        private static void OnDisposed(RelayConnection conn)
        {
            if (conn != _conn || _ending) return;
            // The game ended the connection itself (its disconnect, a failed join, a timeout).
            var error = _leaving || _stopRequested ? null :
                Role != SessionRole.Host && State == SessionState.Joining ? "join_failed" : "disconnected";
            End(error, gameSide: false);
        }

        // ---- internals: host side --------------------------------------------------------------

        // The hosting routine calls SteamPlatformManager.CreateLobby; our hook answers by
        // completing the routine the way the game's lobby callback does (see NetHooks).
        private static void StartGameHosting()
        {
            var router = Router;
            if (router == null || router.IsHost() || router.IsClient())
            {
                End("game_not_ready", gameSide: false);
                return;
            }
            _awaitGameHost = true;
            _deadline = Time.realtimeSinceStartup + HostStartTimeout;
            router.StartHosting.Start();
        }

        /// <summary>
        /// From the CreateLobby hook. Our own hosting request (Host): finish the routine now.
        /// Otherwise the game started hosting by itself (the menu's "allow joining"): open a relay
        /// room for it and finish the routine when the room exists, or fail it. Always handled.
        /// </summary>
        internal static bool CompleteGameHosting()
        {
            if (!_awaitGameHost) return HostForGame();
            _awaitGameHost = false;
            var router = Router;
            Trace.Log("net: the game's hosting routine asked for a lobby; the relay room " + DisplayCode + " stands in for it");
            router.CommonCoreHost();
            return true;
        }

        private static bool HostForGame()
        {
            if (Busy)
            {
                Refuse(Role == SessionRole.Host ? "busy" : "already_online");
                _lobbyFailPending = true;
                return true;
            }
            if (!Open(null, SessionRole.Host))
            {
                _lobbyFailPending = true;
                return true;
            }
            _gameAwaitsLobby = true;
            Trace.Log("net: the game's hosting routine asked for a lobby; opening a relay room for it");
            _client.Start(RelayProtocol.HostFrame(NetTag, WatchRules.RoomPeers, PatchTag, _client.Key));
            return true;
        }

        private static void FinishLobbyForGame()
        {
            _gameAwaitsLobby = false;
            var router = Router;
            if (router == null || router.IsHost() || router.IsClient())
            {
                End("game_not_ready", gameSide: false);
                return;
            }
            Trace.Log("net: relay room " + DisplayCode + " stands in for the lobby");
            router.CommonCoreHost();
        }

        /// <summary>
        /// The player asked the game's menu to stop hosting (or to disconnect). The session then
        /// ends without an error once the game has done so.
        /// </summary>
        internal static void NoteStopRequested()
        {
            if (_client == null) return;
            _stopRequested = true;
            Trace.Log("net: the player asked to stop the session");
        }

        // A client is given to the game (the router's "client connected") only once it said
        // hello, which it does when its own join flow reaches the connect step, and only while
        // the host's game accepts joins. Until then its frames are held back.
        private static void TryAttach()
        {
            var router = Router;
            if (_conn == null || _pendingPeer < 0 || router == null || !router.IsHost()) return;
            if (!NetworkBigBoss.Instance.joinAvailable) return;
            var peer = _pendingPeer;
            _pendingPeer = -1;
            _pendingHello = false;
            if (!ReferenceEquals(router.connection, _conn)) router.connection = _conn;
            _conn.SetPeer(peer);
            var local = LocalName;
            _conn.SendControl(Framing.Hello(NetVersion, local));
            _conn.SendControl(InfoFrame());
            NoteHelloSent(local);
            SendCheatStateTo(peer);
            Trace.Log("net: peer " + peer + " handed to the game");
            INetworkConnection.InvokeServer_OnConnect();
            RaisePeer(peer, true);
            RaiseNews(PeerNewsKind.Joined, Info(peer, SessionRole.Client));
        }

        /// <summary>
        /// A peer broke the framing rules or sent more than may be held for it (RelayConnection).
        /// A joining side ends its session; the host stops listening to that peer and, if it
        /// was the player, lets the game see it leave (the relay keeps it in the room, but it
        /// gets nothing and is heard no more).
        /// </summary>
        private static void OnPeerFault(int peer, string what)
        {
            Debug.LogWarning("[K2C] net: peer " + peer + " broke the protocol (" + what + ")");
            if (Role != SessionRole.Host)
            {
                End(RelayProtocol.Errors.Protocol, gameSide: true);
                return;
            }
            RefusePeer(peer);
        }

        /// <summary>
        /// A peer's link ended on its own (RelayConnection.OnLinkEnded): its peer stopped answering,
        /// its backlog overflowed, or it broke the link rules. An end the session made itself, or one
        /// that comes with the relay's own end, needs nothing here. A joining side has lost its host;
        /// the host lets that peer go as it does a peer that broke the protocol.
        /// </summary>
        private static void OnLinkEnded(int peer, string reason)
        {
            if (_conn == null || reason == null) return;
            if (reason == "closed" || reason == "relay_lost" || reason == "peer_ended:closed")
            {
                Trace.Log("net: link to peer " + peer + " closed (" + reason + ")");
                return;
            }
            Debug.LogWarning("[K2C] net: the link to peer " + peer + " ended (" + reason + ")");
            if (Role != SessionRole.Host)
            {
                var lost = reason == "backlog" || reason == "ack_timeout" || reason == "peer_silent" || reason.StartsWith("peer_ended:", StringComparison.Ordinal);
                End(lost ? RelayProtocol.Errors.ConnectionLost : RelayProtocol.Errors.Protocol, gameSide: true);
                return;
            }
            OnPeerFault(peer, "link:" + reason);
        }

        /// <summary>The STUN servers the relay announced (hosted/joined), unless a test knob overrides them.</summary>
        private static void SetStun(string[] stun)
        {
            var transport = _conn?.Transport;
            if (transport == null) return;
            transport.Options.Stun = DirectSetting.Stun(stun);
        }

        /// <summary>The "Connect directly" switch changed: takes effect at once, also mid-game.</summary>
        internal static void OnDirectSettingChanged(bool on)
        {
            var transport = _conn?.Transport;
            if (transport == null) return;
            Trace.Log("net: connect directly " + (on ? "on" : "off"));
            transport.SetAllowDirect(on, DirectSetting.Factory(on && transport.Options.Announce));
        }

        private static readonly Direct.PathLabel _pathLabel = new Direct.PathLabel();

        /// <summary>The session's links (automation net_path, the network panel), or null.</summary>
        internal static Direct.NetLinks Links => _conn?.Transport;

        /// <summary>
        /// Whether the game's peer (a joiner's host, the host's player) is reached directly, held
        /// steady for the network panel (PathLabel: a switch shows after it lasted 3 s, 10 s apart).
        /// </summary>
        internal static bool ShowsDirect => _conn?.Transport != null && _pathLabel.Direct;

        /// <summary>Per frame: feeds the path label what the game's peer's link uses now.</summary>
        private static void UpdatePathLabel()
        {
            var transport = _conn?.Transport;
            if (transport == null) return;
            var peer = _conn.Peer;
            _pathLabel.Update(peer >= 0 && transport.SendsDirect(peer), transport.Now);
        }

        /// <summary>
        /// Host: stops serving <paramref name="peer"/> in whatever place it has, and has the relay
        /// remove it from the room so its place is free (a relay without the kick op ignores that
        /// and the peer keeps its relay place until it leaves).
        /// </summary>
        private static void RefusePeer(int peer)
        {
            if (_conn == null) return;
            _conn.Ignore(peer);
            if (_feed != null && _feed.Owns(peer))
            {
                _feed.Kick(peer); // the watcher is told why first
            }
            else
            {
                if (_client.Open) _conn.SendTo(peer, Framing.Small(Framing.KindRoleReply, Framing.AnswerFull));
                if (peer == _pendingPeer || peer == _conn.Peer)
                {
                    OnPeerLeft(peer);
                    Trace.Log("net: peer " + peer + " no longer has the player's place");
                }
            }
            _client?.Kick(peer);
        }

        private static void OnPeerLeft(int peer)
        {
            if (_feed != null && _feed.Owns(peer))
            {
                var watcher = PeerInfoOf(peer);
                _feed.Remove(peer);
                _peerInfo.Remove(peer);
                _sampler.Remove(peer);
                if (watcher != null && watcher.Named) RaiseNews(PeerNewsKind.Left, watcher);
                return;
            }
            if (peer == _pendingPeer)
            {
                _pendingPeer = -1;
                _pendingHello = false;
                _conn.ClearPeer(peer);
                _peerInfo.Remove(peer);
                Trace.Log("net: peer " + peer + " left before joining the game");
                return;
            }
            if (_conn.Peer != peer) return;
            var player = PeerInfoOf(peer);
            _peerInfo.Remove(peer);
            _sampler.Remove(peer);
            _conn.ClearPeer(peer);
            SteamHooks.RemoteName = "--";
            RemoteName = null;
            Trace.Log("net: peer " + peer + " left; the game keeps hosting");
            // The router's own handling of a client that went away (the UDP transport raises
            // the same event when its client disconnects); hosting continues.
            INetworkConnection.InvokeServer_OnDisconnect();
            RaisePeer(peer, false);
            if (player != null) RaiseNews(PeerNewsKind.Left, player);
            _feed?.EndAll(Framing.EndPlayerLeft);
            if (State == SessionState.Connected) SetState(SessionState.Hosting);
        }

        // ---- internals: roles and watching ----------------------------------------------------

        private static void OnSessionFrame(int peer, byte[] frame)
        {
            if (frame.Length == 0) return;
            if (frame[0] == Framing.KindInfo) OnInfo(peer, frame);
            else if (Framing.IsCheat(frame[0])) OnCheatFrame(peer, frame);
            else if (Role == SessionRole.Host) OnHostSessionFrame(peer, frame);
            else if (peer == 0) OnJoinerSessionFrame(frame);
        }

        private static void OnHostSessionFrame(int peer, byte[] frame)
        {
            if (Framing.ReadSmall(frame, 0, frame.Length, Framing.KindWatching, out var what, out _))
            {
                if (what == Framing.WatchingPlaying) _feed?.OnWatcherPlaying(peer);
                return;
            }
            if (!Framing.ReadSmall(frame, 0, frame.Length, Framing.KindRole, out var requested, out _)) return;
            // Already placed: a peer keeps the place it was given (a watcher asking to play would
            // otherwise take the player's place while its hello still goes to the watcher list).
            if (peer == _pendingPeer || peer == _conn.Peer || (_feed != null && _feed.Owns(peer)))
                return;
            var playerPresent = _conn.Peer >= 0 || _pendingPeer >= 0;
            var answer = WatchRules.Decide(playerPresent, _feed != null && _feed.HasWatcher, requested);
            Trace.Log("net: peer " + peer + " asks to " + (requested == Framing.RoleWatch ? "watch" : "play") + "; answer " + answer);
            _conn.SendTo(peer, Framing.Small(Framing.KindRoleReply, answer));
            // A peer given a place hears that this host speaks the link layer (direct-path-links.md 7).
            if (answer == Framing.AnswerPlayer || answer == Framing.AnswerWatcher) _conn.Transport?.OfferCaps(peer);
            switch (answer)
            {
                case Framing.AnswerFull:
                    // Nothing for it here; a joiner of this version leaves by itself, the relay
                    // makes sure of it (and frees the room's place for someone else).
                    _conn.Ignore(peer);
                    _client.Kick(peer);
                    break;
                case Framing.AnswerPlayer:
                    _pendingPeer = peer;
                    _pendingHello = false;
                    _pendingSince = Time.realtimeSinceStartup;
                    _conn.SetPending(peer);
                    break;
                case Framing.AnswerWatcher:
                    _feed.Add(peer);
                    if (State == SessionState.Connected && NetworkBigBoss.Instance.joinAvailable) _feed.StartWaiting();
                    break;
            }
        }

        // ---- internals: cheats (docs/port/debug-console.md, "Online") ----------------------------------------

        // The host decides and runs every cheat; the player and a watcher learn the policy from
        // CHEATS and send their console lines as CHEAT. A joiner sends CHEAT only once the host
        // sent CHEATS with "allowed", so a host of an earlier build never gets a frame it does
        // not know (it would count it as a framing error of a watcher).
        private static void OnCheatFrame(int peer, byte[] frame)
        {
            if (Role == SessionRole.Host)
            {
                if (_conn == null) return;
                Cheats.CheatRequester who;
                if (peer == _conn.Peer) who = Cheats.CheatRequester.Player;
                else if (_feed != null && _feed.Owns(peer)) who = Cheats.CheatRequester.Watcher;
                else return; // not in the game (yet): nothing to cheat in, nothing to answer
                if (frame[0] != Framing.KindCheat)
                {
                    _conn.NoteBadFrame(peer, "cheat frame " + frame[0] + " is the host's to send");
                    return;
                }
                if (!Framing.ReadCheatRequest(frame, 0, frame.Length, out var id, out var line))
                {
                    _conn.NoteBadFrame(peer, "malformed or oversized CHEAT (" + frame.Length + " bytes)");
                    return;
                }
                // The limit comes first: requests past it get one "slow down" per window, then nothing.
                switch (Cheats.CheatRunner.Admit(peer))
                {
                    case Cheats.CheatRunner.Admission.Drop:
                        return;
                    case Cheats.CheatRunner.Admission.SlowDown:
                        SendCheatResult(peer, id, (byte)Cheats.CheatStatus.Refused, "Too many commands at once; wait a moment.");
                        return;
                }
                try
                {
                    Cheats.CheatRunner.OnRemoteRequest(peer, who, id, line);
                }
                catch (Exception error)
                {
                    // Never into the message loop: the requester hears that it failed.
                    Debug.LogException(error);
                    SendCheatResult(peer, id, (byte)Cheats.CheatStatus.Failed, "The host could not run that command.");
                }
                return;
            }
            if (peer != 0 || (Role != SessionRole.Client && Role != SessionRole.Watcher)) return;
            try
            {
                if (Framing.ReadSmall(frame, 0, frame.Length, Framing.KindCheats, out var flags, out _))
                    Cheats.CheatPolicy.OnHostFlags(flags);
                else if (Framing.ReadCheatResult(frame, 0, frame.Length, out var resultId, out var status, out var text))
                    Cheats.CheatRunner.OnRemoteResult(resultId, status, text);
            }
            catch (Exception error)
            {
                Debug.LogException(error);
            }
        }

        /// <summary>Joiner: sends a console line to the host. False when there is no host to send it to.</summary>
        internal static bool SendCheatRequest(uint id, string line)
        {
            if (_conn == null || _client == null || !_client.Open || _conn.Peer < 0) return false;
            if (Role != SessionRole.Client && Role != SessionRole.Watcher) return false;
            _conn.SendControl(Framing.CheatRequest(id, line));
            return true;
        }

        /// <summary>Host: what became of a peer's console line.</summary>
        internal static void SendCheatResult(int peer, uint id, byte status, string text)
        {
            if (Role != SessionRole.Host || _client == null || !_client.Open) return;
            var frame = Framing.CheatResult(id, status, text);
            if (_conn != null && peer == _conn.Peer) _conn.SendControl(frame);
            else if (_feed != null && _feed.Owns(peer)) _conn.SendTo(peer, frame);
        }

        /// <summary>Host: whether <paramref name="peer"/> still plays in this game (the client's monarch).</summary>
        internal static bool IsPlayingPeer(int peer) => Role == SessionRole.Host && _conn != null && _conn.Peer == peer && peer >= 0;

        /// <summary>Host: the cheat policy to the player and every watcher (on change, and to each newcomer).</summary>
        internal static void SendCheatState(byte flags)
        {
            if (Role != SessionRole.Host || _client == null || !_client.Open) return;
            var frame = Framing.Small(Framing.KindCheats, flags);
            if (_conn != null && _conn.Peer >= 0) _conn.SendControl(frame);
            if (_feed == null) return;
            foreach (var w in _feed.Watchers)
                if (w.Phase != WatchFeed.Phase.Ended) _conn.SendTo(w.Peer, frame);
        }

        private static void SendCheatStateTo(int peer)
        {
            if (Role != SessionRole.Host || _client == null || !_client.Open) return;
            var frame = Framing.Small(Framing.KindCheats, Cheats.CheatPolicy.WireFlags);
            if (_conn != null && peer == _conn.Peer) _conn.SendControl(frame);
            else _conn?.SendTo(peer, frame);
        }

        private static void OnJoinerSessionFrame(byte[] frame)
        {
            if (Framing.ReadSmall(frame, 0, frame.Length, Framing.KindRoleReply, out var answer, out _))
            {
                _roleDeadline = -1f;
                switch (answer)
                {
                    case Framing.AnswerPlayer:
                        if (State != SessionState.Connecting) return;
                        Role = SessionRole.Client;
                        _conn.WithholdGame = false;
                        StartGameJoin();
                        break;
                    case Framing.AnswerWatcher:
                        if (State != SessionState.Connecting) return;
                        Role = SessionRole.Watcher;
                        _conn.WithholdGame = true;
                        Trace.Log("net: watching room " + DisplayCode + "; waiting for its player");
                        SetState(SessionState.Waiting);
                        break;
                    case Framing.AnswerOfferWatch:
                        if (_intent == JoinIntent.PlayOrAsk)
                        {
                            _offerPending = true;
                            _deadline = Time.realtimeSinceStartup + 120f;
                            Trace.Log("net: the room has its player; offering to watch");
                            try
                            {
                                WatchOffered?.Invoke();
                            }
                            catch (Exception error)
                            {
                                Debug.LogException(error);
                            }
                        }
                        else
                        {
                            End(RelayProtocol.Errors.RoomFull, gameSide: false);
                        }
                        break;
                    default:
                        End(RelayProtocol.Errors.RoomFull, gameSide: false);
                        break;
                }
                return;
            }
            if (Framing.ReadSmall(frame, 0, frame.Length, Framing.KindWatch, out var watchEvent, out var why) && Role == SessionRole.Watcher)
            {
                if (watchEvent == Framing.WatchStart && State == SessionState.Waiting)
                {
                    Trace.Log("net: the host's player has joined; joining the world to watch");
                    _watchStartPending = true;
                    _deadline = Time.realtimeSinceStartup + 60f;
                }
                else if (watchEvent == Framing.WatchEnd)
                {
                    End(Framing.EndError(why) ?? "watch_ended", gameSide: true);
                }
            }
        }

        // ---- internals: client side ------------------------------------------------------------

        private enum JoinPath
        {
            FromGame,
            FromSplash,
            AfterCleanup,
        }

        private static JoinPath? JoinRoute()
        {
            var state = ProgramDirector.state;
            if (SingletonMonoBehaviour<Managers>.InstExists)
            {
                var game = SingletonMonoBehaviour<Managers>.Inst.game;
                if (state == ProgramDirector.State.RunningGame && game != null && game.AcceptsMultiplayerInvites) return JoinPath.FromGame;
            }
            if (state == ProgramDirector.State.ShowingSplash && SingletonMonoBehaviour<Loader>.InstExists) return JoinPath.FromSplash;
            return null;
        }

        // The same branching the game uses when a platform invite is accepted.
        private static void StartGameJoin()
        {
            var route = JoinRoute();
            if (route == null)
            {
                End("game_not_ready", gameSide: false);
                return;
            }
            NetworkBigBoss.Instance.RegisterPendingConnection(ConnectMarker);
            // Before the game's flow starts: from the title screen the program state switch runs
            // the connect step (and with it the ConnectToIP hook) synchronously.
            _gameJoinStarted = true;
            _deadline = Time.realtimeSinceStartup + JoinTimeout;
            switch (route.Value)
            {
                case JoinPath.FromGame:
                {
                    var game = SingletonMonoBehaviour<Managers>.Inst.game;
                    game.blockStateProgression = true;
                    game.JoinRemoteGame();
                    break;
                }
                case JoinPath.FromSplash:
                    SingletonMonoBehaviour<Loader>.Inst.CloseSplashScreens();
                    ProgramDirector.HorribleStateInjection(ProgramDirector.State.JoiningGame);
                    break;
                default:
                    ProgramDirector.HorribleStateInjection(ProgramDirector.State.CleanupBeforeConnect);
                    break;
            }
            Trace.Log("net: the game's join flow started (" + route.Value + ")");
            SetState(SessionState.Joining);
        }

        /// <summary>From the ConnectToIP hook: hands our connection to the router. False when no join of ours is pending.</summary>
        internal static bool ConnectForGame()
        {
            if ((Role != SessionRole.Client && Role != SessionRole.Watcher) || _conn == null || !_gameJoinStarted || _conn.Disposed) return false;
            var router = Router;
            if (router == null) return false;
            // The router's heartbeat check (every 0.1 s, disconnect when the last answer is over
            // 60 s old) runs as soon as it has a ready connection, before the connect handshake
            // restarts its clock. Stopping a hosted session does not clear that clock, so a join
            // more than a minute after this game last hosted a player was dropped at once. Zero is
            // the router's own "no heartbeat yet", as after a client session.
            if (router.lastHeartBeatRecvTime != 0f)
            {
                Trace.Log("net: clearing the heartbeat clock left from an earlier session (" +
                          (Time.unscaledTime - router.lastHeartBeatRecvTime).ToString("0") + " s old)");
                router.lastHeartBeatRecvTime = 0f;
            }
            router.ConnectToIPCustom(_conn);
            _conn.RaiseClientConnectOnPoll = true;
            var local = LocalName;
            _conn.SendControl(Framing.Hello(NetVersion, local));
            NoteHelloSent(local);
            _helloSent = true;
            Trace.Log("net: the game's connect step uses the relay connection");
            return true;
        }
    }
}
