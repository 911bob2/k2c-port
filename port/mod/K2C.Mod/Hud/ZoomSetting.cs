// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Globalization;
using K2C.Mod.Settings;
using Coatsink.Common;
using UnityEngine;

namespace K2C.Mod.Hud
{
    /// <summary>
    /// "Zoom": the game's pixel scale (ScreenManager.Zoom, screen pixels per game pixel) as a
    /// stored setting. The game itself goes back to its smallest scale for the screen
    /// (ScreenManager.MinZoom) at every start and every screen size change; its own options row
    /// changes the scale only until then. Option 0, "Game default", leaves all of that alone.
    /// Option n picks the n-th valid step (MinZoom + n - 1, capped at MaxZoom) and applies it
    /// again whenever the game resets the scale. Only the camera changes: no game state.
    /// </summary>
    public static class ZoomSetting
    {
        public const string Key = "view.zoom";
        public const string DefaultOption = "Game default";

        // Before the screen is known the entry has placeholder options (and stays hidden).
        private const int PlaceholderSteps = 16;
        private static readonly int[] NoSteps = new int[0];
        private static int[] _steps = NoSteps;
        private static int _lastWidth, _lastHeight, _lastZoom, _min = -1, _max = -1;
        private static bool _apply;
        private static string _lastSource = "";

        public static void Register()
        {
            RegisterWith(NoSteps);
        }

        private static void RegisterWith(int[] steps)
        {
            _steps = steps;
            var options = new List<string> { DefaultOption };
            foreach (var step in steps) options.Add(step.ToString(CultureInfo.InvariantCulture) + "x");
            // Before the screen is known: placeholders, so that a stored index still reads as itself.
            if (steps.Length == 0)
                for (var n = 1; n <= PlaceholderSteps; n++) options.Add("step " + n.ToString(CultureInfo.InvariantCulture));
            ModSettings.RegisterChoice(Key, "Zoom",
                "How large the game draws its pixels, kept across restarts. Game default: the choice of the game.",
                options.ToArray(), 0, _ => _apply = true, () => _steps.Length > 1);
        }

        /// <summary>The scales the current screen allows, smallest first.</summary>
        public static int[] Steps => (int[])_steps.Clone();

        /// <summary>The scale the setting asks for, 0 for "Game default".</summary>
        public static int Target
        {
            get
            {
                var index = ModSettings.GetInt(Key);
                if (index <= 0 || _steps.Length == 0) return 0;
                return _steps[Mathf.Min(index, _steps.Length) - 1];
            }
        }

        /// <summary>What changed the scale last (for diagnostics): "setting", "reapplied", "game menu".</summary>
        public static string LastSource => _lastSource;

        internal static ScreenManager Screen =>
            SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst.screen : null;

        internal static void Tick()
        {
            var screen = Screen;
            if (screen == null) return;
            var width = UnityEngine.Screen.width;
            var height = UnityEngine.Screen.height;
            var resized = width != _lastWidth || height != _lastHeight;
            if (resized || screen.MinZoom != _min || screen.MaxZoom != _max)
            {
                _lastWidth = width;
                _lastHeight = height;
                _min = screen.MinZoom;
                _max = screen.MaxZoom;
                var steps = ValidSteps(screen.MinZoom, screen.MaxZoom);
                if (!SameSteps(steps, _steps))
                {
                    RegisterWith(steps);
                    Trace.Log("zoom: screen " + width + "x" + height + ", steps " + string.Join(",", Array.ConvertAll(steps, s => s.ToString())));
                }
                HudNumbers.Rescale();
            }
            var target = Target;
            if (target == 0)
            {
                _apply = false;
                _lastZoom = screen.Zoom;
                return;
            }
            if (screen.tempZoomLevel.HasValue)
            {
                // The game's monarch screen zooms out for itself and puts the scale back afterwards.
                _lastZoom = screen.Zoom;
                return;
            }
            var current = screen.Zoom;
            if (!_apply && !resized && current != _lastZoom && current != target && Array.IndexOf(_steps, current) >= 0 &&
                Menu.IsMenuShown)
            {
                // The player changed the scale with the game's own options row: keep that choice.
                _lastSource = "game menu";
                _lastZoom = current;
                ModSettings.SetInt(Key, Array.IndexOf(_steps, current) + 1);
                _apply = false;
                return;
            }
            if (current != target)
            {
                screen.Zoom = target;
                _lastSource = _apply ? "setting" : "reapplied";
                Trace.Log("zoom: " + current + "x -> " + screen.Zoom + "x (" + _lastSource + ")");
            }
            _apply = false;
            _lastZoom = screen.Zoom;
        }

        /// <summary>The values ScreenManager.Zoom can take: MinZoom..MaxZoom (its clamp gives MaxZoom when the range is empty).</summary>
        internal static int[] ValidSteps(int min, int max)
        {
            if (max < min) return new[] { max };
            var steps = new int[max - min + 1];
            for (var n = 0; n < steps.Length; n++) steps[n] = min + n;
            return steps;
        }

        private static bool SameSteps(int[] a, int[] b)
        {
            if (a.Length != b.Length) return false;
            for (var n = 0; n < a.Length; n++)
                if (a[n] != b[n]) return false;
            return true;
        }
    }
}
