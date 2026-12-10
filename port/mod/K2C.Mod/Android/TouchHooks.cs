// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using Rewired;
using UnityEngine;
using UnityEngine.EventSystems;

namespace K2C.Mod.Android
{
    /// <summary>
    /// Hooks (port/mod/plan.d/android.json) that put back the touch paths the desktop build switched
    /// off: the biome, difficulty and monarch select's tap buttons and swipe areas, the campaign
    /// slots' swipe, and touch prompts that survive the Android back key. Each hook does nothing
    /// unless <see cref="TouchInput.Active"/>.
    /// </summary>
    public static class TouchHooks
    {
        /// <summary>True while the biome select shows its touch buttons instead of key prompts.</summary>
        public static bool BiomeTouchLayout { get; private set; }

        private static float _swipeAccumulated;
        private static int _swipeSteps;
        private static bool _swipeIgnored;

        // Language.CheckLastControllerInput switches the prompts to the controller used last. The
        // Android back key reaches Rewired as the keyboard's Escape, which would swap the touch
        // prompts for key prompts every time back is pressed. Ignore the keyboard while only the
        // back key was used; any other key still switches (see TouchBridge.UpdateControlScheme).
        public static bool Language_CheckLastControllerInput(Rewired.Player player)
        {
            if (!TouchInput.Active || Language.controlScheme != ControlScheme.Touch || player == null) return false;
            if (!TouchBridge.BackKeyRecent()) return false;
            var last = player.controllers.GetLastActiveController();
            if (last == null || last.type != ControllerType.Keyboard) return false;
            Language.lastKnownController = last;
            return true;
        }

        // BiomeSelect.SetUpInput: the desktop build hard-codes the key-prompt layout. On a touch
        // screen show the touch buttons and swipe areas instead, as the mobile build does.
        public static bool BiomeSelect_SetUpInput(BiomeSelect self)
        {
            if (!TouchInput.Active) return false;
            TouchDiagnostics.DumpBiomeSelect(self);
            ApplyBiomeLayout(self, Language.controlScheme == ControlScheme.Touch || !Language._initialized);
            return true;
        }

        // BiomeSelect.SetControlScheme runs when the screen opens and whenever the control scheme
        // changes: follow it, so a hardware keyboard or gamepad gets its key prompts back.
        public static bool BiomeSelect_SetControlScheme(BiomeSelect self)
        {
            if (TouchInput.Active) ApplyBiomeLayout(self, Language.controlScheme == ControlScheme.Touch);
            return false;
        }

        // BiomeSelect.SetSelectBiomeButtonActive toggles the "select" key prompt (demo builds hide
        // it on biomes the demo does not include). In the touch layout it toggles the tap button.
        public static bool BiomeSelect_SetSelectBiomeButtonActive(BiomeSelect self, bool active)
        {
            if (!TouchInput.Active || !BiomeTouchLayout) return false;
            if (self._touchSelectBiomeButton != null) self._touchSelectBiomeButton.SetActive(active);
            if (self._selectBiomeButton != null) self._selectBiomeButton.SetActive(false);
            return true;
        }

        // BiomeSelect.OnValueChanged(float): wired in the scene to the swipe areas (ScrollHandler
        // onDrag, pixels moved this frame). The desktop build left it empty.
        public static void BiomeSelect_OnValueChanged(BiomeSelect self, float delta)
        {
            if (!TouchInput.Active) return;
            if (!AcceptsInput(self))
            {
                if (!_swipeIgnored) Trace.Log("biome select: swipe ignored (screen busy)");
                _swipeIgnored = true;
                return;
            }
            var step = StepPixels(self);
            var side = TouchInput.SwipeSteps(ref _swipeAccumulated, delta, step);
            while (side != 0)
            {
                _swipeSteps++;
                Turn(self, side, "drag");
                side = TouchInput.SwipeSteps(ref _swipeAccumulated, 0f, step);
            }
        }

        // BiomeSelect.OnEndDrag(): end of a swipe. A short flick that never reached a full step
        // still turns the carousel by one.
        public static void BiomeSelect_OnEndDrag(BiomeSelect self)
        {
            if (!TouchInput.Active) return;
            var accumulated = _swipeAccumulated;
            var steps = _swipeSteps;
            _swipeAccumulated = 0f;
            _swipeSteps = 0;
            _swipeIgnored = false;
            if (steps > 0 || !AcceptsInput(self)) return;
            var minimum = Mathf.Max(24f, 0.15f * StepPixels(self));
            if (Mathf.Abs(accumulated) >= minimum) Turn(self, accumulated < 0f ? 1 : -1, "flick");
        }

