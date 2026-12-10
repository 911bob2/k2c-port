// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using K2C.Mod.Settings;

namespace K2C.Mod.Cheats
{
    /// <summary>
    /// The debug console's switch on the Mod page (docs/port/debug-console.md, docs/port/mod-settings.md).
    ///
    /// The value is the policy's own: it belongs to the campaign being played, is not stored, can
    /// refuse a change and switches itself off when the campaign changes, so the entry is a live
    /// toggle and the page shows whatever <see cref="CheatPolicy.HostAllows"/> says. The entry
    /// shows only where the switch can be turned (alone or hosting, in a campaign); a player who
    /// joined, or a watcher, never sees it and learns where things stand from the host's notices
    /// and the pause menu.
    /// </summary>
    internal static class CheatSetting
    {
        public const string Key = "debug.console";
        public const string Label = "Debug console";

        public const string Description =
            "A pause menu console for both monarchs: coins, gems, skip time and more. " +
            "Using it marks the campaign as cheated for good.";

        private static bool _registered;

        /// <summary>Registers the entry once (from the bootstrap, after the settings are installed).</summary>
        internal static void Register()
        {
            if (_registered) return;
            _registered = true;
            try
            {
                ModSettings.RegisterLiveToggle(Key, Label, Description,
                                               () => CheatPolicy.HostAllows,
                                               value => CheatPolicy.SetHostAllows(value),
                                               () => CheatPolicy.CanSet);
                // The policy changes by itself (another campaign, the title screen, a session that
                // starts or ends): an open page then shows the truth at once.
                CheatPolicy.Changed += _ => ModSettings.Refresh(Key);
                CheatPolicy.StateChanged += () => ModSettings.Refresh(Key);
            }
            catch (System.Exception error)
            {
                // The game starts without the switch rather than not at all.
                UnityEngine.Debug.LogWarning("[K2C] debug console: its Mod page entry could not be registered: " + error);
            }
        }
    }
}
