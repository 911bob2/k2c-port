// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using UnityEngine;

namespace K2C.Mod.Android
{
    /// <summary>
    /// Whether the port runs the game's touch paths. The desktop build this port is compiled
    /// from had its mobile input code switched off at the studio's build time; the touch hooks
    /// switch it back on, but only on Android with a touch screen, or in a phone browser
    /// (Browser.WebDevice.Phone). Everywhere else every touch
    /// hook returns without doing anything, so desktop behaviour stays exactly as it was.
    /// See docs/port/android-input.md.
    /// </summary>
    public static class TouchInput
    {
        /// <summary>"0" turns the touch paths off on Android (diagnostic: keyboard/gamepad only).</summary>
        public const string Variable = "K2C_TOUCH";
        public const string Property = "debug.k2c.touch";

        private static int _active = -1;

        public static bool Active
        {
            get
            {
                if (_active >= 0) return _active == 1;
                // In a browser: a phone (or K2C_TOUCH=1) gets the Android port's touch paths
                // (Browser.WebDevice, docs/port/android-input.md, "In a browser").
                if (Application.platform == RuntimePlatform.WebGLPlayer) _active = Browser.WebDevice.Phone ? 1 : 0;
                else _active = Decide(Application.platform == RuntimePlatform.Android, Input.touchSupported,
                                      ModEnv.Get(Variable, Property)) ? 1 : 0;
                return _active == 1;
            }
        }

        /// <summary>The rule behind <see cref="Active"/>, kept free of engine calls.</summary>
        public static bool Decide(bool android, bool touchScreen, string setting)
        {
            if (!android || !touchScreen) return false;
            return setting == null || setting.Trim() != "0";
        }

        /// <summary>
        /// One carousel step for a horizontal drag of <paramref name="pixels"/> screen pixels:
        /// -1 (towards the left item), +1 (towards the right item) or 0, given the step size.
        /// A finger moving left brings the item on the right to the centre.
        /// </summary>
        public static int SwipeSteps(ref float accumulated, float pixels, float stepPixels)
        {
            accumulated += pixels;
            if (stepPixels <= 0f || Mathf.Abs(accumulated) < stepPixels) return 0;
            var side = accumulated < 0f ? 1 : -1;
            accumulated += side * stepPixels;
            return side;
        }
    }
}
