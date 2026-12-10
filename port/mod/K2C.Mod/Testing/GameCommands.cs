// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Globalization;
using Coatsink.Common;
using K2C.Mod.Automation;
using Rewired;
using UnityEngine;
using AutomationExtensions = K2C.Mod.Automation.Extensions;

namespace K2C.Mod.Testing
{
    /// <summary>
    /// Commands the device and save tests need on top of the automation channel's own
    /// (docs/port/automation.md): continue_game, input, player. They are registered only when the
    /// automation channel is on, and run on Unity's main thread.
    /// </summary>
    public static class GameCommands
    {
        private const string TouchControllerTag = "TouchController";
        private const int AxisHorizontal = 0;
        private const int ButtonPay = 0;
        private const int ButtonGallop = 1;

        private static bool _installed;
        private static Runner _runner;

        // input: what is held, and until when (unscaled time).
        private static float _move;
        private static bool _gallop;
        private static bool _pay;
        private static float _holdUntil;
        private static bool _feeding;

        public static void Install()
        {
            if (_installed) return;
            _installed = true;
            AutomationExtensions.Register("continue_game", ContinueGame);
            AutomationExtensions.Register("input", HoldInput);
            AutomationExtensions.Register("player", (line, reply) =>
            {
                reply(PlayerFields(), null);
                return true;
            });
            AutomationExtensions.Register("challenges", (line, reply) =>
            {
                reply(ChallengeFields(), null);
                return true;
            });
            AutomationExtensions.Register("pad", StandInPad);
            AutomationExtensions.Register("pad_report", PadReport);
            AudioReport.Register();
        }

        // -- pad, pad_report (the browser gamepad, docs/port/android-input.md) --------------------

        // The fields are filled in by JsonUtility.
#pragma warning disable 0649
        [Serializable]
        private sealed class PadRequest
        {
            public string action;
            public int slot;
            public string name;      // the pad's id as a browser reports it ("id" is the request's own number)
            public bool standard = true;
            public float[] axes;
            public int[] pressed;
            public float[] values;
            public bool maps;
            public string definitions;
        }
#pragma warning restore 0649

        // The rig's stand-in pads (K2C_PAD_TEST=1): connect, set (axes in standard order, pressed
        // button indices, analog button values; replaces the whole state), release, disconnect.
        // The reply is the pad report after the next frame, when Rewired has read the change.
        private static bool StandInPad(string line, Action<string, string> reply)
        {
            PadRequest request;
            try
            {
                request = JsonUtility.FromJson<PadRequest>(line) ?? new PadRequest();
            }
            catch (Exception)
            {
                reply(null, "bad pad request");
                return true;
            }
            if (!Browser.WebGamepadPads.TestMode)
            {
                reply(null, "no stand-in pads here: start the rig with K2C_PAD_TEST=1 (in a browser the pads are the page's)");
                return true;
            }
            var slot = Mathf.Clamp(request.slot, 0, Browser.WebGamepadRules.Slots - 1);
            switch (request.action ?? "")
            {
                case "connect":
                    Browser.WebGamepadPads.Test.Connect(slot, request.name, request.standard);
                    break;
                case "disconnect":
                    Browser.WebGamepadPads.Test.Disconnect(slot);
                    break;
                case "set":
                    if (!Browser.WebGamepadPads.Test.Set(slot, request.axes, request.pressed, request.values))
                    {
                        reply(null, "no stand-in pad in slot " + slot + " (connect first)");
                        return true;
                    }
                    break;
                case "release":
                    Browser.WebGamepadPads.Test.Set(slot, null, null, null);
                    break;
                case "":
                    break;
                default:
                    reply(null, "unknown pad action '" + request.action + "' (connect, set, release, disconnect)");
                    return true;
            }
            // Two frames: Rewired reads the pads in its update, the game's scripts react in theirs.
            var frames = 2;
            Run(() =>
            {
                if (--frames > 0) return false;
                reply(Browser.WebGamepad.Report(request.maps, string.IsNullOrEmpty(request.definitions) ? null : request.definitions), null);
                return true;
            });
            return true;
        }

