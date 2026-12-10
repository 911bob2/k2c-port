// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Runtime.CompilerServices;
using Rewired.Platforms;
using UnityEngine;

namespace K2C.Mod.Hooks
{
    /// <summary>
    /// Rewired's platform detection is generated per build target, so the macOS build always
    /// claims to run on macOS with Mono and loads the macOS native input library (CoreFoundation).
    /// On any other platform Rewired then fails to initialise and the game's menus and loader
    /// throw. These hooks report the real platform and skip the macOS initializer elsewhere, so
    /// Rewired falls back to Unity's input. Desktop (Windows) verified; Android unverified.
    /// In a browser the gamepads then come through the mod's Rewired custom platform
    /// (Browser.WebGamepad), installed from <see cref="DetectPlatform"/>.
    /// </summary>
    public static class RewiredHooks
    {
        private static bool OnMac => Application.platform == RuntimePlatform.OSXPlayer;

        // The class library is Mono's under both runtimes, so the runtime is told apart by whether
        // code can be generated at run time: the Mono JIT can, IL2CPP's ahead-of-time code cannot.
        private static bool OnMono => RuntimeFeature.IsDynamicCodeSupported;

        // Rewired.InputManager.DetectPlatform (protected override; writes InputManager_Base fields).
        public static bool DetectPlatform(Rewired.InputManager self)
        {
            if (OnMac) return false;
            self.editorPlatform = EditorPlatform.None;
            self.webplayerPlatform = WebplayerPlatform.None;
            self.isEditor = false;
            self.scriptingBackend = OnMono ? ScriptingBackend.Mono : ScriptingBackend.IL2CPP;
            self.scriptingAPILevel = ScriptingAPILevel.Net46;
            switch (Application.platform)
            {
                case RuntimePlatform.WindowsPlayer:
                    self.platform = Platform.Windows;
                    break;
                case RuntimePlatform.LinuxPlayer:
                    self.platform = Platform.Linux;
                    break;
                case RuntimePlatform.Android:
                    self.platform = Platform.Android;
                    break;
                default:
                    self.platform = Platform.Unknown;
                    break;
            }
            Trace.Once("rewired.platform", "Rewired platform set to " + self.platform + " (" + self.scriptingBackend + ")");
            // In a browser (and the rig's pad test mode) the pads come through a Rewired custom
            // platform, which Rewired picks up right after this method; elsewhere a no-op.
            Browser.WebGamepad.Install(self);
            return true;
        }

        // Rewired.Utils.ExternalTools.GetPlatformInitializer: only the macOS initializer exists in
        // this build. Elsewhere there is none, which makes Rewired use Unity's input.
        public static bool GetPlatformInitializer(object self, out object result)
        {
            result = null;
            if (OnMac) return false;
            Trace.Once("rewired.initializer", "Rewired macOS platform initializer skipped");
            return true;
        }
    }
}
