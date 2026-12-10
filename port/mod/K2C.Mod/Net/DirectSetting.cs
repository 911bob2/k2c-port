// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using K2C.Mod.Net.Direct;
using K2C.Mod.Settings;

namespace K2C.Mod.Net
{
    /// <summary>
    /// The "Connect directly" switch on the Mod page (docs/port/mod-settings.md) and the direct path's
    /// test knobs (docs/port/multiplayer.md, "Direct path"). The switch is this side's word: when either
    /// player has it off, their game stays on the relay. A change takes effect at once, also in a
    /// running session.
    /// </summary>
    internal static class DirectSetting
    {
        public const string Key = "net.direct";
        public const string Label = "Connect directly";

        /// <summary>
        /// The default. On makes the feature useful; off is the more private choice
        /// (docs/research/direct-path.md 9.1). The default is this one constant.
        /// </summary>
        public const bool DefaultOn = true;

        // At most about 120 letters, without apostrophes (the menu font has none): the Mod page's
        // description row is sized to the longest description (docs/port/mod-settings.md).
        public const string Description =
            "Plays directly when possible (faster). The other player then sees the internet address and local address of this device.";

        // Test knobs, read when a session starts (desktop environment / Android system property).
        public const string LinksVariable = "K2C_NET_LINKS", LinksProperty = "debug.k2c.net_links";
        public const string StunVariable = "K2C_STUN", StunProperty = "debug.k2c.stun";
        public const string LoopbackVariable = "K2C_DIRECT_LOOPBACK", LoopbackProperty = "debug.k2c.direct_loopback";
        /// <summary>"1": offer no host candidate at all, only server-reflexive ones (the NAT emulator's knob).</summary>
        public const string SrflxOnlyVariable = "K2C_DIRECT_SRFLX_ONLY", SrflxOnlyProperty = "debug.k2c.direct_srflx_only";
        /// <summary>An IPv4 or IPv6 address to bind instead (each instance behind the NAT emulator has its own, k2c/natlab.py).</summary>
        public const string BindVariable = "K2C_DIRECT_BIND", BindProperty = "debug.k2c.direct_bind";

        private static bool _registered;

        /// <summary>
        /// Whether this build has a direct path at all: not in a browser, which has no native
        /// library to load (the page could offer WebRTC, which the port does not use). There the
        /// Mod page shows no switch and every session stays on the relay.
        /// </summary>
        public static bool Available => !Browser.WebPage.IsWeb && UnityEngine.Application.platform != UnityEngine.RuntimePlatform.WebGLPlayer;

        internal static void Register()
        {
            if (_registered) return;
            if (!Available)
            {
                Trace.Once("direct.web", "net: no direct path in a browser; the Connect directly switch is not shown");
                return;
            }
            _registered = true;
            try
            {
                ModSettings.RegisterToggle(Key, Label, Description, DefaultOn, on => Session.OnDirectSettingChanged(on));
            }
            catch (System.Exception error)
            {
                UnityEngine.Debug.LogWarning("[K2C] direct path: its Mod page entry could not be registered: " + error);
            }
        }

        /// <summary>The player's switch (the default before the settings are installed); always off where there is no direct path.</summary>
        public static bool Enabled => Available && (_registered ? ModSettings.GetBool(Key) : DefaultOn);

        /// <summary>
        /// The options of a new session. <paramref name="relayStun"/> is what the relay announced
        /// (hosted/joined), used unless a test knob overrides it.
        /// </summary>
        public static DirectOptions Options()
        {
            var options = new DirectOptions
            {
                Announce = (ModEnv.Get(LinksVariable, LinksProperty) ?? "").Trim() != "0",
                AllowDirect = Enabled,
                Stun = "",
            };
            if ((ModEnv.Get(LoopbackVariable, LoopbackProperty) ?? "").Trim() == "1")
            {
                options.Bind = "127.0.0.1";
                options.AllowLoopback = true;
            }
            if ((ModEnv.Get(SrflxOnlyVariable, SrflxOnlyProperty) ?? "").Trim() == "1")
                options.OfferHost = false;
            var bind = (ModEnv.Get(BindVariable, BindProperty) ?? "").Trim();
            if (bind.Length > 0)
            {
                if (System.Net.IPAddress.TryParse(bind, out var address)) options.Bind = address.ToString();
                else Trace.Once("direct.bind", "net: " + BindVariable + " is not an address; ignored");
            }
            return options;
        }

        /// <summary>The STUN list to use: the test override (K2C_STUN, "none" for none), else the relay's.</summary>
        public static string Stun(string[] relayStun)
        {
            var forced = (ModEnv.Get(StunVariable, StunProperty) ?? "").Trim();
            if (forced.Length > 0) return forced == "none" ? "" : forced;
            return relayStun == null || relayStun.Length == 0 ? "" : string.Join(",", relayStun);
        }

        /// <summary>The native library, when this side may go direct and it is there; else null (relay only, silently).</summary>
        public static IRtcFactory Factory(bool allow)
        {
            if (!allow || !Available) return null;
            if (NativeRtcFactory.TryLoad()) return new NativeRtcFactory();
            Trace.Once("direct.nolib", "net: no direct path on this build (" + NativeRtcFactory.LoadError + "); playing over the relay");
            return null;
        }
    }
}
