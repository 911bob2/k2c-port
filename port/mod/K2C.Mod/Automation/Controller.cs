// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.IO;
using Coatsink.Common;
using UnityEngine;

namespace K2C.Mod.Automation
{
    /// <summary>
    /// Main-thread half of the automation channel: authenticates clients, runs commands against
    /// the game, and turns game changes into events. Everything here runs inside the bootstrap
    /// object's Update, so it may touch the game freely.
    /// </summary>
    public sealed class Controller
    {
        public const int Protocol = 1;
        private const int MaxLogEvents = 100;

        private readonly IAutomationTransport _server;
        private readonly Gate _gate;
        private readonly List<Func<bool>> _pending = new List<Func<bool>>();
        private readonly object _logLock = new object();
        private readonly Queue<LogErrorEvent> _logEvents = new Queue<LogErrorEvent>();
        private int _logEventsSent;
        private int _errorsLogged;
        private int _exceptionsLogged;
        private string _lastProgramState;
        private string _lastGameState;
        private int _lastDay = -1;
        private bool _quitRequested;
        private bool _freshBeforeLoad;

        /// <summary>
        /// Starts the channel for a gate value (see <see cref="Gate"/>). Returns null, and logs
        /// why, when the value is not usable or asks for no listener.
        /// </summary>
        public static Controller TryCreate(string gateValue)
        {
            // On Android the value is a system property, which every app can read, and in a
            // browser it comes from the page, which every script on the page can read: only the
            // hashed form is taken there.
            var web = Application.platform == RuntimePlatform.WebGLPlayer;
            var gate = Gate.Parse(gateValue, Application.platform == RuntimePlatform.Android || web, out var problem);
            if (gate == null)
            {
                Debug.LogError("[K2C] automation stays off: " + problem);
                return null;
            }
            if (gate.Port == 0)
            {
                Trace.Log("automation: the gate names no port; not listening");
                return null;
            }
            if (web) return TryCreateWeb(gate);
            var server = new Server(gate.Port);
            try
            {
                server.Start();
            }
            catch (Exception error)
            {
                Debug.LogError("[K2C] automation could not listen on 127.0.0.1:" + gate.Port + ": " + error.Message);
                return null;
            }
            Trace.Log("automation listening on 127.0.0.1:" + gate.Port + (gate.Hashed ? " (token given as a hash)" : ""));
            return new Controller(server, gate);
        }

        // The browser cannot listen: the game dials the runner (DialTransport) through the page's
        // WebSocket, which only the web build of the mod has.
        private static Controller TryCreateWeb(Gate gate)
        {
#if K2C_WEB
            var transport = new DialTransport(gate.Port, () => new K2C.Mod.Web.Net.BrowserSocket(),
                                              () => Time.realtimeSinceStartupAsDouble, message => Debug.Log("[k2c-web] " + message));
            Trace.Log("automation: dialling the runner at " + transport.Url + " (token given as a hash)");
            return new Controller(transport, gate);
#else
            Debug.LogError("[k2c-web] automation stays off: this build of the mod has no browser WebSocket (built without K2CTarget=web)");
            return null;
#endif
        }

        /// <summary>The running controller, or null while automation is off.</summary>
        public static Controller Current { get; private set; }

        private Controller(IAutomationTransport server, Gate gate)
        {
            _server = server;
            _gate = gate;
            Application.logMessageReceivedThreaded += OnLog;
            Current = this;
            RegisterBuiltinExtensions();
            NetCommands.Install(this);
        }

        public void Stop()
        {
            NetCommands.Uninstall();
            if (Current == this) Current = null;
            Application.logMessageReceivedThreaded -= OnLog;
            _server.Stop();
        }

        /// <summary>Sends an already serialized event line to every authenticated client.</summary>
        internal void BroadcastRaw(string line) => _server.Broadcast(line);

        /// <summary>Work polled once per frame until it returns true (slow commands).</summary>
        internal void AddPending(Func<bool> step) => _pending.Add(step);

        internal void BroadcastEvent(object message) => Broadcast(message);

        internal static void SendTo(IAutomationClient client, object message) => Send(client, message);

