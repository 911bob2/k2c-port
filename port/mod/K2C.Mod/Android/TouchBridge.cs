// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using Coatsink.Common;
using Rewired;
using UnityEngine;
using UnityEngine.UI;

namespace K2C.Mod.Android
{
    /// <summary>
    /// Per-frame part of the Android touch support: the work the mobile build did in code that
    /// the desktop build no longer has. Created only when <see cref="TouchInput.Active"/>.
    /// <list type="bullet">
    /// <item>Touch prompts from the first screen on (the game itself switches to them only when
    /// the main scene loads), and back to touch after a hardware keyboard or pad was used.</item>
    /// <item>The biome select's tap buttons set flags the desktop build never reads; act on them.</item>
    /// <item>The Android back key where Rewired does not map it.</item>
    /// <item>Trace lines that show what touch did in game (handler state, monarch, wallet).</item>
    /// </list>
    /// </summary>
    public sealed class TouchBridge : MonoBehaviour
    {
        private static TouchBridge _instance;

        private bool _schemeSet;
        private double _touchSchemeSince;
        private bool _gameDumped;
        private string _lastGameState;
        private bool _lastMenuOpen;
        private string _lastHandler = "";
        private float _nextHandlerLog;
        private static float _lastBackKey = -10f;

        /// <summary>
        /// The Android back key (Escape) is down, or was let go less than half a second ago.
        /// Unity reports it like a key on a hardware keyboard.
        /// </summary>
        public static bool BackKeyRecent()
        {
            if (Input.GetKey(KeyCode.Escape) || Input.GetKeyDown(KeyCode.Escape) || Input.GetKeyUp(KeyCode.Escape))
                _lastBackKey = Time.unscaledTime;
            return Time.unscaledTime - _lastBackKey < 0.5f;
        }

        public static void Install()
        {
            if (_instance != null || !TouchInput.Active) return;
            var gameObject = new GameObject("K2C.Touch");
            gameObject.hideFlags = HideFlags.HideInHierarchy;
            DontDestroyOnLoad(gameObject);
            _instance = gameObject.AddComponent<TouchBridge>();
            Trace.Log("touch: " + (Application.platform == RuntimePlatform.WebGLPlayer ? "phone browser" : "Android touch screen") +
                      ", touch paths on (screen " + Screen.width + "x" + Screen.height +
                      ", " + Screen.dpi + " dpi)");
        }

        private void Update()
        {
            var began = false;
            for (var i = 0; i < Input.touchCount; i++)
                if (Input.GetTouch(i).phase == TouchPhase.Began) began = true;
            UpdateControlScheme(began);
            BiomeSelectTaps();
            BackKey();
            ReportTargets();
            Observe();
            TextFieldFocus();
        }

        // ---- text fields and the soft keyboard ---------------------------------------------------

        private string _lastTextField = "";

        // Unity UI's InputField opens the soft keyboard on Android only when the keyboard does not
        // allow in-place editing; with a hardware keyboard reported (the emulator always reports
        // one) it edits in place. Logged so a run shows which of the two happened.
        private void TextFieldFocus()
        {
            var events = UnityEngine.EventSystems.EventSystem.current;
            var selected = events != null ? events.currentSelectedGameObject : null;
            var field = selected != null ? selected.GetComponent<InputField>() : null;
            var line = field == null || !field.isFocused ? "" :
                "touch: text field " + field.name + " focused: soft keyboard " + (TouchScreenKeyboard.visible ? "open" : "not open") +
                " (supported " + TouchScreenKeyboard.isSupported + ", in-place editing " + TouchScreenKeyboard.isInPlaceEditingAllowed +
                ", keyboard type " + field.keyboardType + ")";
            if (line == _lastTextField) return;
            if (line.Length == 0) Trace.Log("touch: text field left (soft keyboard " + (TouchScreenKeyboard.visible ? "open" : "closed") + ")");
            else Trace.Log(line);
            _lastTextField = line;
        }

        // ---- control scheme --------------------------------------------------------------------

