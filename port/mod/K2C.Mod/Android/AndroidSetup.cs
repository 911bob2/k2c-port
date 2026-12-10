// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using UnityEngine;

namespace K2C.Mod.Android
{
    /// <summary>
    /// Player settings an Android build of the game sets for itself and the desktop build this
    /// port is compiled from does not. Applied once, before the first scene loads.
    /// </summary>
    public static class AndroidSetup
    {
        public const string FrameRateVariable = "K2C_FPS";
        public const string FrameRateProperty = "debug.k2c.fps";

        private static bool _applied;

        /// <summary>The frame rate the port asks for; 0 until <see cref="Apply"/> has run on Android.</summary>
        public static int FrameRate { get; private set; }

        public static void Apply()
        {
            if (_applied || Application.platform != RuntimePlatform.Android) return;
            _applied = true;
            TouchBridge.Install(); // touch support, see docs/port/android-input.md
            AppLifecycle.Install(); // save and pause menu when the app leaves the foreground; phone menus
            CloudAccount.Install(); // optional cloud saves: the relay's host for linking (docs/port/cloud-saves.md)

            // Without this the player runs at the mobile default of 30 frames per second. The game
            // paces itself by delta time, so it is asked for the display's own rate.
            var display = (int)Math.Round(Screen.currentResolution.refreshRateRatio.value);
            if (display < 30 || display > 240) display = 60;
            var requested = display;
            var wanted = ModEnv.Get(FrameRateVariable, FrameRateProperty);
            if (!string.IsNullOrEmpty(wanted) && int.TryParse(wanted, out var parsed) && parsed >= 15 && parsed <= 240)
                requested = parsed;
            QualitySettings.vSyncCount = 0;
            Application.targetFrameRate = requested;
            FrameRate = requested;

            // A game left alone on the table should not let the screen switch off mid-session.
            Screen.sleepTimeout = SleepTimeout.NeverSleep;

            Trace.Log("Android setup: display " + display + " Hz, frame rate " + requested);
            Diagnostics.RenderProbe.Install();
        }
    }
}