        internal static void FailTo(IAutomationClient client, int id, string error) => Fail(client, id, error);

        // Built-in example of an extension command (and the test of the registry): replies on the
        // next frame with the length of the raw request line and emits an "ext_ping" event.
        private void RegisterBuiltinExtensions()
        {
            MemoryReport.Register();
            TextReport.Register();
            Extensions.Register("ext_ping", (line, reply) =>
            {
                var length = line.Length;
                _pending.Add(() =>
                {
                    Extensions.Emit("ext_ping", "{\"line_length\":" + length + "}");
                    reply("{\"line_length\":" + length + ",\"frame\":" + Time.frameCount + "}", null);
                    return true;
                });
                return true;
            });
        }

        // A command registered through Extensions. The reply goes out when the handler calls back.
        private static bool HandleExtension(IAutomationClient client, Request request, string line)
        {
            var handler = Extensions.Find(request.cmd);
            if (handler == null) return false;
            var answered = 0;
            var id = request.id;
            Action<string, string> reply = (fields, error) =>
            {
                if (System.Threading.Interlocked.Exchange(ref answered, 1) != 0) return;
                if (error != null)
                {
                    Fail(client, id, error);
                    return;
                }
                string text;
                try
                {
                    text = Extensions.Merge("{\"id\":" + id + ",\"ok\":true", fields);
                }
                catch (FormatException format)
                {
                    Fail(client, id, request.cmd + ": " + format.Message);
                    return;
                }
                client.Send(text);
            };
            return handler(line, reply);
        }

        // ---- per frame ---------------------------------------------------------------------

        public void Tick()
        {
            while (_server.TryReceive(out var client, out var line)) Handle(client, line);

            for (var i = _pending.Count - 1; i >= 0; i--)
            {
                bool done;
                try
                {
                    done = _pending[i]();
                }
                catch (Exception error)
                {
                    Debug.LogException(error);
                    done = true;
                }
                if (done) _pending.RemoveAt(i);
            }

            WatchState();
            NetCommands.Tick();
            FlushLogEvents();

            if (_quitRequested)
            {
                _quitRequested = false;
                Isolation.FlushPrefs();
                if (Application.platform == RuntimePlatform.WebGLPlayer) QuitWeb();
                else Application.Quit();
            }
        }

        // A page cannot quit itself: the preferences and the save folder are written to the
        // browser's storage, then the channel is closed, which is the runner's sign to close the
        // browser (docs/port/automation.md, "In a browser").
        private void QuitWeb()
        {
            PlayerPrefs.Save();
            var ticket = Browser.WebPage.SyncRequest();
            var until = Time.realtimeSinceStartup + 10f;
            Trace.Log("automation: quit asked for in a browser; storage sync " + (ticket > 0 ? "started" : "not available") +
                      ", then the channel closes");
            _pending.Add(() =>
            {
                if (ticket > 0 && Browser.WebPage.SyncStatus(ticket) == 0 && Time.realtimeSinceStartup < until) return false;
                if (ticket > 0 && Browser.WebPage.SyncStatus(ticket) == 2)
                    Debug.LogWarning("[k2c-web] storage sync before quit failed: " + Browser.WebPage.SyncError());
                _server.Stop();
                return true;
            });
        }

        private void WatchState()
        {
            var program = GameView.ProgramState;
            var game = GameView.GameState;
            if (program != _lastProgramState || game != _lastGameState)
            {
                _lastProgramState = program;
                _lastGameState = game;
                Broadcast(new StateEvent { program_state = program, game_state = game, frame = Time.frameCount });
            }
            // Whether the campaign the game goes on to load is a new one (see NewGame): what the save
            // said the last time it was looked at before the main scene began to load.
            if (ProgramDirector.state < ProgramDirector.State.LoadingMainScene)
            {
                try
                {
                    var campaign = CampaignSaveData.current;
                    if (campaign != null) _freshBeforeLoad = campaign.isNew;
                }
                catch (Exception)
                {
                    // the save is not loaded yet
                }
            }
            var day = GameView.Day;
            if (day > _lastDay && _lastDay >= 0)
                Broadcast(new DayEvent { day = day, frame = Time.frameCount });
            _lastDay = day;
        }