        private void UpdateControlScheme(bool touchBegan)
        {
            // Language initialises itself from the Loader scene; wait for the game to do that.
            if (!Language._initialized || !SingletonMonoBehaviour<Loader>.InstExists) return;
            if (!_schemeSet || (touchBegan && Language.controlScheme != ControlScheme.Touch))
            {
                var before = Language.controlScheme;
                _schemeSet = true;
                Language.SetTouch();
                _touchSchemeSince = ReInput.isReady ? ReInput.time.unscaledTime : 0.0;
                Trace.Log("touch: control scheme " + before + " -> Touch");
                return;
            }
            if (Language.controlScheme != ControlScheme.Touch || !ReInput.isReady) return;
            if (BackKeyRecent())
            {
                // The back key is not a keyboard: keep the touch prompts (see
                // TouchHooks.Language_CheckLastControllerInput).
                _touchSchemeSince = ReInput.time.unscaledTime;
                return;
            }
            // A key or pad pressed after the switch to touch: let the game's own detection pick
            // the matching prompts again (it only reacts to a controller it has not seen last).
            var player = ReInput.players.GetPlayer(0);
            var last = player.controllers.GetLastActiveController();
            if (last == null || (last.type != ControllerType.Keyboard && last.type != ControllerType.Joystick)) return;
            if (last.GetLastTimeActive() <= _touchSchemeSince) return;
            Language.lastKnownController = null;
            Language.CheckLastControllerInput(player);
            Trace.Log("touch: " + last.type + " used, control scheme -> " + Language.controlScheme);
        }

        // ---- biome, difficulty and monarch select ---------------------------------------------

        private static BiomeSelect CurrentBiomeSelect()
        {
            if (!SingletonMonoBehaviour<Loader>.InstExists) return null;
            var select = SingletonMonoBehaviour<Loader>.Inst._biomeSelect;
            return select != null && select._isShown ? select : null;
        }

        private static void BiomeSelectTaps()
        {
            var select = CurrentBiomeSelect();
            if (select == null || (!select._touchToContinue && !select._touchToGoBack)) return;
            var forward = select._touchToContinue;
            select._touchToContinue = false;
            select._touchToGoBack = false;
            if (!TouchHooks.AcceptsInput(select))
            {
                Trace.Log("biome select: tap ignored (screen busy)");
                return;
            }
            Trace.Log("biome select: tap " + (forward ? "continue" : "back") + " on " + select._activeScreen);
            select.MoveScreenVertical(forward ? -1 : 1);
        }

        // ---- Android back key (Unity reports it as Escape) -----------------------------------

        private static void BackKey()
        {
            if (!Input.GetKeyDown(KeyCode.Escape)) return;
            var player = ReInput.isReady ? ReInput.players.GetPlayer(0) : null;
            var select = CurrentBiomeSelect();
            // Rewired maps Escape to the pause action (5), which menus and popups also take as
            // cancel. The biome select's screens only go back on the back action (6), which
            // desktop keyboards have on another key: go back for it there.
            var pauseOnly = player != null && player.GetButtonDown(5) && !player.GetButtonDown(6);
            if (player != null && (player.GetButtonDown(6) || pauseOnly) && !(pauseOnly && select != null && !select._pauseInput))
            {
                Trace.Log("back key: handled by the game's own input (Rewired)");
                return;
            }

            if (select != null)
            {
                if (select._pauseInput)
                {
                    var menu = SingletonMonoBehaviour<Menu>.InstExists ? SingletonMonoBehaviour<Menu>.Inst : null;
                    if (menu != null && menu.ParentalGatePrompt.gameObject.activeInHierarchy) menu.ParentalGatePrompt.Close();
                    else if (select._promoPopup.gameObject.activeInHierarchy) select._promoPopup.Close();
                    else if (select._peacefulDifficultyPopup.gameObject.activeInHierarchy)
                        select._peacefulDifficultyPopup.Close(select.OnPeacefulPopupClosed);
                    Trace.Log("back key: closed the biome select popup");
                }
                else if (select._activeScreen != BiomeSelect.Screen.BiomeSelect && TouchHooks.AcceptsInput(select))
                {
                    Trace.Log("back key: biome select back from " + select._activeScreen);
                    select.MoveScreenVertical(1);
                }
                else Trace.Log("back key: nothing to go back to on " + select._activeScreen);
                return;
            }

            if (SingletonMonoBehaviour<Menu>.InstExists && SingletonMonoBehaviour<Menu>.Inst.gameObject.activeInHierarchy)
            {
                var menu = SingletonMonoBehaviour<Menu>.Inst;
                if (menu.promoPopup.gameObject.activeInHierarchy || menu.parentalGatePrompt.gameObject.activeInHierarchy)
                {
                    menu.promoPopup.Close();
                    menu.parentalGatePrompt.Close();
                    Trace.Log("back key: closed the menu popup");
                }
                else
                {
                    menu.OnCancel();
                    Trace.Log("back key: menu back (depth now " + menu.targetDepth.value + ")");
                }
                return;
            }

            var game = CurrentGame();
            if (game != null && game.InPlayableState)
            {
                game.TryShowMenu(0);
                Trace.Log("back key: pause menu requested");
            }
        }

