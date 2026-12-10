// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using K2C.Mod.Net;
using UnityEngine;

namespace K2C.Mod.Android
{
    /// <summary>
    /// What the game tells the app's Java side (org.k2c.port.CloudBridge, docs/port/cloud-saves.md)
    /// about optional cloud saves: which relay the player uses, so the saves screen can offer its
    /// host when linking, and "the game has saved", so a linked device uploads its saves. Linking,
    /// the HTTPS requests and the token all stay on the Java side; nothing here touches the network,
    /// sees a token or adds anything to the relay connection. A device that was never linked makes
    /// no account request. Main thread only; on the desktop there is no Java side.
    /// </summary>
    public static class CloudAccount
    {
        private const string BridgeClass = "org.k2c.port.CloudBridge";

        private static AndroidJavaClass _bridge;
        private static bool _broken;

        private static AndroidJavaClass Bridge
        {
            get
            {
                if (_broken || Application.platform != RuntimePlatform.Android) return null;
                if (_bridge != null) return _bridge;
                try
                {
                    _bridge = new AndroidJavaClass(BridgeClass);
                }
                catch (Exception error)
                {
                    _broken = true;
                    Trace.Log("cloud: the app's Java side is missing (" + error.GetType().Name + "); no cloud saves");
                }
                return _bridge;
            }
        }

        /// <summary>Called once on Android: tells the Java side the relay in effect.</summary>
        public static void Install()
        {
            if (Application.platform != RuntimePlatform.Android) return;
            Call("gameRelay", "cloud.relay");
        }

        /// <summary>The game wrote its saves (on leaving the foreground): a linked device uploads them if they changed.</summary>
        public static void GameSaved() => Call("gameSaved", "cloud.saved");

        private static void Call(string method, string onceKey)
        {
            var bridge = Bridge;
            if (bridge == null) return;
            try
            {
                bridge.CallStatic(method, RelaySettings.Effective ?? "");
            }
            catch (Exception error)
            {
                Trace.Once(onceKey, "cloud: " + method + " failed: " + error.Message);
            }
        }
    }
}
