// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using UnityEngine;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// The page around the game in a browser: the one way the platform-neutral mod reaches the
    /// JavaScript bridge (port/web-shell/lib/k2c_bridge.jslib). In the web build of the mod (symbol K2C_WEB)
    /// it calls K2C.Mod.Web.WebNative; in every other build the members are stubs that answer
    /// "no page" (null, 0, false) and never touch a native import. Whether the game runs in a
    /// browser at all is <see cref="IsWeb"/>, decided at run time.
    /// </summary>
    public static class WebPage
    {
        private static int _isWeb = -1;

        /// <summary>
        /// True when the player is Unity's WebGL player. Read once on the main thread by
        /// <see cref="Init"/> (the mod's first call at boot); false before that, so task hooks
        /// called from worker threads on other platforms never ask the engine.
        /// </summary>
        public static bool IsWeb => _isWeb == 1;

        public static void Init()
        {
            if (_isWeb < 0) _isWeb = Application.platform == RuntimePlatform.WebGLPlayer ? 1 : 0;
        }

        /// <summary>True when this build of the mod has the bridge compiled in (K2CTarget=web).</summary>
#if K2C_WEB
        public static bool BridgeCompiled => true;
#else
        public static bool BridgeCompiled => false;
#endif

#if K2C_WEB
        private static bool Live => IsWeb;
#endif

        /// <summary>A value of the page's Module.k2cConfig (names as the rig's environment variables), or null.</summary>
        public static string Config(string name)
        {
#if K2C_WEB
            if (!Live || string.IsNullOrEmpty(name)) return null;
            var value = Web.WebNative.K2C_ConfigGet(name);
            return string.IsNullOrEmpty(value) ? null : value;
#else
            return null;
#endif
        }

        /// <summary>
        /// Asks for the persistent data folder to be written to IndexedDB. Returns a ticket for
        /// <see cref="SyncStatus"/>, 0 without a bridge. Repeated calls while a sync runs share the
        /// next sync.
        /// </summary>
        public static int SyncRequest()
        {
#if K2C_WEB
            return Live ? Web.WebNative.K2C_FsSync() : 0;
#else
            return 0;
#endif
        }

        /// <summary>0 while the sync of <paramref name="ticket"/> runs, 1 done, 2 failed (see <see cref="SyncError"/>), -1 no bridge or unknown ticket.</summary>
        public static int SyncStatus(int ticket)
        {
#if K2C_WEB
            return Live && ticket > 0 ? Web.WebNative.K2C_FsSyncStatus(ticket) : -1;
#else
            return -1;
#endif
        }

        public static string SyncError()
        {
#if K2C_WEB
            return Live ? Web.WebNative.K2C_FsSyncError() : null;
#else
            return null;
#endif
        }

        /// <summary>document.visibilityState is "visible" (true without a page).</summary>
        public static bool Visible
        {
            get
            {
#if K2C_WEB
                return !Live || Web.WebNative.K2C_PageVisible() != 0;
#else
                return true;
#endif
            }
        }

        /// <summary>How many times the page was hidden, frozen or left (visibilitychange to hidden, freeze, pagehide).</summary>
        public static int HideCount
        {
            get
            {
#if K2C_WEB
                return Live ? Web.WebNative.K2C_PageHideCount() : 0;
#else
                return 0;
#endif
            }
        }

        /// <summary>The next text the page posted with Module.k2cPost(text), or null.</summary>
        public static string NextCommand()
        {
#if K2C_WEB
            return Live ? Web.WebNative.K2C_PageNext() : null;
#else
            return null;
#endif
        }

        /// <summary>Hands one message to the page's Module.k2cOnMessage(text); false when the page has none.</summary>
        public static bool Send(string text)
        {
#if K2C_WEB
            return Live && Web.WebNative.K2C_PageSend(text ?? "") != 0;
#else
            return false;
#endif
        }

        /// <summary>
        /// The game asked to quit: the page gets the message "quit" (Module.k2cOnMessage); a page
        /// without that function is reloaded once the data folder is synced. The player stays alive.
        /// </summary>
        public static void Quit()
        {
#if K2C_WEB
            if (Live) Web.WebNative.K2C_PageQuit();
#endif
        }

        /// <summary>
        /// <paramref name="handler"/> is called inside the page's own event, outside Unity's frame,
        /// with <see cref="PageEvent"/> values. Without a bridge it is never called.
        /// </summary>
        public static void SetPageEventHandler(Action<int> handler)
        {
#if K2C_WEB
            if (Live) Web.WebNative.SetPageEventHandler(handler);
#endif
        }

        /// <summary>Values passed to the page event handler.</summary>
        public static class PageEvent
        {
            public const int Hidden = 1;     // visibilitychange, document hidden
            public const int PageHide = 2;   // pagehide (leaving, closing, or into the back/forward cache)
            public const int Freeze = 3;     // freeze (the browser suspends the page)
            public const int Visible = 4;    // visibilitychange, document visible again (also pageshow, resume)
        }

        public static int MaxTouchPoints
        {
            get
            {
#if K2C_WEB
                return Live ? Web.WebNative.K2C_MaxTouchPoints() : 0;
#else
                return 0;
#endif
            }
        }

        /// <summary>The primary pointer is coarse (a finger): matchMedia("(pointer: coarse)").</summary>
        public static bool CoarsePointer
        {
            get
            {
#if K2C_WEB
                return Live && Web.WebNative.K2C_PointerCoarse() != 0;
#else
                return false;
#endif
            }
        }

        public static double DevicePixelRatio
        {
            get
            {
#if K2C_WEB
                return Live ? Web.WebNative.K2C_DevicePixelRatio() : 1.0;
#else
                return 1.0;
#endif
            }
        }

        /// <summary>Drawing-buffer pixels per CSS pixel of the canvas (canvas.width / its CSS width); 0 when unknown.</summary>
        public static double CanvasBufferScale
        {
            get
            {
#if K2C_WEB
                return Live ? Web.WebNative.K2C_CanvasBufferScale() : 0.0;
#else
                return 0.0;
#endif
            }
        }

        /// <summary>document.fullscreenElement is set.</summary>
        public static bool Fullscreen
        {
            get
            {
#if K2C_WEB
                return Live && Web.WebNative.K2C_Fullscreen() != 0;
#else
                return false;
#endif
            }
        }
    }
}
