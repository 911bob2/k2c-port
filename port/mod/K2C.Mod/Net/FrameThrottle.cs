// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System.Diagnostics;
using System.Threading;
using UnityEngine;

namespace K2C.Mod.Net
{
    /// <summary>
    /// Test aid (automation <c>net_test_fps</c>): holds every frame to at least 1/fps seconds by
    /// sleeping on the main thread, so a fast test machine behaves like a slow device. Off (0)
    /// unless a test turns it on. In a browser a sleep would block the page's only thread (and
    /// the socket events with it), so there the engine's own frame rate setting does it
    /// (Application.targetFrameRate, restored when the throttle is turned off).
    /// </summary>
    internal static class FrameThrottle
    {
        private static readonly Stopwatch Clock = Stopwatch.StartNew();
        private static long _frameStartTicks;
        private static long _frameTicks;
        private static int? _savedTargetFrameRate;

        public static float Fps { get; private set; }

        public static void Set(float fps)
        {
            Fps = fps > 0f ? fps : 0f;
            if (Application.platform == RuntimePlatform.WebGLPlayer)
            {
                _frameTicks = 0;                 // Tick never sleeps here
                if (Fps > 0f)
                {
                    if (_savedTargetFrameRate == null) _savedTargetFrameRate = Application.targetFrameRate;
                    Application.targetFrameRate = Mathf.Max(1, Mathf.RoundToInt(Fps));
                }
                else if (_savedTargetFrameRate != null)
                {
                    Application.targetFrameRate = _savedTargetFrameRate.Value;
                    _savedTargetFrameRate = null;
                }
                Trace.Log(Fps > 0f ? "net: frame rate set to " + Application.targetFrameRate + " per second (test, browser)"
                                   : "net: frame rate restored to " + Application.targetFrameRate + " (browser)");
                return;
            }
            _frameTicks = Fps > 0f ? (long)(Stopwatch.Frequency / Fps) : 0;
            _frameStartTicks = Clock.ElapsedTicks;
            Trace.Log(Fps > 0f ? "net: frames held to " + Fps + " per second (test)" : "net: frame rate unheld");
        }

        /// <summary>Once per frame.</summary>
        public static void Tick()
        {
            if (_frameTicks <= 0) return;
            var left = _frameTicks - (Clock.ElapsedTicks - _frameStartTicks);
            if (left > 0) Thread.Sleep((int)(left * 1000 / Stopwatch.Frequency));
            _frameStartTicks = Clock.ElapsedTicks;
        }
    }
}
