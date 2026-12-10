// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;

namespace K2C.Mod.Net
{
    /// <summary>
    /// Which relay to use, in this order: the environment (K2C_RELAY, or debug.k2c.relay on
    /// Android), the address the player typed into the network panel (kept in the game's own
    /// preferences), the address baked into the build. Main thread only.
    /// </summary>
    public static class RelaySettings
    {
        /// <summary>Preference key of the player's relay address.</summary>
        public const string PreferenceKey = "K2C.RelayUrl";

        /// <summary>The address in effect; empty when no relay is known.</summary>
        public static string Effective
        {
            get
            {
                var forced = ModEnv.RelayOverride;
                if (forced.Length > 0) return forced;
                var player = PlayerChoice;
                if (player.Length > 0) return player;
                return ModEnv.BuiltInRelayUrl;
            }
        }

        /// <summary>Where <see cref="Effective"/> comes from: "environment", "player", "build" or "none".</summary>
        public static string Source
        {
            get
            {
                if (ModEnv.RelayOverride.Length > 0) return "environment";
                if (PlayerChoice.Length > 0) return "player";
                return ModEnv.BuiltInRelayUrl.Length > 0 ? "build" : "none";
            }
        }

        /// <summary>The address the player set, or empty.</summary>
        public static string PlayerChoice
        {
            get
            {
                try
                {
                    return (Isolation.Prefs_GetStringDefault(PreferenceKey, "") ?? "").Trim();
                }
                catch (Exception)
                {
                    return "";
                }
            }
        }

        /// <summary>
        /// Recognises what a player typed as a relay address: ws:// or wss:// (http(s):// is
        /// accepted and converted). Returns the normalised URL, or null when it is not one.
        /// </summary>
        public static string ParseTyped(string text)
        {
            if (string.IsNullOrWhiteSpace(text)) return null;
            var trimmed = text.Trim();
            if (!StartsWith(trimmed, "ws://") && !StartsWith(trimmed, "wss://") &&
                !StartsWith(trimmed, "http://") && !StartsWith(trimmed, "https://"))
            {
                // Without a scheme only what cannot be a join code: a host name with a dot, or a
                // closed server's "KEY@host". Both get wss:// (RelayClient.ParseUrl).
                if (!LooksLikeHost(trimmed)) return null;
            }
            try
            {
                var uri = RelayClient.ParseUrl(trimmed);
                return string.IsNullOrEmpty(uri.Host) ? null : uri.ToString();
            }
            catch (Exception)
            {
                return null;
            }
        }

        /// <summary>Stores the player's relay address (empty clears it) and writes the preferences.</summary>
        public static void SetPlayerChoice(string url)
        {
            if (string.IsNullOrEmpty(url)) Isolation.Prefs_DeleteKey(PreferenceKey);
            else Isolation.Prefs_SetString(PreferenceKey, url);
            Isolation.Prefs_Save();
            Trace.Log("net: relay address set by the player: " + (string.IsNullOrEmpty(url) ? "(cleared)" : RelayClient.SafeUrl(url)) +
                      " (in effect: " + (Effective.Length > 0 ? RelayClient.SafeUrl(Effective) : "none") + ", from " + Source + ")");
        }

        /// <summary>
        /// Whether text without a scheme is a server address: no blanks, and either a key in
        /// front ("KEY@host") or a dot in the host part ("relay.example.org", "10.0.0.5:8080").
        /// A join code has neither.
        /// </summary>
        public static bool LooksLikeHost(string text)
        {
            if (string.IsNullOrEmpty(text) || text.Length > 400) return false;
            foreach (var c in text)
                if (c <= ' ' || c > '~') return false;
            var at = text.LastIndexOf('@');
            var host = at >= 0 ? text.Substring(at + 1) : text;
            var slash = host.IndexOf('/');
            if (slash >= 0) host = host.Substring(0, slash);
            if (host.Length == 0 || host[0] == '.' || host[0] == ':') return false;
            return at > 0 || host.IndexOf('.') > 0;
        }

        private static bool StartsWith(string text, string prefix) =>
            text.StartsWith(prefix, StringComparison.OrdinalIgnoreCase);
    }
}
