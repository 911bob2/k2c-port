// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System.Text.RegularExpressions;
using UnityEngine;

namespace K2C.Mod.Hooks
{
    /// <summary>
    /// Behaviour the macOS build hard-codes for its own platform, made to depend on the platform
    /// the game actually runs on. Only the desktop side of each hook has been run so far.
    /// </summary>
    public static class PlatformHooks
    {
        // Managers.DisableAnalytics runs at BeforeSceneLoad, the earliest game code that the
        // player calls by itself. It is where the mod's bootstrap starts.
        public static bool Managers_DisableAnalytics()
        {
            Browser.WebPage.Init(); // before anything asks whether this is a browser
            Bootstrap.Launch();
            Android.AndroidSetup.Apply();
            Browser.WebRuntime.Install(); // browser only: frame tasks, page commands, saves on hide
            return false; // the original (turning Unity Analytics off) still runs
        }

        // AndroidAabUtils.AssetPacksPresent: the boot loop on Android waits for Play asset packs
        // that a sideloaded APK does not have. Unverified on a device.
        public static bool AssetPacksPresent() => true;

        // AndroidManager.GetAndroidAPILevel: the original returns -1, which turns off emissive
        // rendering on every device. SystemInfo.operatingSystem reads "Android OS 14 / API-34 (...)".
        // Unverified on a device.
        public static int GetAndroidAPILevel()
        {
            if (Application.platform != RuntimePlatform.Android) return -1;
            var match = Regex.Match(SystemInfo.operatingSystem ?? "", @"API-(\d+)");
            return match.Success && int.TryParse(match.Groups[1].Value, out var level) ? level : -1;
        }

        // TouchControls.Init: enable touch on Android when the device has a touch screen, even if
        // the scene's serialized allowTouchControls says otherwise (docs/port/android-input.md).
        public static bool TouchControls_Init(TouchControls self)
        {
            if (!Android.TouchInput.Active) return false;
            Trace.Once("touch.init", "TouchControls.Init: scene allowTouchControls=" + self.allowTouchControls +
                                     ", touchSupported=" + Input.touchSupported);
            if (!self.allowTouchControls)
            {
                self.allowTouchControls = true;
                Trace.Once("touch.enable", "touch controls allowed (" +
                                           (Application.platform == RuntimePlatform.WebGLPlayer ? "phone browser" : "Android touch screen") + ")");
            }
            return false;
        }
    }
}
