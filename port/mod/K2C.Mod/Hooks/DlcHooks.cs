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
    /// DLC availability comes from the Steam app IDs configured into this assembly at build time,
    /// never from a store. A patcher passes the IDs that the player's own Steam account owns.
    /// </summary>
    public sealed class OwnedListDlcProvider : IDlcProvider
    {
        public static readonly OwnedListDlcProvider Instance = new OwnedListDlcProvider();

        public void CheckIfDlcIsAvailable(DlcType dlcType, Action<DlcType> success, Action<DlcType, string> failure)
        {
            if (IsOwned(dlcType)) success?.Invoke(dlcType);
            else failure?.Invoke(dlcType, "Not part of the user's copy.");
        }

        public void HandleBuyDlcRequest(DlcType dlcType, Action<DlcType> success = null,
                                        Action<DlcType, DlcErrorType, string> failure = null)
        {
            failure?.Invoke(dlcType, DlcErrorType.InitializationError, "There is no store in this port.");
        }

        public static bool IsOwned(DlcType dlcType) => Ownership(dlcType) == true;

        /// <summary>
        /// True when a loaded DlcData table maps dlcType to a configured Steam app ID; false when
        /// the list is empty or loaded tables produce no match. Null means a nonempty list is
        /// configured but no DLC table is loaded yet.
        /// </summary>
        public static bool? Ownership(DlcType dlcType)
        {
            var owned = ModEnv.OwnedDlcAppIds;
            if (owned.Length == 0) return false;
            // The game's DlcData assets map each DlcType to a store id; the Steam one is numeric.
            var tables = Resources.FindObjectsOfTypeAll<DlcData>();
            foreach (var data in tables)
            {
                var ids = data.AllDlcIds;
                if (ids == null || (int)dlcType >= ids.Count) continue;
                if (!int.TryParse(ids[(int)dlcType], out var appId)) continue;
                if (Array.IndexOf(owned, appId) >= 0) return true;
            }
            return tables.Length == 0 ? (bool?)null : false;
        }
    }

    public static class DlcHooks
    {
        // DlcService.SetCurrentProvider: Steam's and the IAP manager's providers try to register
        // themselves in OnEnable. Only ours is accepted.
        public static bool SetCurrentProvider(IDlcProvider provider)
        {
            if (provider is OwnedListDlcProvider) return false;
            Trace.Once("dlc.provider." + (provider?.GetType().Name ?? "null"),
                       "DLC provider " + (provider?.GetType().Name ?? "null") + " not registered (owned-list provider in use)");
            return true;
        }

        public static void Install()
        {
            DlcService.SetCurrentProvider(OwnedListDlcProvider.Instance);
            Trace.Log("DLC provider: owned list [" + string.Join(",", ModEnv.OwnedDlcAppIds) + "]");
            Saves.CampaignGuard.Install();
        }
    }
}
