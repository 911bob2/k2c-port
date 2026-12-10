// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using Coatsink.Common;
using UnityEngine;

namespace K2C.Mod.Net
{
    /// <summary>Hooks of port/mod/plan.d/net.json (see docs/port/multiplayer.md, "How the game is wired").</summary>
    public static class NetHooks
    {
        // prefix NetworkBigBoss.ConnectToIP(string): the join flow's connect step. For our
        // marker address the relay connection is handed to the router (its public
        // ConnectToIPCustom entry point) instead of opening a UDP connection.
        public static bool ConnectToIP(NetworkBigBoss self, string ip)
        {
            if (ip != Session.ConnectMarker) return false;
            if (!Session.ConnectForGame())
                Debug.LogWarning("[K2C] net: the game asked to connect through the relay, but no join is pending");
            return true;
        }

        // prefix NetworkBigBoss.AllowedMultiplayerPlatform(RuntimePlatform): the host's check of
        // the joining client's platform. The list the game fills holds only its own platform, so
        // a phone could never join a PC. Desktop players, Android and the browser build (Unity's
        // WebGL player) are accepted; anything else goes to the original check.
        public static bool AllowedMultiplayerPlatform(NetworkBigBoss self, RuntimePlatform platform, ref bool result)
        {
            if (!IsPortPlatform(platform)) return false;
            Trace.Once("net.platform." + platform, "multiplayer platform " + platform + " allowed");
            result = true;
            return true;
        }

        public static bool IsPortPlatform(RuntimePlatform platform)
        {
            switch (platform)
            {
                case RuntimePlatform.WindowsPlayer:
                case RuntimePlatform.OSXPlayer:
                case RuntimePlatform.LinuxPlayer:
                case RuntimePlatform.Android:
                case RuntimePlatform.WebGLPlayer:
                    return true;
                default:
                    return false;
            }
        }

        /// <summary>
        /// Called from SteamHooks.CreateLobby: when our session asked the game to host, finish the
        /// hosting routine the way the platform's lobby-created callback does. True when handled.
        /// </summary>
        public static bool CreateLobby() => Session.CompleteGameHosting();

        // prefix Menu.OnButtonDirectConnect(): the network panel's connect button. What the
        // player typed is a join code or a relay address; the panel code handles both and the
        // game's own direct-connect (UDP to an IP address) is not used.
        public static bool DirectConnect(Menu self) => Ui.NetPanel.OnConnectPressed(self);

        // prefix Menu.OnToggleNetworkingAllowed(bool): "allow joining" switched. Switching it on
        // runs the game's hosting routine (which reaches CreateLobby above); switching it off is
        // noted so that the session ends as requested, not as a failure. The original runs.
        public static bool ToggleNetworkingAllowed(Menu self, bool value)
        {
            Trace.Log("net panel: allow joining switched " + (value ? "on" : "off"));
            if (!value) Session.NoteStopRequested();
            Ui.NetPanel.NoteHostToggled(value);
            return false;
        }

        // prefix Kingdom.RecvSpawnP2(): the host's "player two is here" call. On a watcher player
        // two belongs to the other player: it is placed and shown but not taken over (the
        // original would give it this game's camera, input and authority).
        public static bool RecvSpawnP2(Kingdom self)
        {
            if (!Session.IsWatching) return false;
            WatcherView.PlaceSecondMonarch();
            return true;
        }

        // prefix Pool.FastDespawn(GameObject, float, bool): on a watcher, synchronised objects
        // leave when the stream says so (WatcherView.HoldsDespawn); true skips the original.
        public static bool FastDespawn(Pool self, GameObject clone, float delay, bool ignoreWarnings) =>
            WatcherView.HoldsDespawn(self, clone);

        // redirect_call Wait.IFor.RealSeconds(float, int, IHagletEvent, bool) in Assembly-CSharp:
        // every real-time wait of the game comes through here. Only the join flow's 60 s wait for
        // the host's catch-up in one of our sessions is replaced (CatchupWait); everything else is
        // the original call.
        public static Wait RealSeconds(Wait.IFor self, float seconds, int total, IHagletEvent check, bool asCoroutine) =>
            CatchupWait.Applies(seconds) ? CatchupWait.Create() : self.RealSeconds(seconds, total, check, asCoroutine);

        // prefix Menu.OnButtonDisconnect(): a client leaves through the menu. The original runs.
        public static bool Disconnect(Menu self)
        {
            Session.NoteStopRequested();
            return false;
        }
    }
}
