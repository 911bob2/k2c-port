// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Text;
using System.Threading.Tasks;
using Coatsink.Common;
using K2C.Mod.Android;
using K2C.Mod.Automation;
using UnityEngine;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// The mod's per-frame work in a browser (created only under Unity's WebGL player):
    /// <list type="bullet">
    /// <item>pumps <see cref="TaskHooks.Frame"/> (the game's Task.Delay / Task.Run / ContinueWith);</item>
    /// <item>saves when the page is hidden or left (BackgroundSave, then an IndexedDB sync), and on a
    /// phone opens the pause menu as the Android port does when the app leaves the foreground;</item>
    /// <item>answers the page's commands (save, freeze-saves, state) and tells the page when the
    /// player goes between the menus and a game;</item>
    /// <item>writes one "[k2c-web]" self-test line at start-up.</item>
    /// </list>
    /// docs/port/patches.md, "Browser"; docs/port/saves.md, "In a browser".
    /// </summary>
    public sealed class WebRuntime : MonoBehaviour
    {
        private static WebRuntime _instance;

        private string _lastPlayState = "";
        private bool _hiddenEpisode;
        private bool _savingEnabled = true;
        private int _frames;
        private float _startTime;
        private Task _delayProbe;
        private bool _selfTestDone;
        private int _lastWhere = -1;

        private sealed class PendingReply
        {
            public string Result;
            public string Reason;
            public int Ticket;
            public float Deadline;
        }

        private readonly List<PendingReply> _pendingSaves = new List<PendingReply>();

        public static void Install()
        {
            if (_instance != null || !WebPage.IsWeb) return;
            var gameObject = new GameObject("K2C.Web");
            gameObject.hideFlags = HideFlags.HideInHierarchy;
            DontDestroyOnLoad(gameObject);
            _instance = gameObject.AddComponent<WebRuntime>();
        }

        private void Awake()
        {
            _startTime = Time.realtimeSinceStartup;
            TaskHooks.Frame.OnError = (where, error) => Debug.LogWarning("[k2c-web] " + where + " (run on the main thread) threw: " + error);
            _delayProbe = TaskHooks.Delay(1);

            // The browser's animation frame drives the loop; a positive target frame rate would
            // switch Unity to timer-paced frames. Only an explicit K2C_FPS (a test aid) sets one.
            var wanted = ModEnv.Get(AndroidSetup.FrameRateVariable, null);
            if (!string.IsNullOrEmpty(wanted) && int.TryParse(wanted, out var fps) && fps >= 15 && fps <= 240)
                Application.targetFrameRate = fps;
            else
                Application.targetFrameRate = -1;

            WebPage.SetPageEventHandler(OnPageEvent);
            TouchBridge.Install(); // a phone browser gets the Android port's touch paths (TouchInput.Active)
        }

        /// <summary>
        /// The game's own save has finished (WebHooks.GlobalSaveData_SaveAsync wraps its callback):
        /// the file is stored in IndexedDB now. The watch of Game.SavingEnabled in Tick cannot be
        /// relied on alone: in a browser the save's write runs inside this object's own pump
        /// (TaskHooks.Frame), so a save can start and end between two looks at the flag, and was
        /// then not stored until the page was left. (Subscribing to Filer.OnFileSaved instead
        /// would change the game: with a subscriber it clears its save buffer after each save.)
        /// </summary>
        internal static void GameSaveWritten(SaveLoadResult result)
        {
            if (WebSaves.Frozen) return;
            var ticket = WebPage.SyncRequest();
            Trace.Log("[k2c-web] the game's save ended (" + result + "); storing it (sync " + ticket + ")");
        }

        private void Update()
        {
            _frames++;
            Pump();
            try
            {
                Tick();
            }
            catch (Exception error)
            {
                Trace.Once("web.tick." + error.GetType().Name, "[k2c-web] per-frame work failed: " + error);
            }
        }

        private void Tick()
        {
            var game = CurrentGame();
            if (game == null) _lastPlayState = "";
            else if (game.state != global::Game.State.Menu) _lastPlayState = game.state.ToString();
            AndroidMenu.TickWeb();

            // The game's own save ended (it clears SavingEnabled until its file is written): store it.
            // GameSaveWritten does this for every save; this edge is kept as a second look.
            var savingNow = global::Game.SavingEnabled;
            if (savingNow && !_savingEnabled) WebPage.SyncRequest();
            _savingEnabled = savingNow;

            for (var i = 0; i < 16; i++)
            {
                var command = WebPage.NextCommand();
                if (command == null) break;
                Handle(command);
            }
            FinishSaveReplies();

            if (!_selfTestDone && _frames >= 3 && Time.realtimeSinceStartup - _startTime >= 0.05f)
            {
                _selfTestDone = true;
                SelfTest();
                SendState();
            }
            if (_selfTestDone)
            {
                var where = InGame() ? 1 : 0;
                if (where != _lastWhere) SendState();
            }
        }

        // Continuations queued during this frame's updates (the game's save) run in the same frame.
        private void LateUpdate() => Pump();

        private static void Pump()
        {
            try
            {
                TaskHooks.Frame.Pump();
            }
            catch (Exception error)
            {
                Debug.LogWarning("[k2c-web] frame tasks: " + error);
            }
        }

        private static global::Game CurrentGame() =>
            SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst.game : null;

        private static bool InGame()
        {
            try
            {
                var game = GameView.Game;
                return game != null && ProgramDirector.IsMainSceneActive() &&
                       ProgramDirector.state == ProgramDirector.State.RunningGame && game.InPlayableStateOrMenu;
            }
            catch (Exception)
            {
                return false;
            }
        }

        // ---- page events (called by the bridge inside the page's event, outside the frame) ------------

        private void OnPageEvent(int kind)
        {
            if (kind == WebPage.PageEvent.Visible)
            {
                if (_hiddenEpisode) Trace.Log("[k2c-web] page visible again");
                _hiddenEpisode = false;
                return;
            }
            var why = kind == WebPage.PageEvent.PageHide ? "page left (pagehide)" :
                      kind == WebPage.PageEvent.Freeze ? "page frozen" : "page hidden";
            if (_hiddenEpisode)
            {
                // Hidden, then left or frozen: the save is made; make sure the copy is stored.
                WebPage.SyncRequest();
                return;
            }
            _hiddenEpisode = true;
            Trace.Log("[k2c-web] " + why);
            // A save of the game's own still waiting for its continuation finishes first, so the
            // save below is not refused as "under way".
            Pump();
            WebSaves.SaveNow(why, _lastPlayState, out _, out var ticket);
            if (ticket == 0) WebPage.SyncRequest();

            // On a phone the Android port's behaviour: back to the pause menu (single player, or a
            // host without a client). A desktop tab comes back to the game as it was: the browser
            // stops the frames of a hidden tab, so no game time passes there.
            var game = CurrentGame();
            if (WebDevice.Phone && game != null && game.state == global::Game.State.Playing &&
                NetworkBigBoss.HasWorldAuth && !NetworkBigBoss.IsClientPresent)
            {
                game.TryShowMenu(0);
                Trace.Log("[k2c-web] pause menu requested (page hidden on a phone)");
            }
        }

        // ---- page commands ---------------------------------------------------------------------------

        private void Handle(string text)
        {
            var command = WebRules.Parse(text, out var word);
            switch (command)
            {
                case WebRules.Command.Save:
                {
                    var result = WebSaves.SaveNow("page command", _lastPlayState, out var reason, out var ticket);
                    if (ticket == 0) ticket = WebPage.SyncRequest();
                    if (ticket <= 0)
                    {
                        Reply("saved", WebRules.SavedJson(result, reason, false, "no sync available"));
                        return;
                    }
                    _pendingSaves.Add(new PendingReply { Result = result, Reason = reason, Ticket = ticket, Deadline = Time.realtimeSinceStartup + 15f });
                    return;
                }
                case WebRules.Command.FreezeSaves:
                {
                    var done = WebSaves.Freeze();
                    Reply("frozen", new WebRules.Json().Add("agent", done).Add("data_path", WebSaves.DataPath).ToString());
                    return;
                }
                case WebRules.Command.State:
                    SendState();
                    return;
                case WebRules.Command.Pause:
                    Pause();
                    return;
                default:
                    Reply("error", new WebRules.Json().Add("message", "unknown command").Add("command", word).ToString());
                    return;
            }
        }

        // The page opened its own menu, or a phone was turned upright: the game's pause menu, which
        // stops the clock, as when the app leaves the foreground on Android (AppLifecycle) and as the
        // page being hidden on a phone does above. A game with another player online is not paused
        // (the game's own pause menu does not stop it either). Answered by "paused".
        private void Pause()
        {
            var game = CurrentGame();
            string result, reason = "";
            if (game == null || !InGame())
            {
                result = "no";
                reason = "not in a game";
            }
            else if (game.state != global::Game.State.Playing)
            {
                result = "already";
                reason = "game state " + game.state;
            }
            else if (!NetworkBigBoss.HasWorldAuth || NetworkBigBoss.IsClientPresent)
            {
                result = "no";
                reason = "another player is in this game";
            }
            else
            {
                game.TryShowMenu(0);
                result = "menu";
                Trace.Log("[k2c-web] pause menu requested (page menu)");
            }
            Reply("paused", WebRules.PausedJson(result, reason));
        }

        private void FinishSaveReplies()
        {
            for (var i = _pendingSaves.Count - 1; i >= 0; i--)
            {
                var pending = _pendingSaves[i];
                var status = WebPage.SyncStatus(pending.Ticket);
                var late = Time.realtimeSinceStartup > pending.Deadline;
                if (status == 0 && !late) continue;
                _pendingSaves.RemoveAt(i);
                var error = status == 1 ? "" : status == 2 ? (WebPage.SyncError() ?? "sync failed") : status == 0 ? "sync still running after 15 s" : "unknown sync";
                Reply("saved", WebRules.SavedJson(pending.Result, pending.Reason, status == 1, error));
            }
        }

        private void SendState()
        {
            var inGame = InGame();
            _lastWhere = inGame ? 1 : 0;
            Reply("state", WebRules.StateJson(inGame, inGame ? GameView.Day : -1, WebSaves.SaveExists, WebSaves.DataPath,
                                              WebSaves.Frozen, TouchInput.Active));
        }

        private static void Reply(string kind, string json)
        {
            var message = WebRules.Message(kind, json);
            if (!WebPage.Send(message)) Trace.Once("web.no_listener." + kind, "[k2c-web] page has no k2cOnMessage; not delivered: " + message);
        }

        // ---- the start-up self-test ------------------------------------------------------------------

        private void SelfTest()
        {
            var line = new StringBuilder("[k2c-web] boot:");
            Part(line, "platform", () => Application.platform + ", bridge " + (WebPage.BridgeCompiled ? "compiled" : "MISSING (mod not built for web)"));
            Part(line, "touch", () => TouchInput.Active + " (" + WebDevice.Inputs + ")");
            Part(line, "screen", () => Screen.width + "x" + Screen.height + " full " + Screen.fullScreen + ", Unity dpi " + Screen.dpi +
                                       ", canvas dpi " + WebDevice.CanvasDpi.ToString("0") + ", devicePixelRatio " + WebPage.DevicePixelRatio.ToString("0.##") +
                                       ", buffer/css " + WebPage.CanvasBufferScale.ToString("0.##"));
            Part(line, "data", () => Application.persistentDataPath);
            Part(line, "delay 1 ms", () => _delayProbe == null ? "not started" : _delayProbe.Status + " (frame tasks: " + TaskHooks.Frame.DelaysCompleted + " delays done, " +
                                                                 TaskHooks.Frame.PendingDelays + " waiting)");
            Part(line, "gzip", GzipRoundTrip);
            Part(line, "file", FileRoundTrip);
            Part(line, "sync", () =>
            {
                var ticket = WebPage.SyncRequest();
                return ticket > 0 ? "requested (ticket " + ticket + ")" : "not available";
            });
            Part(line, "graphics", () => SystemInfo.graphicsDeviceType + ", " + SystemInfo.graphicsDeviceName + ", " + SystemInfo.graphicsDeviceVersion);
            Part(line, "audio", () => AudioSettings.outputSampleRate + " Hz " + AudioSettings.GetConfiguration().speakerMode +
                                      ", listener volume " + AudioListener.volume + (AudioListener.pause ? " paused" : ""));
            Part(line, "config", () => "K2C_AUTOMATION " + Set(ModEnv.AutomationVariable) + ", K2C_RELAY " + Set(ModEnv.RelayVariable) +
                                       ", K2C_TOUCH " + Set(TouchInput.Variable) + ", K2C_FPS " + Set(AndroidSetup.FrameRateVariable) +
                                       ", target frame rate " + Application.targetFrameRate);
            Part(line, "page", () => (WebPage.Visible ? "visible" : "hidden") + ", hidden " + WebPage.HideCount + "x, fullscreen " + WebPage.Fullscreen);
            Debug.Log(line.ToString());
        }

        private static string Set(string name) => ModEnv.Get(name, null) != null ? "set" : "unset";

        private static void Part(StringBuilder line, string name, Func<string> value)
        {
            string text;
            try
            {
                text = value();
            }
            catch (Exception error)
            {
                text = "ERROR " + error.GetType().Name + ": " + error.Message;
            }
            line.Append(' ').Append(name).Append('=').Append(text).Append(';');
        }

        private static string GzipRoundTrip()
        {
            var input = Encoding.UTF8.GetBytes("{\"k2c\":\"gzip round trip\",\"n\":" + DateTime.UtcNow.Ticks + "}");
            byte[] packed;
            using (var buffer = new MemoryStream())
            {
                using (var zip = new GZipStream(buffer, CompressionMode.Compress, true)) zip.Write(input, 0, input.Length);
                packed = buffer.ToArray();
            }
            using (var source = new GZipStream(new MemoryStream(packed), CompressionMode.Decompress))
            using (var output = new MemoryStream())
            {
                source.CopyTo(output);
                var same = Convert.ToBase64String(output.ToArray()) == Convert.ToBase64String(input);
                return (same ? "ok" : "MISMATCH") + " (" + input.Length + " -> " + packed.Length + " bytes)";
            }
        }

        private static string FileRoundTrip()
        {
            var path = Path.Combine(Application.persistentDataPath, "k2c-selftest");
            var text = "k2c " + DateTime.UtcNow.Ticks;
            File.WriteAllText(path, text);
            var back = File.ReadAllText(path);
            File.Delete(path);
            return back == text ? "ok" : "MISMATCH";
        }
    }
}
