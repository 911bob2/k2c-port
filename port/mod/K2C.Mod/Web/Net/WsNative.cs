// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Compiled only into the web build of the mod (K2CTarget=web, symbol K2C_WEB): an unresolved
// "__Internal" import would stop the link of every other target.

using System.Runtime.InteropServices;

namespace K2C.Mod.Web.Net
{
    /// <summary>The functions of port/web-shell/lib/k2c_ws.jslib (see the comment block at its top).</summary>
    internal static class WsNative
    {
        [DllImport("__Internal")] public static extern int K2C_WsOpen(string url, int maxQueued);
        [DllImport("__Internal")] public static extern int K2C_WsState(int id);
        [DllImport("__Internal")] public static extern int K2C_WsSendText(int id, string text);
        [DllImport("__Internal")] public static extern int K2C_WsSendBinary(int id, byte[] data, int length);
        [DllImport("__Internal")] public static extern int K2C_WsBufferedAmount(int id);
        [DllImport("__Internal")] public static extern int K2C_WsClose(int id, int code, string reason);
        [DllImport("__Internal")] public static extern int K2C_WsNextKind(int id);
        [DllImport("__Internal")] public static extern int K2C_WsNextLength(int id);
        [DllImport("__Internal")] public static extern int K2C_WsNextCode(int id);
        [DllImport("__Internal")] public static extern int K2C_WsTake(int id, byte[] buffer, int capacity);
        [DllImport("__Internal")] public static extern int K2C_WsSkip(int id);
        [DllImport("__Internal")] public static extern int K2C_WsQueued(int id);
        [DllImport("__Internal")] public static extern void K2C_WsFree(int id);
    }
}
