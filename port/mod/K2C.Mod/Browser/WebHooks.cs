// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.IO;
using UnityEngine;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// Game behaviour that does not fit a page in a browser (port/mod/plan.d/web.json). The game never
    /// checks for WebGL and takes its default branches; these hooks give it the desktop game's
    /// answers on a desktop browser and the Android port's answers on a phone
    /// (<see cref="WebDevice.Phone"/>). Off the browser every hook passes through: prefixes return
    /// false, redirected calls call the original. docs/port/patches.md, "Browser".
    /// </summary>
    public static class WebHooks
    {
        // ---- the canvas belongs to the page ------------------------------------------------------

        /// <summary>
        /// Prefix of ScreenManager.SetFullScreen(bool, bool). The original sets the resolution from
        /// the window-mode size or Screen.resolutions (which has nothing to offer in a page) and
        /// is also called every frame by ScreenManager.Update when Screen.fullScreen changed (the
        /// player left full screen with Esc). In the browser only the full-screen request is made
        /// (Unity turns it into requestFullscreen at the next user input); the canvas size stays
        /// the page's, and the screen manager follows whatever the state is now.
        /// </summary>
        public static bool ScreenManager_SetFullScreen(ScreenManager self, bool fullScreenEnabled, bool forceRefresh)
        {
            if (!WebPage.IsWeb) return false;
            try
            {
                var now = Screen.fullScreen;
                if (fullScreenEnabled != now)
                {
                    Screen.fullScreen = fullScreenEnabled;
                    Trace.Log("[k2c-web] full screen " + (fullScreenEnabled ? "requested" : "left") + " (canvas " + Screen.width + "x" + Screen.height + ")");
                }
                self._fullscreen = now;
                if (forceRefresh || fullScreenEnabled != now) self.RecomputeScreen();
            }
            catch (Exception error)
            {
                Trace.Once("web.fullscreen." + error.GetType().Name, "[k2c-web] SetFullScreen: " + error);
            }
            return true;
        }

        /// <summary>
        /// Redirect of Screen.SetResolution(int, int, bool) in the game. In the browser the page sizes
        /// the canvas and its drawing buffer; a resolution set by the game would fight it, so the
        /// call is dropped (it is logged once).
        /// </summary>
        public static void Screen_SetResolution(int width, int height, bool fullscreen)
        {
            if (!WebPage.IsWeb)
            {
#pragma warning disable 0618
                Screen.SetResolution(width, height, fullscreen);
#pragma warning restore 0618
                return;
            }
            Trace.Once("web.setresolution", "[k2c-web] Screen.SetResolution(" + width + ", " + height + ", " + fullscreen +
                                            ") not done: the page sizes the canvas (" + Screen.width + "x" + Screen.height + ")");
        }

        /// <summary>
        /// Redirect of Screen.dpi in the game (touch dead zones, menu scale, device size). In the
        /// browser: the density of the canvas's drawing buffer, from the page's pixel ratio
        /// (WebRules.CanvasDpi), since the game's sizes are in drawing-buffer pixels.
        /// </summary>
        public static float Screen_Dpi()
        {
            if (!WebPage.IsWeb) return Screen.dpi;
            return WebDevice.CanvasDpi;
        }

        // ---- menus ---------------------------------------------------------------------------------

        /// <summary>
        /// Prefix of Menu.SelectScale: the mobile builds skip it (their menu keeps the scene's
        /// reference resolution), so a phone browser does too; a desktop browser picks the scale
        /// as the desktop game does (with the canvas density from <see cref="Screen_Dpi"/>).
        /// </summary>
        public static bool Menu_SelectScale(Menu self)
        {
            if (!WebPage.IsWeb || !WebDevice.Phone) return false;
            Trace.Once("web.menu_scale", "[k2c-web] menu scale left as on a phone (Menu.SelectScale skipped)");
            return true;
        }

        /// <summary>Prefix of Util.IsRunningOnSmallScreenDevice: true on a phone browser (hint text scale), as on Android.</summary>
        public static bool Util_IsRunningOnSmallScreenDevice(out bool result)
        {
            result = false;
            if (!WebPage.IsWeb) return false;
            result = WebDevice.Phone;
            return true;
        }

        /// <summary>
        /// Prefix of PerPlatformDisabler.Awake. The component keeps its object only when its
        /// serialized platform list holds the running platform; no list holds WebGLPlayer, so every
        /// such object would go. In the browser the list is read as the platform whose look the
        /// page gets: Android on a phone, OSXPlayer (the build the game data comes from) elsewhere.
        /// </summary>
        public static bool PerPlatformDisabler_Awake(PerPlatformDisabler self)
        {
            if (!WebPage.IsWeb || self == null) return false;
            try
            {
                var list = self.enabledPlatforms;
                var look = WebDevice.Phone ? RuntimePlatform.Android : RuntimePlatform.OSXPlayer;
                var keep = list != null && (list.Contains(RuntimePlatform.WebGLPlayer) || list.Contains(look));
                Trace.Once("web.perplatform." + self.gameObject.name,
                           "[k2c-web] PerPlatformDisabler '" + self.gameObject.name + "' [" + (list != null ? string.Join(",", list) : "") +
                           "] as " + look + ": " + (keep ? "kept" : "disabled"));
                if (!keep) self.gameObject.SetActive(false);
            }
            catch (Exception error)
            {
                Trace.Once("web.perplatform.error", "[k2c-web] PerPlatformDisabler: " + error);
            }
            return true;
        }

        // ---- quitting ------------------------------------------------------------------------------

        /// <summary>
        /// Redirect of Application.Quit() in the game (SAVE + QUIT in the pause menu, the "quit"
        /// answer of the invalid-save prompt, and unreached service paths). In a page Unity's quit
        /// would stop the player and leave a dead canvas; instead the page is told ("quit") and
        /// decides, and a page that does not listen is reloaded after its data is synced, which
        /// brings the player back to the title screen.
        /// </summary>
        public static void Application_Quit()
        {
            if (!WebPage.IsWeb)
            {
                Application.Quit();
                return;
            }
            Trace.Log("[k2c-web] the game asked to quit: handed to the page (message \"quit\")");
            WebPage.Quit();
        }

        // ---- the save agent ------------------------------------------------------------------------

        /// <summary>
        /// Replaces GlobalSaveData.SaveAsync(callback) at the game's call sites (port/mod/plan.d/web.json):
        /// the game's own save, the one that clears Game.SavingEnabled until its callback runs. In
        /// a browser the callback is wrapped so that the moment the save is written its file is
        /// stored in IndexedDB (WebRuntime.GameSaveWritten); elsewhere the call is unchanged. The
        /// game's data flow is untouched: no Filer.OnFileSaved subscriber (with one, the game
        /// clears GlobalSaveData.SaveData after each save, which a save queued right behind it
        /// still needs).
        /// </summary>
        public static void GlobalSaveData_SaveAsync(GlobalSaveData self, Action<Coatsink.Common.SaveLoadResult> callback)
        {
            if (!WebPage.IsWeb)
            {
                self.SaveAsync(callback);
                return;
            }
            self.SaveAsync(result =>
            {
                callback?.Invoke(result);
                WebRuntime.GameSaveWritten(result);
            });
        }

        /// <summary>
        /// Prefix of Filer.DotNetAgent.GetOnCompatiblePlatform. For a platform it does not list
        /// (WebGL) the game writes and deletes a test file in persistentDataPath and uses the file
        /// agent when that works, else a dummy agent that silently saves nothing. In the browser the
        /// same test is made here with the folder created first and the outcome logged, so a page
        /// whose storage does not work says so.
        /// </summary>
        public static bool Filer_DotNetAgent_GetOnCompatiblePlatform(out bool result)
        {
            result = false;
            if (!WebPage.IsWeb) return false;
            var folder = Isolation.PersistentDataPath();
            try
            {
                Directory.CreateDirectory(folder);
                var path = Path.Combine(folder, "test");
                File.WriteAllBytes(path, new byte[1]);
                File.Delete(path);
                result = true;
                Trace.Once("web.filer.ok", "[k2c-web] save agent: file agent (test write in " + folder + " worked)");
            }
            catch (Exception error)
            {
                Trace.Log("[k2c-web] save agent: test write in " + folder + " FAILED (" + error.GetType().Name + ": " + error.Message +
                          "); the game will not save in this page");
            }
            return true;
        }
    }
}
