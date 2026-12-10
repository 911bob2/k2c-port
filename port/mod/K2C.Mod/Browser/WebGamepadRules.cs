// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;

namespace K2C.Mod.Browser
{
    /// <summary>Which of the game's controller families a browser pad is shown as (prompts, maps).</summary>
    public enum PadFamily
    {
        Xbox = 0,
        PlayStation = 1,
        Nintendo = 2,
    }

    /// <summary>
    /// The game-independent rules of the browser gamepad (docs/port/android-input.md, "Gamepad in a
    /// browser"), kept free of Unity and Rewired so that tests/unit/web/pad compiles them alone:
    /// the W3C "standard" layout, the family a pad id belongs to, the stick dead zone and the
    /// bookkeeping of pads that come and go.
    /// </summary>
    public static class WebGamepadRules
    {
        // The W3C Gamepad "standard" mapping (https://w3c.github.io/gamepad/#remapping).
        public const int StandardAxes = 4;
        public const int StandardButtons = 17;
        public const int AxisLeftX = 0, AxisLeftY = 1, AxisRightX = 2, AxisRightY = 3;
        public const int ButtonBottom = 0, ButtonRight = 1, ButtonLeft = 2, ButtonTop = 3;
        public const int ButtonLeftBumper = 4, ButtonRightBumper = 5, ButtonLeftTrigger = 6, ButtonRightTrigger = 7;
        public const int ButtonBack = 8, ButtonStart = 9, ButtonLeftStick = 10, ButtonRightStick = 11;
        public const int ButtonDpadUp = 12, ButtonDpadDown = 13, ButtonDpadLeft = 14, ButtonDpadRight = 15;
        public const int ButtonHome = 16;

        /// <summary>Values one pad hands over per frame: the four axes, then the seventeen button values.</summary>
        public const int FrameLength = StandardAxes + StandardButtons;

        /// <summary>Slots the browser reports (navigator.getGamepads() has four in every browser).</summary>
        public const int Slots = 4;

        /// <summary>
        /// Stick dead zones, from Microsoft's XInput recommendation (XINPUT_GAMEPAD_LEFT_THUMB_DEADZONE
        /// 7849 and RIGHT 8689 of 32767); a trigger counts as pressed above 30 of 255.
        /// </summary>
        public const float LeftStickDeadZone = 0.24f;
        public const float RightStickDeadZone = 0.27f;
        public const float TriggerThreshold = 0.12f;
        public const float ButtonThreshold = 0.5f;

        /// <summary>
        /// Sony and Nintendo pads by the vendor id the browsers put into the pad's id (Chrome:
        /// "... (STANDARD GAMEPAD Vendor: 054c Product: 09cc)", Firefox: "054c-09cc-...") or by
        /// their names; everything else, XInput pads included, is shown as an Xbox pad, which is
        /// also what the game shows for a pad it does not know.
        /// </summary>
        public static PadFamily Family(string id)
        {
            var text = (id ?? "").ToLowerInvariant();
            if (HasVendor(text, "054c") || text.Contains("dualshock") || text.Contains("dualsense") ||
                text.Contains("playstation") || text.Contains("sony"))
                return PadFamily.PlayStation;
            if (HasVendor(text, "057e") || text.Contains("nintendo") || text.Contains("pro controller") ||
                text.Contains("joy-con"))
                return PadFamily.Nintendo;
            return PadFamily.Xbox;
        }

        private static bool HasVendor(string id, string vendor) =>
            id.Contains("vendor: " + vendor) || id.StartsWith(vendor + "-", StringComparison.Ordinal);

        /// <summary>
        /// A radial dead zone with the rest rescaled, so that a stick just past the dead zone gives a
        /// small value, not a jump: inside <paramref name="deadZone"/> (of the stick's travel) both
        /// axes are 0, at full travel the magnitude is 1. Results stay within -1..1.
        /// </summary>
        public static void DeadZone(ref float x, ref float y, float deadZone)
        {
            if (float.IsNaN(x) || float.IsInfinity(x)) x = 0f;
            if (float.IsNaN(y) || float.IsInfinity(y)) y = 0f;
            var magnitude = (float)Math.Sqrt(x * x + y * y);
            if (magnitude <= deadZone || magnitude <= 0f)
            {
                x = 0f;
                y = 0f;
                return;
            }
            var scaled = Math.Min(1f, (magnitude - deadZone) / (1f - deadZone));
            x = Clamp(x / magnitude * scaled);
            y = Clamp(y / magnitude * scaled);
        }

        /// <summary>A trigger's value with values up to <see cref="TriggerThreshold"/> taken as 0.</summary>
        public static float Trigger(float value)
        {
            if (float.IsNaN(value) || value <= TriggerThreshold) return 0f;
            return value >= 1f ? 1f : value;
        }

        public static bool Pressed(float value) => value > ButtonThreshold;

        private static float Clamp(float value) => value < -1f ? -1f : value > 1f ? 1f : value;

        /// <summary>
        /// What changed in the slots since the last frame. <paramref name="known"/> holds, per slot,
        /// the generation of the pad the game has (0: none); <paramref name="now"/> the generation the
        /// browser reports (0: empty slot; another number: another pad took the slot). Returns, per
        /// slot, -1 (the pad left), +1 (a pad arrived), 2 (the pad was replaced: remove, then add)
        /// or 0, and updates <paramref name="known"/>.
        /// </summary>
        public static int[] Changes(int[] known, int[] now)
        {
            var result = new int[known.Length];
            for (var slot = 0; slot < known.Length; slot++)
            {
                var current = slot < now.Length ? Math.Max(0, now[slot]) : 0;
                var before = known[slot];
                if (current == before) continue;
                result[slot] = before == 0 ? 1 : current == 0 ? -1 : 2;
                known[slot] = current;
            }
            return result;
        }
    }
}
