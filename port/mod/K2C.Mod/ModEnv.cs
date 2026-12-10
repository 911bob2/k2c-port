// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using UnityEngine;

namespace K2C.Mod
{
    /// <summary>
    /// Settings the mod reads from its environment. On desktop these are environment variables;
    /// on Android, where a launched app has no environment of its own, the same values come from
    /// system properties under <c>debug.k2c.*</c>, which only the adb shell (or root) can set.
    /// </summary>
    public static class ModEnv
    {
        public const string AutomationVariable = "K2C_AUTOMATION";
        public const string AutomationProperty = "debug.k2c.automation";
        public const string DataDirVariable = "K2C_DATA_DIR";
        public const string PlayerNameVariable = "K2C_PLAYER_NAME";
        public const string MuteVariable = "K2C_MUTE";
        public const string RelayVariable = "K2C_RELAY";
        public const string RelayDefaultVariable = "K2C_RELAY_DEFAULT";
        public const string RelayProperty = "debug.k2c.relay";

        private static string _modVersion;

        /// <summary>
        /// The multiplayer relay forced by the environment: K2C_RELAY (desktop) or
        /// debug.k2c.relay (Android); empty when not set. It wins over the player's choice.
        /// </summary>
        public static string RelayOverride => (Get(RelayVariable, RelayProperty) ?? "").Trim();

        /// <summary>
        /// The relay this build comes with; empty when none. It is assembly metadata (K2C.RelayUrl),
        /// and in a browser, where the compiled game is the same for every relay, the setting
        /// K2C_RELAY_DEFAULT of the build's config file, which the page passes on. The player's own
        /// choice wins over it.
        /// </summary>
        public static string BuiltInRelayUrl
        {
            get
            {
                var baked = (Metadata("K2C.RelayUrl") ?? "").Trim();
                if (baked.Length > 0 || Application.platform != RuntimePlatform.WebGLPlayer) return baked;
                return (Get(RelayDefaultVariable, null) ?? "").Trim();
            }
        }

        /// <summary>
        /// The environment's relay, else the build default; empty when none is known. The
        /// player's own choice sits between the two (Net.RelaySettings has the full order).
        /// </summary>
        public static string RelayUrl
        {
            get
            {
                var value = RelayOverride;
                return value.Length > 0 ? value : BuiltInRelayUrl;
            }
        }

        private static string _gameVersion;

        /// <summary>
        /// Version of the game this build was made from (assembly metadata K2C.GameVersion, set
        /// at build time from the game copy), so that every platform reports the same value;
        /// Application.version only when the metadata is empty (on Android that is the port's
        /// own version, not the game's).
        /// </summary>
        public static string GameVersion
        {
            get
            {
                if (_gameVersion != null) return _gameVersion;
                var baked = (Metadata("K2C.GameVersion") ?? "").Trim();
                return _gameVersion = baked.Length > 0 ? baked : Application.version;
            }
        }

        /// <summary>True when <see cref="GameVersion"/> came from the build, not from Application.version.</summary>
        public static bool GameVersionBaked => (Metadata("K2C.GameVersion") ?? "").Trim().Length > 0;
        private static int[] _ownedDlc;

        /// <summary>Version of this mod (the patch version), set at build time.</summary>
        public static string ModVersion => _modVersion ??= Metadata("K2C.ModVersion") ?? "0.0.0";

        /// <summary>The patch version: another name for <see cref="ModVersion"/> (docs/patchers/patcher-versions.md).</summary>
        public static string PatchVersion => ModVersion;

        /// <summary>What a build is called: game version, a dash, patch version ("2.5.0-0.1.0").</summary>
        public static string GamePatch => GameVersion + "-" + ModVersion;

        /// <summary>
        /// The co-op protocol number the build says it was made for (assembly metadata
        /// K2C.ProtocolVersion), or null when the metadata is empty or not a number. The handshake
        /// uses Net.Session.ModNetVersion; the bootstrap logs a difference between the two.
        /// </summary>
        public static int? ProtocolVersionBaked =>
            int.TryParse((Metadata("K2C.ProtocolVersion") ?? "").Trim(), System.Globalization.NumberStyles.None,
                System.Globalization.CultureInfo.InvariantCulture, out var value) ? value : (int?)null;

        public const string ReleaseVariable = "K2C_RELEASE_URL";
        public const string NetVersionVariable = "K2C_NET_VERSION";

