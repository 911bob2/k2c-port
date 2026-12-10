// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using UnityEngine;

namespace K2C.Mod.Settings
{
    /// <summary>
    /// Installs the settings page, the HUD numbers and the zoom setting, and runs them each frame
    /// from one hidden object. Installed once from the bootstrap, on every platform.
    /// </summary>
    internal sealed class SettingsRuntime : MonoBehaviour
    {
        private static SettingsRuntime _instance;
        private readonly List<Func<bool>> _pending = new List<Func<bool>>();

        public static void Install()
        {
            if (_instance != null) return;
            try
            {
                var gameObject = new GameObject("K2C.Settings");
                gameObject.hideFlags = HideFlags.HideInHierarchy;
                DontDestroyOnLoad(gameObject);
                _instance = gameObject.AddComponent<SettingsRuntime>();
                Hud.HudNumbers.Register();
                Hud.ZoomSetting.Register();
                SettingsCommands.Install();
                Trace.Log("mod settings: installed (" + ModSettings.Entries.Count + " entries)");
            }
            catch (Exception error)
            {
                Debug.LogWarning("[K2C] mod settings: install failed: " + error);
            }
        }

        /// <summary>Runs <paramref name="step"/> every frame until it returns true (for commands that answer later).</summary>
        internal static void AddPending(Func<bool> step)
        {
            if (_instance != null) _instance._pending.Add(step);
        }

        private void Update()
        {
            Step("page", ModPage.Tick);
            Step("zoom", Hud.ZoomSetting.Tick);
            Step("update", Net.UpdateCheck.Tick);
            for (var n = _pending.Count - 1; n >= 0; n--)
            {
                bool done;
                try
                {
                    done = _pending[n]();
                }
                catch (Exception error)
                {
                    Debug.LogWarning("[K2C] mod settings: pending step failed: " + error);
                    done = true;
                }
                if (done) _pending.RemoveAt(n);
            }
        }

        private void LateUpdate()
        {
            // After the game has moved its cameras and the coin pouch for this frame.
            Step("hud", Hud.HudNumbers.Tick);
            Step("netinfo", Hud.NetOverlay.Tick); // after the numbers: it keeps clear of them
            Step("names", Net.Ui.UserBoxText.Tick); // the pause screen's name box in the pixel font
        }

        private static void Step(string what, Action action)
        {
            try
            {
                action();
            }
            catch (Exception error)
            {
                Trace.Once("settings.tick." + what, "mod settings: " + what + " failed: " + error);
            }
        }
    }
}
