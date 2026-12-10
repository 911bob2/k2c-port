// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using UnityEngine;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// What kind of device the browser is on. <see cref="Phone"/> (touch controls and the Android
    /// port's look) is decided once, the first time it is asked (by then the page and the engine
    /// are up, so the browser's answers are known): K2C_TOUCH from the page config ("0" off, "1"
    /// on), else a touch screen whose primary pointer is coarse or that the browser reports as
    /// mobile (WebRules.DecideTouch). Off the browser it is false.
    /// </summary>
    public static class WebDevice
    {
        private static int _phone = -1;

        /// <summary>The inputs of the decision, for the boot line.</summary>
        public static string Inputs { get; private set; } = "";

        public static bool Phone
        {
            get
            {
                if (_phone >= 0) return _phone == 1;
                if (!WebPage.IsWeb) return false;
                var setting = ModEnv.Get(Android.TouchInput.Variable, null);
                var touchSupported = Input.touchSupported;
                var maxTouch = WebPage.MaxTouchPoints;
                var coarse = WebPage.CoarsePointer;
                var mobile = Application.isMobilePlatform || SystemInfo.deviceType == DeviceType.Handheld;
                var decided = WebRules.DecideTouch(setting, touchSupported, maxTouch, coarse, mobile);
                Inputs = "K2C_TOUCH=" + (setting ?? "unset") + " touchSupported=" + touchSupported + " maxTouchPoints=" + maxTouch +
                         " pointerCoarse=" + coarse + " mobile=" + mobile + " (" + SystemInfo.deviceType + ")";
                _phone = decided ? 1 : 0;
                Trace.Log("[k2c-web] device: " + (decided ? "phone (touch controls, mobile look)" : "desktop look") + "; " + Inputs);
                return decided;
            }
        }

        /// <summary>Density of the canvas's drawing buffer in dots per inch (WebRules.CanvasDpi).</summary>
        public static float CanvasDpi
        {
            get
            {
                var scale = WebPage.CanvasBufferScale;
                if (!(scale > 0)) scale = WebPage.DevicePixelRatio;
                return WebRules.CanvasDpi(scale, Phone);
            }
        }
    }
}
