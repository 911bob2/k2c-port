// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Compiled only into the web build of the mod (K2CTarget=web, symbol K2C_WEB): an unresolved
// "__Internal" import would stop the link of every other target. Everything else reaches these
// functions through K2C.Mod.Browser.WebPage, which has no-op stubs in the other builds.

using System;
using System.Runtime.InteropServices;
using AOT;

namespace K2C.Mod.Web
{
    /// <summary>The functions of port/web-shell/lib/k2c_bridge.jslib (see the comment block at its top).</summary>
    internal static class WebNative
    {
        public delegate void PageEventCallback(int kind);

        [DllImport("__Internal")] public static extern string K2C_ConfigGet(string name);
        [DllImport("__Internal")] public static extern int K2C_FsSync();
        [DllImport("__Internal")] public static extern int K2C_FsSyncStatus(int ticket);
        [DllImport("__Internal")] public static extern string K2C_FsSyncError();
        [DllImport("__Internal")] public static extern int K2C_PageVisible();
        [DllImport("__Internal")] public static extern int K2C_PageHideCount();
        [DllImport("__Internal")] public static extern string K2C_PageNext();
        [DllImport("__Internal")] public static extern int K2C_PageSend(string text);
        [DllImport("__Internal")] public static extern void K2C_PageQuit();
        [DllImport("__Internal")] public static extern void K2C_SetPageEventCallback(PageEventCallback callback);
        [DllImport("__Internal")] public static extern int K2C_MaxTouchPoints();
        [DllImport("__Internal")] public static extern int K2C_PointerCoarse();
        [DllImport("__Internal")] public static extern double K2C_DevicePixelRatio();
        [DllImport("__Internal")] public static extern double K2C_CanvasBufferScale();
        [DllImport("__Internal")] public static extern int K2C_Fullscreen();

        private static Action<int> _handler;
        // Held so that the marshalled function pointer stays valid for the page's life.
        private static PageEventCallback _callback;

        public static void SetPageEventHandler(Action<int> handler)
        {
            _handler = handler;
            if (_callback != null) return;
            _callback = OnPageEvent;
            K2C_SetPageEventCallback(_callback);
        }

        // Called by the bridge from inside a page event (visibilitychange, pagehide, freeze), outside
        // Unity's frame. An exception must not reach JavaScript.
        [MonoPInvokeCallback(typeof(PageEventCallback))]
        private static void OnPageEvent(int kind)
        {
            try
            {
                _handler?.Invoke(kind);
            }
            catch (Exception error)
            {
                UnityEngine.Debug.LogError("[k2c-web] page event " + kind + ": " + error);
            }
        }
    }
}