        // ---- tap targets --------------------------------------------------------------------------
        // "touch target <name> <x> <y> <w> <h>" lines (adb screen pixels, origin top left) tell a
        // test driver (k2c/touch.py) where the game's touch buttons are once a screen has settled.

        private string _biomeTargets;
        private bool _promoOpen;

        private void ReportTargets()
        {
            var select = CurrentBiomeSelect();
            if (select != null && TouchHooks.BiomeTouchLayout && select._readInputRoutine != null)
            {
                var settled = Mathf.Abs(select._biomeSelectScreen.anchoredPosition.y - select._targetScreenY) < 1f;
                var screen = select._activeScreen.ToString();
                if (settled && screen != _biomeTargets)
                {
                    _biomeTargets = screen;
                    switch (select._activeScreen)
                    {
                        case BiomeSelect.Screen.BiomeSelect:
                            Target("select", select._touchSelectBiomeButton, screen);
                            Target("swipe", select._scrollHandlerBiome != null ? select._scrollHandlerBiome.gameObject : null, screen);
                            break;
                        case BiomeSelect.Screen.DifficultySelect:
                            Target("select", select._touchSelectDifficultyButton, screen);
                            Target("back", select._touchBackDifficultyButton, screen);
                            Target("swipe", select._scrollHandlerDifficulty != null ? select._scrollHandlerDifficulty.gameObject : null, screen);
                            break;
                        default:
                            Target("select", select._touchSelectSkinButton, screen);
                            Target("back", select._touchBackSkinButton, screen);
                            Target("swipe", select._scrollHandlerSkin != null ? select._scrollHandlerSkin.gameObject : null, screen);
                            break;
                    }
                }
            }
            else _biomeTargets = null;

            var menu = SingletonMonoBehaviour<Menu>.InstExists ? SingletonMonoBehaviour<Menu>.Inst : null;
            PromoPopup promo = null;
            if (select != null && select._promoPopup != null && select._promoPopup.gameObject.activeInHierarchy) promo = select._promoPopup;
            else if (menu != null && menu.promoPopup != null && menu.promoPopup.gameObject.activeInHierarchy) promo = menu.promoPopup;
            if ((promo != null) != _promoOpen)
            {
                _promoOpen = promo != null;
                Trace.Log("touch: DLC promotion popup " + (_promoOpen ? "open" : "closed"));
            }

            UiButtons();
        }

        // Every 0.5 s, list the controls a tap can operate (buttons, toggles, text fields, ...).
        // Report them once the list stayed the same for two samples (panels and popups slide in),
        // and again whenever it changes, a toggle flips or a field's text changes.
        private string _uiSample;
        private string _uiReported;
        private float _uiNext;