        // UI.ManualScrollRect.OnEndDrag: the campaign slots' scroll view adds up the drag distance
        // and the desktop build drops it when the drag ends. Turn one slot per swipe, and update
        // the slots the way the menu does after a stick or key press (SaveSlotsMenu.Update).
        public static void ManualScrollRect_OnEndDrag(UI.ManualScrollRect self, PointerEventData eventData)
        {
            if (!TouchInput.Active || self == null) return;
            var delta = self._dragDeltaX;
            self._dragDeltaX = 0f;
            if (self.IsAnimating) return;
            var canvas = self.GetComponentInParent<Canvas>();
            var scale = canvas != null ? canvas.rootCanvas.scaleFactor : 1f;
            if (Mathf.Abs(delta) < Mathf.Max(32f, 40f * scale)) return;
            if (!(delta < 0f ? self.ScrollRight() : self.ScrollLeft())) return;
            var menu = self.GetComponentInParent<UI.SaveSlotsMenu>();
            if (menu != null && menu._saveDataPanels != null && self.SelectedIndex < menu._saveDataPanels.Count)
            {
                if (self.PreviouslySelectedIndex >= 0 && self.PreviouslySelectedIndex < menu._saveDataPanels.Count)
                    menu._saveDataPanels[self.PreviouslySelectedIndex].SetConfirmationVisible(isVisible: false);
                var target = menu._saveDataPanels[self.SelectedIndex].GetNavigationTarget();
                if (menu._eventSystem != null) menu._eventSystem.SetSelectedGameObject(target.gameObject);
                menu.UpdateBackButtonNavigation(target);
            }
            Trace.Log("campaign slots: swipe " + (delta < 0f ? "left" : "right") + " -> slot " + self.SelectedIndex);
        }

        /// <summary>The biome select is up, reads input, and has finished scrolling between screens.</summary>
        public static bool AcceptsInput(BiomeSelect self)
        {
            if (self == null || !self._isShown || self._pauseInput || self._readInputRoutine == null) return false;
            var remaining = Mathf.Abs(self._biomeSelectScreen.anchoredPosition.y - self._targetScreenY);
            return remaining < self._screenScrollDist / self._waitForInputWhenScrollingModifier;
        }

        public static void ApplyBiomeLayout(BiomeSelect self, bool touch)
        {
            if (self == null) return;
            if (BiomeTouchLayout != touch) Trace.Log("biome select: " + (touch ? "touch buttons" : "key prompts"));
            BiomeTouchLayout = touch;
            // The swipe areas are invisible: keep them on a touch screen whatever the prompts show,
            // so the first swipe after using a key or pad already turns the carousel.
            SetActive(self._scrollHandlerBiome != null ? self._scrollHandlerBiome.gameObject : null, true);
            SetActive(self._scrollHandlerDifficulty != null ? self._scrollHandlerDifficulty.gameObject : null, true);
            SetActive(self._scrollHandlerSkin != null ? self._scrollHandlerSkin.gameObject : null, true);
            SetActive(self._touchSelectBiomeButton, touch);
            SetActive(self._touchSelectDifficultyButton, touch);
            SetActive(self._touchBackDifficultyButton, touch);
            SetActive(self._touchSelectSkinButton, touch);
            SetActive(self._touchBackSkinButton, touch);
            SetActive(self._selectBiomeButton, !touch);
            SetActive(self._selectDifficultyButton, !touch);
            SetActive(self._difficultyBackButton, !touch);
            SetActive(self._selectSkinButton, !touch);
            SetActive(self._skinBackButton, !touch);
        }

        private static void SetActive(GameObject gameObject, bool active)
        {
            if (gameObject != null && gameObject.activeSelf != active) gameObject.SetActive(active);
        }

        private static void Turn(BiomeSelect self, int side, string how)
        {
            self.MoveScreenHorizontal(side > 0 ? Side.Right : Side.Left);
            Trace.Log("biome select: swipe (" + how + ") turned " + self._activeScreen + " " + (side > 0 ? "right" : "left") +
                      " -> biome " + self._selectedBiome + ", difficulty " + self._selectedDifficultyIndex + ", monarch " + self._selectedSkin);
        }

        /// <summary>Screen pixels of finger travel for one carousel item on the active screen.</summary>
        private static float StepPixels(BiomeSelect self)
        {
            float width;
            switch (self._activeScreen)
            {
                case BiomeSelect.Screen.DifficultySelect: width = self._difficultySelectorWidth; break;
                case BiomeSelect.Screen.SkinSelect: width = self._skinSelectorWidth; break;
                default: width = self._biomeSelectorWidth; break;
            }
            var canvas = self._biomeSelectorParent != null ? self._biomeSelectorParent.GetComponentInParent<Canvas>() : null;
            var scale = canvas != null ? canvas.rootCanvas.scaleFactor : 1f;
            return Mathf.Max(48f, width * scale * 0.5f);
        }
    }
}
