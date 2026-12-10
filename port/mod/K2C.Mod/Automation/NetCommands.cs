// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using Coatsink.Common;
using K2C.Mod.Net;
using UnityEngine;

namespace K2C.Mod.Automation
{
    /// <summary>
    /// Multiplayer commands and events of the automation channel (docs/port/automation.md):
    /// host, join (also to watch), leave, net_state, hash, hash_stream, perturb; events
    /// net_session, net_peer and hash. Main thread only, like the controller.
    /// </summary>
    internal static class NetCommands
    {
        private static Controller _controller;
        private static float _hashInterval;
        private static float _nextHash;
        private static long _localSeq;

        public static void Install(Controller controller)
        {
            _controller = controller;
            Session.StateChanged += OnStateChanged;
            Session.PeerChanged += OnPeerChanged;
            Session.SamplePoint += OnSamplePoint;
            Net.Ui.NetUiCommand.Install(controller.AddPending);
        }

        public static void Uninstall()
        {
            Session.StateChanged -= OnStateChanged;
            Session.PeerChanged -= OnPeerChanged;
            Session.SamplePoint -= OnSamplePoint;
            _controller = null;
        }

        public static bool Handle(Controller controller, IAutomationClient client, Request request)
        {
            switch (request.cmd)
            {
                case "host":
                    Host(controller, client, request);
                    return true;
                case "join":
                    Join(controller, client, request);
                    return true;
                case "leave":
                    Session.Leave();
                    Controller.SendTo(client, new LeaveReply
                    {
                        id = request.id, state = Session.State.ToString(), last_error = Session.LastError ?? "",
                    });
                    return true;
                case "net_state":
                    Controller.SendTo(client, NetState(request.id));
                    return true;
                case "hash":
                    Hash(client, request);
                    return true;
                case "hash_stream":
                    HashStream(client, request);
                    return true;
                case "perturb":
                    if (StateHash.Perturb(request.what, out var detail))
                        Controller.SendTo(client, new PerturbReply { id = request.id, detail = detail });
                    else
                        Controller.FailTo(client, request.id, detail);
                    return true;
                case "rulers_invulnerable":
                    RulersInvulnerable(client, request);
                    return true;
                case "net_test_fps":
                    // Test aid: hold this game to `value` frames per second (0 = off), like a slow device.
                    FrameThrottle.Set(float.IsNaN(request.value) ? 0f : Mathf.Clamp(request.value, 0f, 1000f));
                    Controller.SendTo(client, new PerturbReply { id = request.id, detail = "fps=" + FrameThrottle.Fps });
                    return true;
                default:
                    return false;
            }
        }

        // ---- host / join ------------------------------------------------------------------------

        private static float WaitSeconds(Request request, float fallback) =>
            float.IsNaN(request.wait) || request.wait < 0f ? fallback : Mathf.Min(request.wait, 600f);

        private static void Host(Controller controller, IAutomationClient client, Request request)
        {
            var readyBy = Time.realtimeSinceStartup + WaitSeconds(request, 60f);
            var started = false;
            var deadline = 0f;
            controller.AddPending(() =>
            {
                if (!started)
                {
                    if (!Session.CanHost(out var why))
                    {
                        if (why == "game_not_ready" && Time.realtimeSinceStartup < readyBy) return false;
                        Controller.FailTo(client, request.id, why);
                        return true;
                    }
                    if (!Session.Host(request.relay))
                    {
                        Controller.FailTo(client, request.id, Session.LastError ?? "host_failed");
                        return true;
                    }
                    started = true;
                    deadline = Time.realtimeSinceStartup + 60f;
                    return false;
                }
                switch (Session.State)
                {
                    case SessionState.Hosting:
                    case SessionState.Connected:
                        Controller.SendTo(client, new HostReply
                        {
                            id = request.id, code = Session.Code, display_code = Session.DisplayCode, relay = Session.RelayUrl,
                            net = Session.NetTag, state = Session.State.ToString(),
                        });
                        return true;
                    case SessionState.Failed:
                    case SessionState.Idle:
                        Controller.FailTo(client, request.id, Session.LastError ?? "host_failed");
                        return true;
                }
                if (Time.realtimeSinceStartup < deadline) return false;
                Controller.FailTo(client, request.id, "host did not come up within 60 s (state " + Session.State + ")");
                return true;
            });
        }