        private void UiButtons()
        {
            if (Time.unscaledTime < _uiNext) return;
            _uiNext = Time.unscaledTime + 0.5f;
            var controls = TappableControls();
            var signature = new System.Text.StringBuilder();
            foreach (var control in controls)
            {
                var rect = TouchDiagnostics.ScreenRect(control.gameObject);
                signature.Append(control.GetInstanceID()).Append(':').Append((int)rect.x).Append(',').Append((int)rect.y)
                    .Append(':').Append(Describe(control)).Append(';');
            }
            var text = signature.ToString();
            var settled = text == _uiSample;
            _uiSample = text;
            if (!settled || text == _uiReported) return;
            _uiReported = text;
            foreach (var control in controls)
                Target("ui." + ControlName(control), control.gameObject, control.name + Describe(control));
            Trace.Log("touch: " + controls.Count + " ui buttons reported");
        }

        private static System.Collections.Generic.List<Selectable> TappableControls()
        {
            var scale = TouchDiagnostics.NativeScale;
            float width = Screen.width * scale, height = Screen.height * scale;
            var found = new System.Collections.Generic.List<Selectable>();
            foreach (var control in FindObjectsByType<Selectable>(FindObjectsSortMode.None))
            {
                if (!control.isActiveAndEnabled || !control.IsInteractable()) continue;
                if (control is Scrollbar || !Reachable(control)) continue;
                var rect = TouchDiagnostics.ScreenRect(control.gameObject);
                if (rect.width < 1f || rect.height < 1f || rect.xMax <= 0f || rect.yMax <= 0f || rect.x >= width || rect.y >= height)
                    continue;
                found.Add(control);
            }
            found.Sort((a, b) => a.GetInstanceID().CompareTo(b.GetInstanceID()));
            return found;
        }

        /// <summary>
        /// Whether a tap can reach <paramref name="control"/> as far as its canvas groups go: none
        /// of them, up to one that ignores its parents, lets taps through (blocksRaycasts off) or
        /// is drawn fully transparent. The Mod page's rows scrolled out of sight are such controls
        /// (docs/port/mod-settings.md, "Room"): active and in the pad's path, but not tappable, so
        /// they are left out of the report.
        /// </summary>
        public static bool Reachable(Selectable control)
        {
            if (control == null) return false;
            for (var at = control.transform; at != null; at = at.parent)
            {
                var ignoreParents = false;
                foreach (var group in at.GetComponents<CanvasGroup>())
                {
                    if (!group.enabled) continue;
                    if (!group.blocksRaycasts || group.alpha <= 0.01f) return false;
                    ignoreParents |= group.ignoreParentGroups;
                }
                if (ignoreParents) break;
            }
            return true;
        }

        /// <summary>The method a control calls (as wired in the scene), or its object name.</summary>
        private static string ControlName(Selectable control)
        {
            UnityEngine.Events.UnityEventBase wired = null;
            if (control is Button button) wired = button.onClick;
            else if (control is Toggle toggle) wired = toggle.onValueChanged;
            else if (control is Slider slider) wired = slider.onValueChanged;
            var action = wired != null && wired.GetPersistentEventCount() > 0 ? wired.GetPersistentMethodName(0) : "";
            return (string.IsNullOrEmpty(action) ? control.name : action).Replace(' ', '_');
        }

        // What the control shows: a toggle's state, a field's text, or a button's label.
        private static string Describe(Selectable control)
        {
            if (control is InputField field) return " field \"" + OneLine(field.text) + "\"" + (field.readOnly ? " read-only" : "");
            var label = control.GetComponentInChildren<Text>();
            var shown = label != null ? " \"" + OneLine(label.text) + "\"" : "";
            if (control is Toggle toggle) return (toggle.isOn ? " on" : " off") + shown;
            return shown;
        }

        private static string OneLine(string text)
        {
            text = (text ?? "").Replace('\n', ' ').Replace('\r', ' ').Trim();
            return text.Length > 40 ? text.Substring(0, 40) : text;
        }