        /// <summary>
        /// Where the patch notice asks for the release file; empty when the build names none
        /// (the notice then asks the relay's host, Net.UpdateCheck). Assembly metadata
        /// K2C.ReleaseUrl; in a browser the page's K2C_RELEASE_URL when the metadata is empty; in
        /// a test instance (automation on) the variable K2C_RELEASE_URL wins, so the rig can
        /// point the check at a local file server.
        /// </summary>
        public static string ReleaseUrl
        {
            get
            {
                if (AutomationOn && Application.platform != RuntimePlatform.WebGLPlayer)
                {
                    var forced = (Get(ReleaseVariable, null) ?? "").Trim();
                    if (forced.Length > 0) return forced;
                }
                var baked = (Metadata("K2C.ReleaseUrl") ?? "").Trim();
                if (baked.Length > 0 || Application.platform != RuntimePlatform.WebGLPlayer) return baked;
                return (Get(ReleaseVariable, null) ?? "").Trim();
            }
        }

        /// <summary>True in a test instance: the automation gate is set (Bootstrap).</summary>
        public static bool AutomationOn => Get(AutomationVariable, AutomationProperty) != null;

        private static bool _netVersionRead;
        private static int? _netVersionOverride;

        /// <summary>
        /// A test instance's stand-in for the patch's protocol number (K2C_NET_VERSION, 1 to
        /// 9999, desktop only, automation on), else null. It changes only what the build says
        /// about itself in the handshake; the rig uses it to test the refusal of a mismatch.
        /// </summary>
        public static int? NetVersionOverride
        {
            get
            {
                if (_netVersionRead) return _netVersionOverride;
                _netVersionRead = true;
                if (!AutomationOn) return null;
                var raw = Get(NetVersionVariable, null);
                if (!string.IsNullOrEmpty(raw) && int.TryParse(raw, out var value) && value >= 1 && value <= 9999)
                    _netVersionOverride = value;
                return _netVersionOverride;
            }
        }

        /// <summary>Build-configured Steam DLC app ids, decoded from the K2C.OwnedDlc assembly metadata.</summary>
        public static int[] OwnedDlcAppIds
        {
            get
            {
                if (_ownedDlc != null) return _ownedDlc;
                var raw = Metadata("K2C.OwnedDlc") ?? "";
                var parts = raw.Split(new[] { ',', ';', ' ', '+' }, StringSplitOptions.RemoveEmptyEntries);
                var ids = new System.Collections.Generic.List<int>();
                foreach (var part in parts)
                    if (int.TryParse(part, out var id) && id > 0) ids.Add(id);
                return _ownedDlc = ids.ToArray();
            }
        }

        private static string Metadata(string key)
        {
            foreach (var attribute in typeof(ModEnv).Assembly.GetCustomAttributes(typeof(AssemblyMetadataAttribute), false))
            {
                var metadata = (AssemblyMetadataAttribute)attribute;
                if (metadata.Key == key) return metadata.Value;
            }
            return null;
        }

        /// <summary>
        /// A desktop environment variable, or on Android the matching system property, or in a
        /// browser the value of the same name in the page's Module.k2cConfig (a browser has no
        /// environment; Browser.WebPage).
        /// </summary>
        public static string Get(string variable, string androidProperty)
        {
            var platform = Application.platform;
            if (platform == RuntimePlatform.Android)
                return androidProperty == null ? null : AndroidProperty(androidProperty);
            if (platform == RuntimePlatform.WebGLPlayer)
            {
                Browser.WebPage.Init();
                return Browser.WebPage.Config(variable);
            }
            try
            {
                var value = Environment.GetEnvironmentVariable(variable);
                return string.IsNullOrEmpty(value) ? null : value;
            }
            catch (Exception)
            {
                return null;
            }
        }

        /// <summary>The per-instance data folder of a desktop test rig, or null in a normal run.</summary>
        public static string DataDir => Isolation.DataDir;

        // Android: bionic's property getter. Values are at most PROP_VALUE_MAX (92) bytes.
        // Unverified on a device: written to the documented bionic API, never run here.
        [DllImport("libc", EntryPoint = "__system_property_get")]
        private static extern int SystemPropertyGet(string name, StringBuilder value);

        private static string AndroidProperty(string name)
        {
            try
            {
                var buffer = new StringBuilder(128);
                var length = SystemPropertyGet(name, buffer);
                return length > 0 ? buffer.ToString() : null;
            }
            catch (Exception error)
            {
                Debug.LogWarning("[K2C] could not read system property " + name + ": " + error.Message);
                return null;
            }
        }
    }
}
