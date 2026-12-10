// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using Coatsink.Common;
using UnityEngine;

namespace K2C.Mod.Android
{
    /// <summary>
    /// Menu entries the desktop build shows and a phone has no use for. The game has switches for
    /// them (Menu.showFullScreenOption, Menu.showPrivacyPolicyButton, PromoManager's non-DLC
    /// promotions) that only its mobile platform code, absent from this build, turned off.
    /// Android only; see docs/port/android-input.md, "Menu entries".
    /// </summary>
    public static class AndroidMenu
    {
        private static Menu _applied;

        /// <summary>Called every frame on Android (AppLifecycle); does its work once per menu.</summary>
        public static void Tick()
        {
            if (!SingletonMonoBehaviour<Menu>.InstExists) return;
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            if (ReferenceEquals(menu, _applied) || menu.fullScreenToggle == null) return;
            _applied = menu;
            // The game's own switches (the property setters the mobile platform code called).
            // Full screen: an Android app is always full screen; the toggle would only switch
            // the game's resolution handling (ScreenManager.SetFullScreen) out of its mobile mode.
            menu.showFullScreenOption = false;
            // Privacy policy: a link to the publisher's policy for its online services, which the
            // port does not use (no analytics, no accounts); it would open a browser.
            if (menu.privacyPolicyButton != null) menu.showPrivacyPolicyButton = false;
            Trace.Log("android menu: full screen toggle and privacy policy link hidden");
        }

        private static Menu _appliedWeb;

        /// <summary>
        /// Called every frame in a browser (Browser.WebRuntime); does its work once per menu. The
        /// privacy policy link goes as on Android. The full-screen toggle stays: in a page it asks
        /// the browser for full screen (Browser.WebHooks.ScreenManager_SetFullScreen), which also
        /// hides a phone browser's address bar.
        /// </summary>
        public static void TickWeb()
        {
            if (!SingletonMonoBehaviour<Menu>.InstExists) return;
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            if (ReferenceEquals(menu, _appliedWeb) || menu.fullScreenToggle == null) return;
            _appliedWeb = menu;
            if (menu.privacyPolicyButton != null) menu.showPrivacyPolicyButton = false;
            Trace.Log("[k2c-web] menu: privacy policy link hidden");
        }

        /// <summary>
        /// Replacement of PromoManager.AreNonDlcAllowed (port/mod/plan.d/android.json). The menu's
        /// promotion banner cycles through DLC promotions and, on desktop, store promotions of
        /// other games (a "wishlist" page on Steam). On Android and in a browser only the game's
        /// own DLC remain, as in the mobile build; buying them stays neutralised (docs/port/patches.md).
        /// </summary>
        public static bool PromoManager_AreNonDlcAllowed()
        {
            var platform = Application.platform;
            return platform != RuntimePlatform.Android && platform != RuntimePlatform.WebGLPlayer;
        }
    }
}
