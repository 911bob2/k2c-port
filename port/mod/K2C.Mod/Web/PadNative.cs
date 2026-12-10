// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Compiled only into the web build of the mod (K2CTarget=web, symbol K2C_WEB), like WebNative.cs.
// Everything else reaches these functions through K2C.Mod.Browser.WebGamepadPads.

using System.Runtime.InteropServices;

namespace K2C.Mod.Web
{
    /// <summary>The functions of port/web-shell/lib/k2c_pad.jslib (see the comment block at its top).</summary>
    internal static class PadNative
    {
        [DllImport("__Internal")] public static extern int K2C_PadPoll();
        // The float array is blittable: the library writes into it in place (as K2C_WsTake does with bytes).
        [DllImport("__Internal")] private static extern int K2C_PadRead(int slot, float[] buffer, int capacity);
        [DllImport("__Internal")] public static extern string K2C_PadInfo(int slot);

        /// <summary><c>K2C_PadRead</c> into <paramref name="frame"/>: the pad's generation, 0 for an empty slot.</summary>
        public static int Read(int slot, float[] frame) => K2C_PadRead(slot, frame, frame.Length);
    }
}
