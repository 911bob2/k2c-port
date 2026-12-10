// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Globalization;
using Coatsink.Common;
using UnityEngine;
using AutomationExtensions = K2C.Mod.Automation.Extensions;

namespace K2C.Mod.Android
{
    /// <summary>
    /// What a mobile game does when the player leaves it, which the desktop build's empty
    /// AndroidManager.OnApplicationPause / OnApplicationFocus no longer do: save on the spot
    /// (<see cref="BackgroundSave"/>) and come back to the pause menu. Android only, touch screen
    /// or not. Also the automation command <c>background_save</c> (docs/port/android-input.md).
    /// </summary>
    public sealed class AppLifecycle : MonoBehaviour
    {
        private static AppLifecycle _instance;

        // How long leaving the app waits for the game's own save; well under Android's limits for
        // a paused activity. The game's save takes a few hundred milliseconds on a phone.
        private const int GameSaveWaitMilliseconds = 1500;

        // The game state before the pause menu opened: a menu opened during play may be saved.
        private string _lastPlayState = "";

        public static void Install()
        {
            if (_instance != null || Application.platform != RuntimePlatform.Android) return;
            var gameObject = new GameObject("K2C.Lifecycle");
            gameObject.hideFlags = HideFlags.HideInHierarchy;
            DontDestroyOnLoad(gameObject);
            _instance = gameObject.AddComponent<AppLifecycle>();
            AutomationExtensions.Register("background_save", BackgroundSaveCommand);
        }

        private static global::Game CurrentGame() =>
            SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst.game : null;

        private void Update()
        {
            AndroidMenu.Tick();
            var game = CurrentGame();
            if (game == null)
            {
                _lastPlayState = "";
                return;
            }
            if (game.state != global::Game.State.Menu) _lastPlayState = game.state.ToString();
        }

        // Unity calls this on the main thread while Android pauses the activity; the process may
        // be frozen or killed any time after it returns, so everything here finishes before that.
        private void OnApplicationPause(bool paused)
        {
            Trace.Log("app " + (paused ? "paused (left the foreground)" : "resumed"));
            if (!paused) return;
            var result = BackgroundSave.TrySave("pause", _lastPlayState);
            // Left while the game was writing its own save (at daybreak, say): give that save a
            // moment to land, then save this moment over it. Without the wait the files on disk
            // would be the ones from before the game's save, missing what the player did since.
            if (result == "skipped" && BackgroundSave.LastReason == BackgroundSave.GameSaveUnderWay &&
                BackgroundSave.WaitForGameSave(GameSaveWaitMilliseconds))
                BackgroundSave.TrySave("pause", _lastPlayState);
            // A device linked to an account uploads the saves that changed; others do nothing.
            CloudAccount.GameSaved();
            var game = CurrentGame();
            if (game != null && game.state == global::Game.State.Playing && NetworkBigBoss.HasWorldAuth && !NetworkBigBoss.IsClientPresent)
            {
                // What the game does when the Steam overlay opens: the pause menu, which also
                // stops the clock. The request runs on the first frame after resuming.
                game.TryShowMenu(0);
                Trace.Log("pause menu requested (app went to the background)");
            }
        }

        // ---- automation ------------------------------------------------------------------------

#pragma warning disable 0649
        [Serializable]
        private sealed class Request
        {
            public int hold_game_saves = -1; // 1: hold the game's own saves as if one were under way; 0: release
            public bool save_now;            // run the background save now (as on a pause)
        }
#pragma warning restore 0649

        private static bool BackgroundSaveCommand(string line, Action<string, string> reply)
        {
            Request request;
            try
            {
                request = JsonUtility.FromJson<Request>(line) ?? new Request();
            }
            catch (Exception)
            {
                reply(null, "bad background_save request");
                return true;
            }
            // Game.SavingEnabled is what the game clears while its own save is being written;
            // holding it is the state "a save is under way" for as long as the test needs.
            if (request.hold_game_saves == 1) global::Game.SavingEnabled = false;
            else if (request.hold_game_saves == 0) global::Game.SavingEnabled = true;
            var playState = _instance != null ? _instance._lastPlayState : "";
            if (request.save_now) BackgroundSave.TrySave("command", playState);
            var refusal = BackgroundSave.Refusal(playState);
            reply("{\"result\":" + AutomationExtensions.Quote(BackgroundSave.LastResult) +
                  ",\"reason\":" + AutomationExtensions.Quote(BackgroundSave.LastReason) +
                  ",\"attempts\":" + BackgroundSave.Attempts +
                  ",\"path\":" + AutomationExtensions.Quote(BackgroundSave.LastPath) +
                  ",\"bytes\":" + BackgroundSave.LastBytes +
                  ",\"ms\":" + Number(BackgroundSave.LastMilliseconds) +
                  ",\"day\":" + BackgroundSave.LastDay +
                  ",\"clock\":" + Number(BackgroundSave.LastClock) +
                  ",\"x\":" + Number(BackgroundSave.LastPlayerX) +
                  ",\"game_saves_enabled\":" + (global::Game.SavingEnabled ? "true" : "false") +
                  ",\"would_save_now\":" + (refusal == null ? "true" : "false") +
                  ",\"refusal_now\":" + AutomationExtensions.Quote(refusal ?? "") + "}", null);
            return true;
        }

        private static string Number(double value) =>
            double.IsNaN(value) || double.IsInfinity(value) ? "null" : value.ToString("0.####", CultureInfo.InvariantCulture);
    }
}