        private void OnLog(string condition, string stackTrace, LogType type)
        {
            if (type != LogType.Exception && type != LogType.Error && type != LogType.Assert) return;
            lock (_logLock)
            {
                if (type == LogType.Exception) _exceptionsLogged++;
                else _errorsLogged++;
                if (_logEventsSent + _logEvents.Count >= MaxLogEvents) return;
                _logEvents.Enqueue(new LogErrorEvent
                {
                    type = type.ToString(),
                    message = condition,
                    stack = stackTrace != null && stackTrace.Length > 2000 ? stackTrace.Substring(0, 2000) : stackTrace,
                });
            }
        }

        private void FlushLogEvents()
        {
            lock (_logLock)
            {
                while (_logEvents.Count > 0)
                {
                    var item = _logEvents.Dequeue();
                    item.frame = Time.frameCount;
                    _logEventsSent++;
                    Broadcast(item);
                }
            }
        }

        private void Broadcast(object message) => _server.Broadcast(JsonUtility.ToJson(message));

        private static void Send(IAutomationClient client, object message) => client.Send(JsonUtility.ToJson(message));

        private static void Fail(IAutomationClient client, int id, string error) =>
            Send(client, new ErrorReply { id = id, ok = false, error = error });

        // ---- requests ----------------------------------------------------------------------

        private void Handle(IAutomationClient client, string line)
        {
            if (client.Closed) return;
            var request = new Request();
            try
            {
                JsonUtility.FromJsonOverwrite(line, request);
            }
            catch (Exception)
            {
                if (!client.Authenticated)
                {
                    client.Close();
                    return;
                }
                Fail(client, 0, "malformed JSON");
                return;
            }

            if (!client.Authenticated)
            {
                if (!_gate.Accepts(request.token))
                {
                    Fail(client, request.id, "bad token");
                    client.Close();
                    return;
                }
                client.Authenticated = true;
                Send(client, BootInfo());
                return;
            }

            if (string.IsNullOrEmpty(request.cmd))
            {
                Fail(client, request.id, "missing cmd");
                return;
            }

            try
            {
                switch (request.cmd)
                {
                    case "ping":
                        Send(client, new PingReply { id = request.id, protocol = Protocol, frame = Time.frameCount });
                        break;
                    case "state":
                        Send(client, State(request.id));
                        break;
                    case "timescale":
                        TimeScale(client, request);
                        break;
                    case "skip_time":
                        SkipTime(client, request);
                        break;
                    case "save":
                        Save(client, request);
                        break;
                    case "new_game":
                        NewGame(client, request);
                        break;
                    case "quit":
                        Send(client, new Reply { id = request.id });
                        _quitRequested = true;
                        break;
                    default:
                        if (!NetCommands.Handle(this, client, request) && !HandleExtension(client, request, line))
                            Fail(client, request.id, "unknown cmd '" + request.cmd + "'");
                        break;
                }
            }
            catch (Exception error)
            {
                Fail(client, request.id, error.GetType().Name + ": " + error.Message);
            }
        }

        private static BootEvent BootInfo() => new BootEvent
        {
            protocol = Protocol,
            mod_version = ModEnv.ModVersion,
            game_version = ModEnv.GameVersion,
            unity_version = Application.unityVersion,
            platform = Application.platform.ToString(),
            data_dir = Isolation.DataDir ?? "",
            access = Bootstrap.AccessReport ?? "",
            frame = Time.frameCount,
        };

        private StateReply State(int id)
        {
            int errors, exceptions;
            lock (_logLock)
            {
                errors = _errorsLogged;
                exceptions = _exceptionsLogged;
            }
            return new StateReply
            {
                id = id,
                program_state = GameView.ProgramState,
                game_state = GameView.GameState,
                game_running = GameView.GameRunning,
                day = GameView.Day,
                night = GameView.Night,
                clock = GameView.Clock,
                land = GameView.Land,
                biome = GameView.Biome,
                coins = GameView.Coins,
                time_scale = Time.timeScale,
                frame = Time.frameCount,
                realtime = Time.realtimeSinceStartup,
                platform = Application.platform.ToString(),
                game_version = ModEnv.GameVersion,
                unity_version = Application.unityVersion,
                mod_version = ModEnv.ModVersion,
                data_dir = Isolation.DataDir ?? "",
                errors_logged = errors,
                exceptions_logged = exceptions,
            };
        }