        private static void Join(Controller controller, IAutomationClient client, Request request)
        {
            if (string.IsNullOrEmpty(request.code))
            {
                Controller.FailTo(client, request.id, "join needs 'code'");
                return;
            }
            var readyBy = Time.realtimeSinceStartup + WaitSeconds(request, 120f);
            var started = false;
            var skinShownAt = -1f;
            // what: "watch" joins as a watcher; the reply comes when it watches, or when it waits
            // in the room for the host's player (state Waiting).
            var watch = request.what == "watch";
            controller.AddPending(() =>
            {
                if (!started)
                {
                    if (!Session.CanJoin(out var why))
                    {
                        if (why == "game_not_ready" && Time.realtimeSinceStartup < readyBy) return false;
                        Controller.FailTo(client, request.id, why);
                        return true;
                    }
                    if (!Session.Join(request.relay, request.code, watch ? JoinIntent.Watch : JoinIntent.Play))
                    {
                        Controller.FailTo(client, request.id, Session.LastError ?? "join_failed");
                        return true;
                    }
                    started = true;
                    return false;
                }
                switch (Session.State)
                {
                    case SessionState.Connected:
                    case SessionState.Waiting:
                        Controller.SendTo(client, new JoinReply
                        {
                            id = request.id, code = Session.Code, relay = Session.RelayUrl, net = Session.NetTag,
                            state = Session.State.ToString(), remote_name = Session.RemoteName ?? "",
                            program_state = GameView.ProgramState, game_state = GameView.GameState,
                            role = Session.Role.ToString(),
                        });
                        return true;
                    case SessionState.Failed:
                    case SessionState.Idle:
                        Controller.FailTo(client, request.id, Session.LastError ?? "join_failed");
                        return true;
                    default:
                        ConfirmSkinSelect(ref skinShownAt);
                        return false; // the session itself times out a stuck join
                }
            });
        }

        // During a join the game may show the joining player's appearance choice and wait for a
        // button. Automation answers it like a player pressing "select" on the preselected
        // appearance, once the screen has been up for a moment.
        internal static void ConfirmSkinSelect(ref float shownAt)
        {
            // Only inside the join flow: the title screen shows the same selector for single player.
            if (ProgramDirector.state != ProgramDirector.State.JoiningGame || !SingletonMonoBehaviour<Loader>.InstExists)
            {
                shownAt = -1f;
                return;
            }
            var select = SingletonMonoBehaviour<Loader>.Inst._biomeSelect;
            if (select == null || !select.IsShown || select.SkinSelected || select._activeScreen != BiomeSelect.Screen.SkinSelect)
            {
                shownAt = -1f;
                return;
            }
            if (shownAt < 0f)
            {
                shownAt = Time.realtimeSinceStartup;
                return;
            }
            if (Time.realtimeSinceStartup - shownAt < 1.5f) return;
            shownAt = float.MaxValue; // once per showing
            Trace.Log("join: confirming the preselected appearance (" + select._selectedSkin + ") for automation");
            select.StartCoroutine(select.FinishSkinSelectRoutine());
        }

        // Test hook for long unattended sessions: the idle monarchs would otherwise lose their
        // crowns to the night attacks within a few in-game days. Sets the rulers' damage flag the
        // way the game's own debug panel does; on the host the game replicates it to the client.
        private static void RulersInvulnerable(IAutomationClient client, Request request)
        {
            if (!SingletonMonoBehaviour<Managers>.InstExists || SingletonMonoBehaviour<Managers>.Inst.kingdom == null)
            {
                Controller.FailTo(client, request.id, "no level is loaded");
                return;
            }
            var on = float.IsNaN(request.value) || request.value != 0f;
            var kingdom = SingletonMonoBehaviour<Managers>.Inst.kingdom;
            var count = 0;
            foreach (var player in new[] { kingdom.playerOne, kingdom.playerTwo })
            {
                if (player == null) continue;
                var damageable = player.GetComponent<Damageable>();
                if (damageable == null) continue;
                damageable.invulnerable = on;
                count++;
            }
            Trace.Log("automation: rulers invulnerable = " + on + " (" + count + " rulers)");
            Controller.SendTo(client, new PerturbReply { id = request.id, detail = "invulnerable=" + on + " rulers=" + count });
        }

