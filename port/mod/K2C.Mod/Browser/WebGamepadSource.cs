// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Text;
using Rewired.Platforms.Custom;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// The input source of the mod's Rewired custom platform: one Rewired joystick per pad the
    /// browser reports with the standard layout (<see cref="WebGamepadPads"/>), added when the pad
    /// appears, removed when it goes, replaced when another pad takes its slot. Rewired calls
    /// <see cref="Update"/> once per input update; the joysticks then hand Rewired this frame's values
    /// with the dead zones applied. Keyboard and mouse are not this source's: without keyboard and
    /// mouse sources Rewired reads them from Unity, as before.
    /// </summary>
    internal sealed class WebGamepadSource : CustomPlatformInputSource
    {
        private readonly PadJoystick[] _joysticks = new PadJoystick[WebGamepadRules.Slots];
        private readonly int[] _known = new int[WebGamepadRules.Slots];
        private readonly int[] _now = new int[WebGamepadRules.Slots];
        private readonly float[][] _frames = new float[WebGamepadRules.Slots][];
        private readonly WebGamepadMap _map;
        private bool _ready;

        public WebGamepadSource(CustomPlatformConfigVars configVars, WebGamepadMap map) : base(configVars, null)
        {
            _map = map;
            for (var slot = 0; slot < _frames.Length; slot++) _frames[slot] = new float[WebGamepadRules.FrameLength];
        }

        public override bool isReady => _ready;

        /// <summary>Pads the browser reports without the standard layout (left out: their buttons are in no known order).</summary>
        public int IgnoredPads { get; private set; }

        public int Updates { get; private set; }

        public override void OnInitialize()
        {
            base.OnInitialize();
            _ready = true;
            Refresh();
        }

        public override void Update() => Refresh();

        private void Refresh()
        {
            Updates++;
            try
            {
                WebGamepadPads.Poll();
                for (var slot = 0; slot < _now.Length; slot++)
                {
                    var generation = WebGamepadPads.Read(slot, _frames[slot]);
                    _now[slot] = generation > 0 ? generation : 0;
                }
                var changes = WebGamepadRules.Changes(_known, _now);
                for (var slot = 0; slot < changes.Length; slot++)
                {
                    if (changes[slot] == 0) continue;
                    if (changes[slot] == -1 || changes[slot] == 2) Remove(slot);
                    if (changes[slot] == 1 || changes[slot] == 2) Add(slot, _now[slot]);
                }
            }
            catch (Exception error)
            {
                Trace.Once("pad.refresh.error", "browser gamepad: reading the pads failed: " + error.GetType().Name + ": " + error.Message);
            }
        }

        private void Add(int slot, int generation)
        {
            var info = WebGamepadPads.Info(slot) ?? "|";
            var bar = info.IndexOf('|');
            var standard = bar > 0 && info.Substring(0, bar) == "standard";
            var id = bar >= 0 ? info.Substring(bar + 1) : info;
            if (!standard)
            {
                IgnoredPads++;
                Trace.Log("browser gamepad: pad '" + id + "' in slot " + slot + " has no standard layout; left out");
                return;
            }
            var family = WebGamepadRules.Family(id);
            if (!_map.Knows(family)) family = PadFamily.Xbox;
            var joystick = new PadJoystick(id, slot, generation, family, _frames[slot]);
            _joysticks[slot] = joystick;
            AddJoystick(joystick);
            Trace.Log("browser gamepad: pad '" + id + "' plugged in (slot " + slot + ", shown as " + family + ")");
        }

        private void Remove(int slot)
        {
            var joystick = _joysticks[slot];
            if (joystick == null) return;
            _joysticks[slot] = null;
            RemoveJoystick(joystick);
            Trace.Log("browser gamepad: pad '" + joystick.deviceName + "' removed (slot " + slot + ")");
        }

        /// <summary>One pad: six axes (the sticks, then the triggers 0..1) and the seventeen standard buttons.</summary>
        internal sealed class PadJoystick : CustomPlatformInputSource.Joystick
        {
            private readonly float[] _frame;

            public PadJoystick(string id, int slot, int generation, PadFamily family, float[] frame)
                : base(id, generation, WebGamepadMap.JoystickAxes, WebGamepadMap.JoystickButtons)
            {
                _frame = frame;
                Slot = slot;
                Family = family;
                customIdentifier = new WebGamepadMap.PadIdentity(family, slot);
                deviceInstanceGuid = StableGuid(id + "#" + slot);
            }

            public int Slot { get; }

            public PadFamily Family { get; }

            public override void Update()
            {
                var lx = _frame[WebGamepadRules.AxisLeftX];
                var ly = _frame[WebGamepadRules.AxisLeftY];
                var rx = _frame[WebGamepadRules.AxisRightX];
                var ry = _frame[WebGamepadRules.AxisRightY];
                WebGamepadRules.DeadZone(ref lx, ref ly, WebGamepadRules.LeftStickDeadZone);
                WebGamepadRules.DeadZone(ref rx, ref ry, WebGamepadRules.RightStickDeadZone);
                SetAxisValue(WebGamepadRules.AxisLeftX, lx);
                SetAxisValue(WebGamepadRules.AxisLeftY, ly);
                SetAxisValue(WebGamepadRules.AxisRightX, rx);
                SetAxisValue(WebGamepadRules.AxisRightY, ry);
                var left = WebGamepadRules.Trigger(_frame[WebGamepadRules.StandardAxes + WebGamepadRules.ButtonLeftTrigger]);
                var right = WebGamepadRules.Trigger(_frame[WebGamepadRules.StandardAxes + WebGamepadRules.ButtonRightTrigger]);
                SetAxisValue(WebGamepadMap.AxisLeftTrigger, left);
                SetAxisValue(WebGamepadMap.AxisRightTrigger, right);
                for (var button = 0; button < WebGamepadRules.StandardButtons; button++)
                {
                    var value = _frame[WebGamepadRules.StandardAxes + button];
                    var pressed = button == WebGamepadRules.ButtonLeftTrigger ? left > 0f
                        : button == WebGamepadRules.ButtonRightTrigger ? right > 0f
                        : WebGamepadRules.Pressed(value);
                    SetButtonValue(button, pressed);
                    SetButtonFloatValue(button, pressed ? Math.Max(value, 0f) : 0f);
                }
            }

            // The same pad in the same slot is the same device to Rewired across page loads: two
            // 64-bit FNV-1a hashes of the text (different offsets) make the 16 bytes.
            private static Guid StableGuid(string text)
            {
                var bytes = Encoding.UTF8.GetBytes(text ?? "");
                var result = new byte[16];
                ulong a = 14695981039346656037UL, b = 1469598103934665603UL;
                foreach (var value in bytes)
                {
                    a = (a ^ value) * 1099511628211UL;
                    b = (b ^ value) * 1099511628211UL;
                }
                BitConverter.GetBytes(a).CopyTo(result, 0);
                BitConverter.GetBytes(b).CopyTo(result, 8);
                return new Guid(result);
            }
        }
    }
}