        private static void TimeScale(IAutomationClient client, Request request)
        {
            var value = request.value;
            if (float.IsNaN(value) || value < 0f || value > 100f)
            {
                Fail(client, request.id, "timescale needs 'value' between 0 and 100");
                return;
            }
            var managers = GameView.Managers;
            if (managers != null && managers.world != null && ProgramDirector.IsMainSceneActive())
                managers.world.SetTimeScale(value);
            else
                Time.timeScale = value;
            Send(client, new TimeScaleReply { id = request.id, time_scale = Time.timeScale });
        }

        // Advances the director's clock by at most half an hour per frame, so dusk, night and the
        // day flip happen through the game's own per-frame logic rather than being jumped over.
        private void SkipTime(IAutomationClient client, Request request)
        {
            var hours = request.hours;
            if (float.IsNaN(hours) || hours <= 0f || hours > 24f * 30f)
            {
                Fail(client, request.id, "skip_time needs 'hours' between 0 and 720");
                return;
            }
            if (!GameView.Playing)
            {
                Fail(client, request.id, "the game is not in its Playing state (" + GameView.ProgramState + "/" + GameView.GameState + ")");
                return;
            }
            var left = hours;
            var deadline = Time.realtimeSinceStartup + 120f + hours;
            _pending.Add(() =>
            {
                var director = GameView.Director;
                if (director == null || !GameView.Playing)
                {
                    Fail(client, request.id, "the game stopped while skipping time");
                    return true;
                }
                if (Time.realtimeSinceStartup > deadline)
                {
                    Fail(client, request.id, "skip_time timed out");
                    return true;
                }
                if (left > 0f)
                {
                    var step = Mathf.Min(left, 0.5f);
                    director.AdvanceTime(step);
                    left -= step;
                    return false;
                }
                Send(client, new SkipTimeReply
                {
                    id = request.id, hours = hours, day = GameView.Day, night = GameView.Night, clock = GameView.Clock,
                });
                return true;
            });
        }

        // What tells one state of the save file from the next: its time, its length and a checksum
        // of its bytes. The time alone does not: file times have whole seconds on some platforms
        // (the browser's file system among them), and two saves within one second then look like one.
        private static string FileSignature(string path)
        {
            try
            {
                if (!File.Exists(path)) return "";
                var bytes = File.ReadAllBytes(path);
                var hash = 2166136261u;
                for (var i = 0; i < bytes.Length; i++) hash = unchecked((hash ^ bytes[i]) * 16777619u);
                return File.GetLastWriteTimeUtc(path).Ticks + ":" + bytes.Length + ":" + hash;
            }
            catch (IOException)
            {
                return "being written";
            }
            catch (UnauthorizedAccessException)
            {
                return "being written";
            }
        }

        private void Save(IAutomationClient client, Request request)
        {
            var game = GameView.Game;
            if (game == null || !GameView.Playing)
            {
                Fail(client, request.id, "the game is not in its Playing state (" + GameView.ProgramState + "/" + GameView.GameState + ")");
                return;
            }
            var path = GameView.GlobalSavePath;
            var before = "";
            var deadline = Time.realtimeSinceStartup + 30f;
            // 0: wait for a save that is already under way (the game drops a request made meanwhile,
            // and that older save would be mistaken for this one); 1: wait for ours to start;
            // 2: wait for it to finish and for the file to change.
            var phase = 0;
            _pending.Add(() =>
            {
                var timedOut = Time.realtimeSinceStartup >= deadline;
                if (phase == 0)
                {
                    if (!Game.SavingEnabled && !timedOut) return false;
                    before = FileSignature(path);
                    game.TriggerSave();
                    phase = 1;
                    return false;
                }
                if (phase == 1)
                {
                    // A save that starts and ends within one frame shows only as a changed file.
                    var changed = File.Exists(path) && FileSignature(path) != before;
                    if (Game.SavingEnabled && !changed && !timedOut) return false;
                    phase = 2;
                }
                var exists = File.Exists(path);
                var written = exists && FileSignature(path) != before && Game.SavingEnabled;
                if (!written && !timedOut) return false;
                Send(client, new SaveReply
                {
                    id = request.id, path = path, written = written, size = exists ? new FileInfo(path).Length : 0,
                });
                return true;
            });
        }

