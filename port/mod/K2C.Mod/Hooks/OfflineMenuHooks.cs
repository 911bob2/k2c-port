// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Text;
using Coatsink.Common;
using UnityEngine;
using AutomationExtensions = K2C.Mod.Automation.Extensions;

namespace K2C.Mod.Hooks
{
    /// <summary>
    /// Automatic prompts for services the port does not provide (docs/port/patches.md, "Online services"):
    /// the cloud-save login and the DLC promotion the game opens by itself once per player. Both are
    /// switched off through the game's own state, on every platform; nothing is destroyed, so menu
    /// layout and gamepad navigation stay the game's own. The configured DLC provider is not changed.
    /// A promotion banner appears only when the game has one for the configured products; its BUY
    /// fails because the port has no store (docs/port/patches.md, "DLC").
    /// </summary>
    public static class OfflineMenuHooks
    {
        // The version of the game's "latest DLC" prompt (Game and Menu show it while the player's
        // global save has seen an older one).
        private const int DlcPromptVersion = 2;

        /// <summary>
        /// Prefix of Menu.UpdateMenuStatus (port/mod/plan.d/offline-menu.json). The menu calls it each
        /// time its main panel opens, before it checks whether to offer the cloud-save login. The
        /// game's own switch, <c>Menu.CloudSavesEnabled = false</c>, turns off both the login
        /// popup (the menu offers it only while cloud saves are enabled) and the button's panel
        /// (the setter hides it). The menu's navigation code then takes its own path for
        /// "no cloud saves". Also marks the DLC prompt as seen (below), for a menu opened before
        /// the game's first <c>StartTime</c>.
        /// </summary>
        public static bool Menu_UpdateMenuStatus(Menu self)
        {
            try
            {
                if (self != null && (self.cloudSavesEnabled || (self.cloudSavePanel != null && self.cloudSavePanel.gameObject.activeSelf)))
                {
                    self.CloudSavesEnabled = false;
                    Trace.Once("offline.cloud_saves", "offline menu: cloud-save login not offered (Menu.CloudSavesEnabled = false)");
                }
                MarkDlcPromptSeen("menu");
            }
            catch (Exception error)
            {
                Trace.Once("offline.menu." + error.Message, "offline menu: " + error);
            }
            return false; // the original runs
        }

        /// <summary>
        /// Prefix of Game.StartTime (port/mod/plan.d/offline-menu.json). The game calls it when a
        /// campaign starts playing (after the intro, on the first move) and right after it checks
        /// whether the player's global save has seen the latest DLC prompt; if not, it opens the
        /// pause menu, which then opens the promotion. The game records the prompt as seen once it
        /// has shown it; this records it before the check, so neither the menu nor the promotion
        /// opens by itself.
        /// </summary>
        public static bool Game_StartTime(Game self)
        {
            MarkDlcPromptSeen("game");
            return false; // the original runs
        }

        private static void MarkDlcPromptSeen(string where)
        {
            try
            {
                var data = GlobalSaveData.loaded;
                if (data == null || data.LastSeenDLCPromptVersion >= DlcPromptVersion) return;
                var before = data.LastSeenDLCPromptVersion;
                data.LastSeenDLCPromptVersion = DlcPromptVersion;
                Trace.Log("offline menu: DLC prompt marked as seen (" + before + " -> " + DlcPromptVersion + ", " + where + "); it does not open by itself");
            }
            catch (Exception error)
            {
                Trace.Once("offline.dlc_prompt." + error.Message, "offline menu: " + error);
            }
        }

        // ---- automation ----------------------------------------------------------------------------

        /// <summary>Registers <c>offline_menu</c>: what of the cloud-save login, the user panel and the DLC prompt is shown now.</summary>
        public static void Install()
        {
            AutomationExtensions.Register("offline_menu", (line, reply) =>
            {
                reply(Describe(), null);
                return true;
            });
        }

        private static string Describe()
        {
            var json = new StringBuilder("{");
            var menuExists = SingletonMonoBehaviour<Menu>.InstExists;
            Field(json, "menu", menuExists);
            Field(json, "menu_shown", menuExists && Menu.IsMenuShown);
            if (menuExists)
            {
                var menu = SingletonMonoBehaviour<Menu>.Inst;
                Field(json, "cloud_saves_enabled", menu.cloudSavesEnabled);
                Field(json, "cloud_panel_shown", Shown(menu.cloudSavePanel));
                Field(json, "user_panel_shown", Shown(menu.userPanel));
                Field(json, "restore_purchases_shown", Shown(menu.restorePurchasesButton));
                Field(json, "google_play_shown", Shown(menu.googlePlayButton));
                Field(json, "switch_player_shown", Shown(menu.switchPlayerButton));
                Field(json, "achievements_shown", Shown(menu.achievementsButton));
                Field(json, "leaderboards_shown", Shown(menu.leaderboardsButton));
                Field(json, "promo_popup_shown", Shown(menu.promoPopup));
                Field(json, "promo_banner_shown", Shown(menu.promoPanel));
            }
            var login = SingletonMonoBehaviour<LoginScreens>.InstExists ? SingletonMonoBehaviour<LoginScreens>.Inst : null;
            Field(json, "login_shown", login != null && login.gameObject.activeInHierarchy && login.Login != null && login.Login.activeInHierarchy);
            var data = GlobalSaveData.loaded;
            json.Append("\"dlc_prompt_seen\":").Append(data != null ? data.LastSeenDLCPromptVersion : -1);
            return json.Append('}').ToString();
        }

        private static bool Shown(Component component) => component != null && component.gameObject.activeInHierarchy;

        private static void Field(StringBuilder json, string name, bool value)
        {
            json.Append('"').Append(name).Append("\":").Append(value ? "true" : "false").Append(',');
        }
    }
}
