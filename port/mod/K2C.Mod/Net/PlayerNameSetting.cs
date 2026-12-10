// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using K2C.Mod.Settings;

namespace K2C.Mod.Net
{
    /// <summary>
    /// The "Name" entry on the Mod page (docs/port/player-names.md): the name the other players see
    /// in their network panel, their notices and the game's pause-screen name box. Stored with the
    /// other mod settings on this device, cleaned as every received name is (PlayerNames.Clean);
    /// an empty entry means the stand-in "Player". Display only: nothing in the game depends on it.
    /// </summary>
    internal static class PlayerNameSetting
    {
        public const string Key = "player.name";
        public const string Label = "Name";
        public const string Hint = "Player";

        // At most 125 letters, without apostrophes or quotes (the menu font has none).
        public const string Description =
            "Your name as the other players see it in online games: in their network panel and notices. Up to 16 letters.";

        private static bool _registered;

        internal static void Register()
        {
            if (_registered) return;
            _registered = true;
            try
            {
                // The field takes a few more characters than are kept: a name of accented letters
                // or emoji uses more than one character each; the clean function cuts to 16 visible.
                ModSettings.RegisterText(Key, Label, Description, PlayerNames.MaxVisible * 2, Hint, Store,
                                         _ => Session.OnLocalNameChanged());
            }
            catch (Exception error)
            {
                _registered = false;
                UnityEngine.Debug.LogWarning("[K2C] player name: its Mod page entry could not be registered: " + error);
            }
        }

        // What is stored: the cleaned name, or nothing for the stand-in.
        private static string Store(string typed)
        {
            var clean = PlayerNames.Clean(typed);
            return PlayerNames.IsDefault(clean) ? "" : clean;
        }

        /// <summary>
        /// This player's name as sent and shown: the test knob (K2C_PLAYER_NAME on desktop and in
        /// the browser, debug.k2c.player_name on Android) when set, which the co-op tests rely on;
        /// else the Mod page entry; else the stand-in "Player". Always cleaned.
        /// </summary>
        public static string LocalName
        {
            get
            {
                var forced = ModEnv.Get(ModEnv.PlayerNameVariable, "debug.k2c.player_name");
                if (!string.IsNullOrWhiteSpace(forced)) return PlayerNames.Clean(forced);
                return PlayerNames.Clean(_registered ? ModSettings.GetText(Key) : "");
            }
        }

        /// <summary>Whether the test knob decides the name (the Mod page entry then has no effect).</summary>
        public static bool Forced => !string.IsNullOrWhiteSpace(ModEnv.Get(ModEnv.PlayerNameVariable, "debug.k2c.player_name"));
    }
}