        private static bool KeepTutorial(Request request) => request.tutorial;

        private static void DisableTutorials()
        {
            try
            {
                var prefs = PrefsSaveData.loaded;
                if (prefs != null && prefs.GetBool("TutorialsEnabled", true))
                {
                    prefs.SetBool("TutorialsEnabled", false);
                    Trace.Log("new_game: tutorials switched off (skips the intro)");
                }
                // On first play the game opens its DLC promotion menu right after the intro and
                // waits there; mark it as seen, as the menu itself does when it is closed.
                var global = GlobalSaveData.loaded;
                if (global != null && global.LastSeenDLCPromptVersion < 2)
                {
                    global.LastSeenDLCPromptVersion = 2;
                    Trace.Log("new_game: DLC promotion marked as seen");
                }
            }
            catch (Exception)
            {
                // the global save is not loaded yet; try again next frame
            }
        }

        // A fresh campaign: on an empty save the director creates one by itself and stops at the
        // biome select. Choose the default biome the way the game's own single-biome switch does,
        // close the selection screen if it is already up, then wait until the level runs.
        private void NewGame(IAutomationClient client, Request request)
        {
            var state = ProgramDirector.state;
            if (state >= ProgramDirector.State.LoadingMainScene && state <= ProgramDirector.State.RunningGame)
            {
                // On an empty save the game goes on into its first campaign by itself when nothing
                // holds it at the biome select; a runner that asks a moment later finds that
                // campaign loading or running. It is the campaign asked for: wait for it.
                if (_freshBeforeLoad && GameView.Day <= 1)
                {
                    WaitForFreshCampaign(client, request);
                    return;
                }
                Fail(client, request.id, "a game is already loading or running (new_game starts a campaign on a fresh save)");
                return;
            }
            var loader = SingletonMonoBehaviour<Loader>.InstExists ? SingletonMonoBehaviour<Loader>.Inst : null;
            var campaign = CampaignSaveData.current;
            if (loader == null || campaign == null)
            {
                // Too early: the loader scene or the save is not ready yet. Retry each frame.
                var retryUntil = Time.realtimeSinceStartup + 60f;
                _pending.Add(() =>
                {
                    if (SingletonMonoBehaviour<Loader>.InstExists && CampaignSaveData.current != null)
                    {
                        NewGame(client, request);
                        return true;
                    }
                    if (Time.realtimeSinceStartup < retryUntil) return false;
                    Fail(client, request.id, "the loader did not come up");
                    return true;
                });
                return;
            }
            if (!campaign.isNew)
            {
                Fail(client, request.id, "the save already holds a campaign (new_game starts a campaign on a fresh save)");
                return;
            }
            loader.singleBiome = true;
            if (loader.isShowingBiomeSelect)
            {
                campaign.SetCurrentBiome(0);
                loader.CloseSplashScreens();
                Trace.Log("new_game: closed the biome select, default biome");
            }
            WaitForFreshCampaign(client, request);
        }

        private void WaitForFreshCampaign(IAutomationClient client, Request request)
        {
            var deadline = Time.realtimeSinceStartup + 180f;
            _pending.Add(() =>
            {
                // The intro waits for the player to ride off; with tutorials off the game skips it
                // (the same as the player switching tutorials off in the menu before starting).
                if (!KeepTutorial(request)) DisableTutorials();
                if (GameView.Playing)
                {
                    Send(client, new NewGameReply
                    {
                        id = request.id, biome = GameView.Biome, day = GameView.Day,
                        program_state = GameView.ProgramState, game_state = GameView.GameState,
                    });
                    return true;
                }
                if (Time.realtimeSinceStartup < deadline) return false;
                Fail(client, request.id, "the game did not start within 180 s (state " + GameView.ProgramState + "/" + GameView.GameState + ")");
                return true;
            });
        }
    }
}