        // ---- state ------------------------------------------------------------------------------

        // The platforms the port's builds run on (desktop rig, Android, browser).
        private static readonly RuntimePlatform[] PortPlatforms =
        {
            RuntimePlatform.WindowsPlayer, RuntimePlatform.OSXPlayer, RuntimePlatform.LinuxPlayer,
            RuntimePlatform.Android, RuntimePlatform.WebGLPlayer,
        };

        private static NetStateReply NetState(int id)
        {
            var stats = Session.Stats;
            var router = Session.Router;
            var reply = new NetStateReply
            {
                id = id, role = Session.Role.ToString(), state = Session.State.ToString(), code = Session.Code ?? "",
                last_error = Session.LastError ?? "", relay = Session.RelayUrl ?? "", net = SafeNetTag(),
                peers = Session.PeerCount, remote_name = Session.RemoteName ?? "", allowed_platforms = "",
                relay_rtt_ms = stats.RelayRttMs, bytes_sent = stats.BytesSent, bytes_received = stats.BytesReceived,
                frames_sent = stats.FramesSent, frames_received = stats.FramesReceived,
                messages_sent = stats.MessagesSent, messages_received = stats.MessagesReceived,
                messages_dropped = stats.MessagesDropped, packets_sent = stats.PacketsSent,
                packets_received = stats.PacketsReceived, heartbeat_age = stats.HeartbeatAge,
                heartbeat_rtt_ms = stats.HeartbeatRttMs, hash_streaming = _hashInterval > 0f, hash_interval = _hashInterval,
            };
            try
            {
                if (router != null)
                {
                    reply.online = router.IsOnline();
                    reply.is_host = router.IsHost();
                    reply.is_client = router.IsClient();
                    reply.caught_up = router.HasClientCaughtUp();
                }
                // Exercises the patched allow-list the way the host checks a joining player, for
                // every platform the port runs on.
                var boss = NetworkBigBoss.Instance;
                if (boss != null)
                {
                    var allowed = new System.Text.StringBuilder();
                    foreach (var platform in PortPlatforms)
                    {
                        if (!boss.AllowedMultiplayerPlatform(platform)) continue;
                        if (allowed.Length > 0) allowed.Append(',');
                        allowed.Append(platform);
                    }
                    reply.allowed_platforms = allowed.ToString();
                    reply.allows_android = boss.AllowedMultiplayerPlatform(RuntimePlatform.Android);
                    reply.allows_web = boss.AllowedMultiplayerPlatform(RuntimePlatform.WebGLPlayer);
                }
            }
            catch (Exception)
            {
                // networking not set up yet
            }
            WatchState(reply, stats);
            return reply;
        }

        private static void WatchState(NetStateReply reply, SessionStats stats)
        {
            reply.watchers = Session.WatcherCount;
            reply.watcher_phase = Session.WatcherPhase;
            reply.watcher_name = "";
            reply.messages_withheld = stats.MessagesWithheld;
            reply.despawns_left_to_stream = WatcherView.DespawnsLeftToStream;
            reply.watch_offer = Session.WatchOfferPending;
            var feed = Session.Feed;
            if (feed != null)
            {
                foreach (var w in feed.Watchers)
                {
                    if (w.Phase == WatchFeed.Phase.Ended) continue;
                    reply.watcher_name = w.Name;
                    reply.watcher_bytes_sent = w.BytesSent;
                    reply.watcher_messages_copied = w.MessagesCopied;
                    reply.watcher_max_queue = w.MaxQueueBytes;
                    reply.watcher_upstream_dropped = w.UpstreamDropped;
                    break;
                }
            }
            reply.camera_target = reply.input_target = "";
            try
            {
                if (!SingletonMonoBehaviour<Managers>.InstExists) return;
                var managers = SingletonMonoBehaviour<Managers>.Inst;
                var kingdom = managers.kingdom;
                if (kingdom == null) return;
                if (kingdom.playerOne != null) reply.p1_x = kingdom.playerOne.transform.position.x;
                var second = kingdom.playerTwo;
                if (second != null)
                {
                    reply.p2_x = second.transform.position.x;
                    reply.p2_active = second.gameObject.activeInHierarchy;
                    reply.p2_local_authority = second.hasLocalAuthority;
                    var sync = second.GetComponent<PositionSync>();
                    reply.p2_sends_sync = sync != null && sync.shouldSendSync;
                }
                if (SingletonMonoBehaviour<CameraMarshaller>.InstExists)
                {
                    var targets = SingletonMonoBehaviour<CameraMarshaller>.Inst.GetCamera(0)?.cameraTargets;
                    if (targets != null && targets.Length > 0 && targets[0] != null) reply.camera_target = targets[0].name;
                }
                if (managers.game != null && managers.game._currentControllable is Component input) reply.input_target = input.name;
            }
            catch (Exception)
            {
                // the world is being built or torn down
            }
        }

