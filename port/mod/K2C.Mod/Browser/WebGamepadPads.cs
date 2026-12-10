// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// Where the browser gamepad's pads come from: the page's Gamepad API through
    /// port/web-shell/lib/k2c_pad.jslib (K2C.Mod.Web.PadNative, compiled only into the web build), or, in the
    /// desktop rig's test mode (K2C_PAD_TEST=1), the stand-in pads the automation command
    /// <c>pad</c> sets. Both are read the same way once per Rewired update: <see cref="Poll"/>, then
    /// per slot <see cref="Read"/> and, when a slot's generation changed, <see cref="Info"/>.
    /// </summary>
    public static class WebGamepadPads
    {
        /// <summary>True: the stand-in pads of the test mode; false: the browser's.</summary>
        public static bool TestMode { get; internal set; }

        /// <summary>Takes this frame's snapshot of the pads; returns how many are connected.</summary>
        public static int Poll()
        {
            if (TestMode) return Test.Connected();
#if K2C_WEB
            return Web.PadNative.K2C_PadPoll();
#else
            return 0;
#endif
        }

        /// <summary>
        /// The pad in <paramref name="slot"/> from the last <see cref="Poll"/>: its generation (0: no
        /// pad; another number when another pad takes the slot), its four axes and seventeen button
        /// values written into <paramref name="frame"/> (<see cref="WebGamepadRules.FrameLength"/>).
        /// </summary>
        public static int Read(int slot, float[] frame)
        {
            if (TestMode) return Test.Read(slot, frame);
#if K2C_WEB
            return Web.PadNative.Read(slot, frame);
#else
            return 0;
#endif
        }

        /// <summary>"&lt;mapping&gt;|&lt;id&gt;" of the pad in <paramref name="slot"/> (mapping "standard" or ""), null when none.</summary>
        public static string Info(int slot)
        {
            if (TestMode) return Test.Info(slot);
#if K2C_WEB
            return Web.PadNative.K2C_PadInfo(slot);
#else
            return null;
#endif
        }

        /// <summary>The stand-in pads of the rig's test mode, set by the automation command <c>pad</c>.</summary>
        public static class Test
        {
            private static readonly object Lock = new object();
            private static readonly Slot[] Pads = { new Slot(), new Slot(), new Slot(), new Slot() };
            private static int _nextGeneration = 1;

            public static int Polls { get; private set; }

            private sealed class Slot
            {
                public int Generation;
                public string Id;
                public bool Standard;
                public readonly float[] Values = new float[WebGamepadRules.FrameLength];
            }

            public static void Connect(int slot, string id, bool standard)
            {
                lock (Lock)
                {
                    var pad = Pads[Index(slot)];
                    pad.Generation = _nextGeneration++;
                    pad.Id = string.IsNullOrEmpty(id) ? "Xbox 360 Controller (XInput STANDARD GAMEPAD)" : id;
                    pad.Standard = standard;
                    Array.Clear(pad.Values, 0, pad.Values.Length);
                }
            }

            public static void Disconnect(int slot)
            {
                lock (Lock)
                {
                    var pad = Pads[Index(slot)];
                    pad.Generation = 0;
                    pad.Id = null;
                    Array.Clear(pad.Values, 0, pad.Values.Length);
                }
            }

            /// <summary>Replaces the pad's state: axes in standard order, the indices of pressed buttons, analog button values.</summary>
            public static bool Set(int slot, float[] axes, int[] pressed, float[] buttonValues)
            {
                lock (Lock)
                {
                    var pad = Pads[Index(slot)];
                    if (pad.Generation == 0) return false;
                    Array.Clear(pad.Values, 0, pad.Values.Length);
                    for (var i = 0; axes != null && i < axes.Length && i < WebGamepadRules.StandardAxes; i++)
                        pad.Values[i] = Math.Max(-1f, Math.Min(1f, axes[i]));
                    for (var i = 0; buttonValues != null && i < buttonValues.Length && i < WebGamepadRules.StandardButtons; i++)
                        pad.Values[WebGamepadRules.StandardAxes + i] = Math.Max(0f, Math.Min(1f, buttonValues[i]));
                    foreach (var button in pressed ?? new int[0])
                        if (button >= 0 && button < WebGamepadRules.StandardButtons)
                            pad.Values[WebGamepadRules.StandardAxes + button] = 1f;
                    return true;
                }
            }

            public static string Describe()
            {
                lock (Lock)
                {
                    var text = new System.Text.StringBuilder("[");
                    for (var slot = 0; slot < Pads.Length; slot++)
                    {
                        var pad = Pads[slot];
                        if (slot > 0) text.Append(',');
                        if (pad.Generation == 0)
                        {
                            text.Append("null");
                            continue;
                        }
                        text.Append("{\"generation\":").Append(pad.Generation).Append(",\"id\":")
                            .Append(Automation.Extensions.Quote(pad.Id)).Append(",\"standard\":")
                            .Append(pad.Standard ? "true" : "false").Append(",\"values\":[");
                        for (var i = 0; i < pad.Values.Length; i++)
                        {
                            if (i > 0) text.Append(',');
                            text.Append(pad.Values[i].ToString("0.###", System.Globalization.CultureInfo.InvariantCulture));
                        }
                        text.Append("]}");
                    }
                    return text.Append(']').ToString();
                }
            }

            internal static int Connected()
            {
                lock (Lock)
                {
                    Polls++;
                    var count = 0;
                    foreach (var pad in Pads)
                        if (pad.Generation != 0) count++;
                    return count;
                }
            }

            internal static int Read(int slot, float[] frame)
            {
                lock (Lock)
                {
                    if (slot < 0 || slot >= Pads.Length || Pads[slot].Generation == 0) return 0;
                    Array.Copy(Pads[slot].Values, frame, Math.Min(frame.Length, Pads[slot].Values.Length));
                    return Pads[slot].Generation;
                }
            }

            internal static string Info(int slot)
            {
                lock (Lock)
                {
                    if (slot < 0 || slot >= Pads.Length || Pads[slot].Generation == 0) return null;
                    return (Pads[slot].Standard ? "standard" : "") + "|" + Pads[slot].Id;
                }
            }

            private static int Index(int slot) => Math.Max(0, Math.Min(Pads.Length - 1, slot));
        }
    }
}