        private static bool PadReport(string line, Action<string, string> reply)
        {
            var request = new PadRequest();
            try
            {
                request = JsonUtility.FromJson<PadRequest>(line) ?? request;
            }
            catch (Exception)
            {
                // the defaults
            }
            reply(Browser.WebGamepad.Report(request.maps, string.IsNullOrEmpty(request.definitions) ? null : request.definitions), null);
            return true;
        }

        // The challenges this game version knows (their ids are in the game's data, not its code)
        // and the one the save says is being played (0: none).
        private static string ChallengeFields()
        {
            var text = new System.Text.StringBuilder("{\"challenges\":[");
            var first = true;
            foreach (var entry in ChallengeHolder.Challenges)
            {
                if (entry.Value == null) continue;
                if (!first) text.Append(',');
                first = false;
                text.Append("{\"id\":").Append(entry.Key).Append(",\"type\":")
                    .Append(AutomationExtensions.Quote(entry.Value.challengeType.ToString())).Append('}');
            }
            var save = GlobalSaveData._loaded;
            return text.Append("],\"current\":").Append(save != null ? save.currentChallenge : 0).Append('}').ToString();
        }

        // -- continue_game -------------------------------------------------------------------

        // Waits until the campaign in the save is being played. A campaign whose monarch was never
        // picked (one started by the new_game command) stops at the monarch screen on the next
        // start; that screen is confirmed with the monarch it proposes. Fails when the save holds
        // no campaign (the biome select shows instead).
        private static bool ContinueGame(string line, Action<string, string> reply)
        {
            var deadline = Time.realtimeSinceStartup + 240f;
            var nextConfirm = 0f;
            Run(() =>
            {
                if (GameView.Playing)
                {
                    reply(GameFields(), null);
                    return true;
                }
                if (Time.realtimeSinceStartup > deadline)
                {
                    reply(null, "the saved game did not start within 240 s (state " + GameView.ProgramState + "/" +
                                GameView.GameState + ")");
                    return true;
                }
                var loader = SingletonMonoBehaviour<Loader>.InstExists ? SingletonMonoBehaviour<Loader>.Inst : null;
                var select = loader != null ? loader._biomeSelect : null;
                if (select == null || !select.IsShown) return false;
                if (!select.BiomeSelected)
                {
                    reply(null, "the save holds no campaign to continue (the biome select is showing)");
                    return true;
                }
                if (!select.SkinSelected && !select._pauseInput && select._readInputRoutine != null &&
                    Time.realtimeSinceStartup >= nextConfirm)
                {
                    // The same call the screen makes for its "select" input.
                    nextConfirm = Time.realtimeSinceStartup + 2f;
                    select.MoveScreenVertical(-1);
                    Trace.Log("continue_game: confirmed the monarch screen");
                }
                return false;
            });
            return true;
        }

        // -- input ---------------------------------------------------------------------------

        // The fields are filled in by JsonUtility.
#pragma warning disable 0649
        [Serializable]
        private sealed class InputRequest
        {
            public float move;
            public bool gallop;
            public bool pay;
            public float seconds = 1f;
        }
#pragma warning restore 0649