        private static string SafeNetTag()
        {
            try
            {
                return Session.NetTag;
            }
            catch (Exception)
            {
                return "";
            }
        }

        // ---- hashes -----------------------------------------------------------------------------

        private static void Hash(IAutomationClient client, Request request)
        {
            var result = StateHash.Compute();
            if (result == null)
            {
                Controller.FailTo(client, request.id, "no level is loaded");
                return;
            }
            Controller.SendTo(client, new HashReply
            {
                id = request.id, role = Session.Role.ToString(), hash = result.Hash, day = GameView.Day,
                night = GameView.Night, clock = GameView.Clock, components = result.Components,
                diagnostics = result.Diagnostics,
            });
        }

        private static void HashStream(IAutomationClient client, Request request)
        {
            var interval = request.interval;
            if (float.IsNaN(interval) || interval < 0f || interval > 3600f)
            {
                Controller.FailTo(client, request.id, "hash_stream needs 'interval' in seconds (0 stops, at most 3600)");
                return;
            }
            _hashInterval = interval > 0f ? Mathf.Max(interval, 0.05f) : 0f;
            _nextHash = Time.realtimeSinceStartup + _hashInterval;
            Controller.SendTo(client, new HashStreamReply { id = request.id, interval = _hashInterval });
        }

        public static void Tick()
        {
            if (_hashInterval <= 0f || Time.realtimeSinceStartup < _nextHash) return;
            _nextHash = Time.realtimeSinceStartup + _hashInterval;
            if (Session.Role == SessionRole.Host && Session.State == SessionState.Connected)
            {
                Session.RequestSample(); // the host's own sample arrives through OnSamplePoint
                return;
            }
            if (Session.Role == SessionRole.Client || Session.Role == SessionRole.Watcher) return; // they sample at the host's markers
            var key = new Framing.SampleKey
            {
                Seq = (uint)++_localSeq, Day = GameView.Day, Night = GameView.Night, HostTime = Time.time,
            };
            Emit(key, "local");
        }

        private static void OnSamplePoint(Framing.SampleKey key, SessionRole role) =>
            Emit(key, role == SessionRole.Host ? "host" : role == SessionRole.Watcher ? "watcher" : "client");

        private static void Emit(Framing.SampleKey key, string role)
        {
            if (_controller == null) return;
            var result = StateHash.Compute(Session.PendingPoolOps(key));
            if (result == null) return;
            _controller.BroadcastEvent(new HashEvent
            {
                role = role, seq = key.Seq, day = key.Day, night = key.Night, host_time = key.HostTime,
                hash = result.Hash, components = result.Components, diagnostics = result.Diagnostics,
                frame = Time.frameCount, realtime = Time.realtimeSinceStartup,
            });
        }

        // ---- events -----------------------------------------------------------------------------

        private static void OnStateChanged(SessionState previous, SessionState state)
        {
            _controller?.BroadcastEvent(new NetSessionEvent
            {
                previous = previous.ToString(), state = state.ToString(), role = Session.Role.ToString(),
                code = Session.Code ?? "", error = state == SessionState.Failed ? Session.LastError ?? "" : "",
                frame = Time.frameCount,
            });
        }

        private static void OnPeerChanged(int peer, bool joined)
        {
            _controller?.BroadcastEvent(new NetPeerEvent
            {
                peer = peer, joined = joined, name = joined ? Session.RemoteName ?? "" : "", frame = Time.frameCount,
            });
        }
    }
}