        private static void Target(string name, GameObject gameObject, string context)
        {
            if (gameObject == null || !gameObject.activeInHierarchy) return;
            var rect = TouchDiagnostics.ScreenRect(gameObject);
            Trace.Log("touch target " + name + " " + rect.x.ToString("0") + " " + rect.y.ToString("0") + " " +
                      rect.width.ToString("0") + " " + rect.height.ToString("0") + " (" + context + ")");
        }

        // ---- observation -----------------------------------------------------------------------

        private static global::Game CurrentGame()
        {
            if (!SingletonMonoBehaviour<Managers>.InstExists) return null;
            return SingletonMonoBehaviour<Managers>.Inst.game;
        }

        private void Observe()
        {
            var game = CurrentGame();
            if (game == null) return;
            var state = game.state.ToString();
            if (state != _lastGameState)
            {
                Trace.Log("touch: game state " + (_lastGameState ?? "-") + " -> " + state);
                _lastGameState = state;
            }
            var menuOpen = SingletonMonoBehaviour<Menu>.InstExists && SingletonMonoBehaviour<Menu>.Inst.gameObject.activeSelf;
            if (menuOpen != _lastMenuOpen)
            {
                Trace.Log("touch: menu " + (menuOpen ? "open" : "closed") + " (game state " + state + ", time scale " + Time.timeScale + ")");
                _lastMenuOpen = menuOpen;
            }

            var controls = SingletonMonoBehaviour<Managers>.Inst.touchControls;
            if (controls == null || !controls._initialized) return;
            var handler = controls._touchHandler;
            if (!_gameDumped && handler != null && game.InPlayableState)
            {
                // Pixel values in device pixels (what adb uses); the game works in its reduced
                // render resolution (see TouchDiagnostics.NativeScale).
                _gameDumped = true;
                var scale = TouchDiagnostics.NativeScale;
                var custom = ReInput.isReady ? ReInput.players.GetPlayer(0).controllers.GetControllerWithTag<CustomController>(TouchControls.TouchControllerTag) : null;
                Trace.Log("touch: in-game touch " + (controls.touchEnabled ? "enabled" : "DISABLED") +
                          ", Rewired touch controller " + (custom != null ? "'" + custom.name + "' id " + custom.id : "MISSING") +
                          ", handler controller " + (handler._controller != null ? "set" : "MISSING") +
                          ", deadzone " + (controls._deadzoneInner * scale).ToString("0") + "-" + (controls._deadzoneOuter * scale).ToString("0") + " px" +
                          ", menu corner " + (controls._menuRegionMaxX * scale).ToString("0") + " px" +
                          ", tap max " + controls.tapMaxDuration + " s, game screen " + Screen.width + "x" + Screen.height +
                          " (x" + scale.ToString("0.##") + " to device), coop " + Managers.COOP_ENABLED);
                TouchDiagnostics.DumpInputModule();
                // TouchPlayerHandler opens the pause menu for a touch that starts in this square.
                var corner = (controls._menuRegionMaxX * scale).ToString("0");
                Trace.Log("touch target game.menu 0 0 " + corner + " " + corner + " (top left corner)");
            }
            if (handler == null || !controls.touchEnabled) return;

            var player = SingletonMonoBehaviour<Managers>.Inst.kingdom != null ? SingletonMonoBehaviour<Managers>.Inst.kingdom.playerOne : null;
            var input = "h=" + handler._horizontalInput + " gallop=" + handler._gallopInput + " pay=" + handler._payInput +
                        " ability=" + handler._rulerAbilityInput;
            if (input == _lastHandler && Time.realtimeSinceStartup < _nextHandlerLog) return;
            if (input == _lastHandler && Input.touchCount == 0) return;
            _lastHandler = input;
            _nextHandlerLog = Time.realtimeSinceStartup + 0.5f;
            Trace.Log("touch: handler " + input + " touches=" + Input.touchCount +
                      (player != null ? " monarch x=" + player.transform.position.x.ToString("0.00") + " coins=" + player.coins +
                                        " speed=" + player.actionState : ""));
        }
    }
}