        // Holds movement, gallop and pay for player one for a while, through the game's own
        // on-screen-controls input device (a Rewired custom controller), so everything downstream
        // is the game's normal input path.
        private static bool HoldInput(string line, Action<string, string> reply)
        {
            InputRequest request;
            try
            {
                request = JsonUtility.FromJson<InputRequest>(line) ?? new InputRequest();
            }
            catch (Exception)
            {
                reply(null, "bad input request");
                return true;
            }
            if (TouchController() == null)
            {
                reply(null, "player one has no on-screen-controls device yet (start or continue a game first)");
                return true;
            }
            _move = Mathf.Clamp(request.move, -1f, 1f);
            _gallop = request.gallop;
            _pay = request.pay;
            var seconds = Mathf.Clamp(request.seconds, 0f, 600f);
            _holdUntil = Time.unscaledTime + seconds;
            // (Re)subscribe so this runs after the game's own touch handlers, which write the same device.
            ReInput.InputSourceUpdateEvent -= Feed;
            ReInput.InputSourceUpdateEvent += Feed;
            _feeding = true;
            reply("{\"move\":" + Number(_move) + ",\"gallop\":" + Bool(_gallop) + ",\"pay\":" + Bool(_pay) +
                  ",\"seconds\":" + Number(seconds) + "," + Inner(PlayerFields()) + "}", null);
            return true;
        }

        private static CustomController TouchController()
        {
            if (!ReInput.isReady) return null;
            var player = ReInput.players.GetPlayer(0);
            return player != null ? player.controllers.GetControllerWithTag<CustomController>(TouchControllerTag) : null;
        }

        private static void Feed()
        {
            if (!_feeding) return;
            var controller = TouchController();
            var active = Time.unscaledTime < _holdUntil;
            if (controller != null)
            {
                controller.SetAxisValue(AxisHorizontal, active ? _move : 0f);
                controller.SetButtonValue(ButtonGallop, active && _gallop);
                controller.SetButtonValue(ButtonPay, active && _pay);
            }
            if (active) return;
            _feeding = false;
            ReInput.InputSourceUpdateEvent -= Feed;
        }

        // -- shared --------------------------------------------------------------------------

        private static string GameFields() =>
            "{\"program_state\":" + AutomationExtensions.Quote(GameView.ProgramState) + ",\"game_state\":" + AutomationExtensions.Quote(GameView.GameState) +
            ",\"day\":" + GameView.Day + ",\"night\":" + Bool(GameView.Night) + ",\"clock\":" + Number(GameView.Clock) +
            ",\"land\":" + GameView.Land + ",\"biome\":" + GameView.Biome + ",\"coins\":" + GameView.Coins + "}";

        private static string PlayerFields()
        {
            try
            {
                var managers = GameView.Managers;
                var player = managers != null && managers.kingdom != null ? managers.kingdom.playerOne : null;
                if (player == null) return "{\"player\":false}";
                return "{\"player\":true,\"x\":" + Number(player.transform.position.x) + ",\"coins\":" + player.coins +
                       ",\"has_crown\":" + Bool(player.hasCrown) + "}";
            }
            catch (Exception)
            {
                return "{\"player\":false}";
            }
        }

        private static string Inner(string jsonObject) => jsonObject.Substring(1, jsonObject.Length - 2);

        private static string Bool(bool value) => value ? "true" : "false";

        private static string Number(float value) =>
            float.IsNaN(value) || float.IsInfinity(value) ? "0" : value.ToString("0.####", CultureInfo.InvariantCulture);

        private static void Run(Func<bool> step)
        {
            if (_runner == null)
            {
                var gameObject = new GameObject("K2C.Testing");
                gameObject.hideFlags = HideFlags.HideInHierarchy;
                UnityEngine.Object.DontDestroyOnLoad(gameObject);
                _runner = gameObject.AddComponent<Runner>();
            }
            _runner.Steps.Add(step);
        }

        /// <summary>Runs pending multi-frame commands, one step per frame, until each reports it is done.</summary>
        private sealed class Runner : MonoBehaviour
        {
            public readonly List<Func<bool>> Steps = new List<Func<bool>>();

            private void Update()
            {
                for (var i = Steps.Count - 1; i >= 0; i--)
                {
                    bool done;
                    try
                    {
                        done = Steps[i]();
                    }
                    catch (Exception error)
                    {
                        Trace.Log("test command failed: " + error.GetType().Name + ": " + error.Message);
                        done = true;
                    }
                    if (done) Steps.RemoveAt(i);
                }
            }
        }
    }
}
