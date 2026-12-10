// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using UnityEngine;

namespace K2C.Mod.Hooks
{
    /// <summary>
    /// Keeps the game away from the Steam API. The port has no Steam client: every Steamworks
    /// call would either fail to load the native library or, worse, find one. See docs/port/patches.md.
    /// </summary>
    public static class SteamHooks
    {
        /// <summary>Name shown for the remote player until a multiplayer layer provides one.</summary>
        public static string RemoteName = "--";

        // SteamManager.Awake: the original initialises Steamworks and quits the app when the
        // native library is missing. Skip all of it; the component stays inert.
        public static bool SteamManager_Awake(object self)
        {
            Trace.Once("steam.awake", "SteamManager.Awake skipped (no Steam API)");
            return true;
        }

        // SteamManager.Initialized: always false. The original getter creates a SteamManager on
        // first use, which is exactly what must not happen.
        public static bool SteamManager_Initialized() => false;

        // SteamPlatformManager.GetSteamAuthTicket: called by PlayfabManager.Init during boot.
        public static string GetSteamAuthTicket()
        {
            Trace.Once("steam.ticket", "SteamPlatformManager.GetSteamAuthTicket answered with no ticket");
            return null;
        }

        // The local player's name: the game's own remote-user panel and the co-op HELLO (Net/Session.cs)
        // use it. The test knob K2C_PLAYER_NAME (desktop and browser) or debug.k2c.player_name
        // (Android) first, else the Mod page's Name entry (Net/PlayerNameSetting.cs), cleaned as a
        // received name is (docs/port/player-names.md). Without one it is the stand-in
        // TextFit.DefaultPlayerName, which the other side's panel and notices treat as no name and
        // replace by their own wording ("PLAYER 2", "THE HOST": TextFit.PeerName). The stand-in
        // stays (not ""): the game's panel shows it, and builds before this one send it too.
        public static string LocalUsername(object self) => Net.PlayerNameSetting.LocalName;

        public static string RemoteUsername(object self) => RemoteName;

        public static bool CreateLobby(object self)
        {
            // Hosting through the K2C relay: the room stands in for the lobby (Net/NetHooks.cs).
            if (Net.NetHooks.CreateLobby()) return true;
            Trace.Once("steam.lobby", "SteamPlatformManager.CreateLobby ignored (no Steam lobbies)");
            return true;
        }

        public static bool JoinLobbyFromBoot(object self, ulong lobbyId)
        {
            Trace.Once("steam.joinlobby", "SteamPlatformManager.JoinLobbyFromBoot ignored (no Steam lobbies)");
            return true;
        }

        public static bool OpenStorePage(object self, string url, string appId)
        {
            Trace.Once("steam.store", "store page request ignored");
            return true;
        }

        public static bool HandleBuyDlcRequest(object self, DlcType dlcType, Action<DlcType> success,
                                               Action<DlcType, DlcErrorType, string> failure)
        {
            Trace.Once("steam.buy", "DLC purchase request refused (no store in the port)");
            failure?.Invoke(dlcType, DlcErrorType.InitializationError, "There is no store in this port.");
            return true;
        }

        public static bool HandleBuyFullGameRequest(object self) => true;

        public static bool ResetAllStats(object self) => true;

        // Call sites of SteamUtils.IsSteamRunningOnSteamDeck / IsSteamInBigPictureMode.
        public static bool IsSteamRunningOnSteamDeck() => false;

        public static bool IsSteamInBigPictureMode() => false;
    }
}
