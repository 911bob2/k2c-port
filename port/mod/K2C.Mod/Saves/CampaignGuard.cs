// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using K2C.Mod.Hooks;

namespace K2C.Mod.Saves
{
    /// <summary>
    /// Rechecks the build-configured DLC provider when an existing campaign or challenge is loaded.
    ///
    /// The game checks DLC biomes where a campaign is started, but it does not look again when it
    /// loads one that is already under way. This guard follows the game's own "current campaign
    /// changed" and "current challenge changed" signals (the first also fires after every load of
    /// the save file). When Ownership is not definitely true, a challenge is left for the campaigns
    /// and the campaign selection moves to the first playable slot; skipped saves stay untouched.
    ///
    /// A campaign the game considers new is not checked: the game sends it through biome select,
    /// which consults the same provider.
    /// </summary>
    public static class CampaignGuard
    {
        private static bool _installed;
        private static bool _switching;

        /// <summary>How many times a non-true Ownership result moved the current selection.</summary>
        public static int Redirects { get; private set; }

        public static void Install()
        {
            if (_installed) return;
            _installed = true;
            GlobalSaveData.OnCurrentCampaignSwitch += Check;
            GlobalSaveData.OnCurrentChallengeSwitch += Check;
            Check();
        }

        /// <summary>The DLC whose configured Ownership is not true, or null for a playable campaign.</summary>
        public static DlcType? MissingDlc(CampaignSaveData campaign)
        {
            if (campaign == null || campaign.isNew) return null;
            if (!BiomeHolder.biomesLockedAsDlc.TryGetValue(campaign.BiomeIndex, out var dlc)) return null;
            // Only a definite true is playable. Null means the DLC table is not loaded; the normal
            // boot order loads it before saves, and the guard otherwise leaves the selection moved
            // to a playable slot rather than resolving the mapping prematurely.
            var owned = OwnedListDlcProvider.Ownership(dlc);
            if (owned == null) Trace.Once("guard.unknown." + dlc, "DLC table not loaded when a campaign set in " + dlc + " was checked; treated as not included");
            return owned == true ? (DlcType?)null : dlc;
        }

        public static void Check()
        {
            if (_switching) return;
            try
            {
                // The backing field, not the property: the property creates an empty save on first use.
                var save = GlobalSaveData._loaded;
                if (save == null || save.campaigns == null) return;
                _switching = true;
                try
                {
                    if (save.currentChallenge != 0)
                    {
                        var challengeId = save.currentChallenge;
                        var missingForChallenge = MissingDlc(save.GetCampaign(save.currentCampaign, challengeId));
                        if (!missingForChallenge.HasValue) return;      // a playable (or new) challenge
                        save.currentChallenge = 0;
                        Redirects++;
                        Trace.Log("challenge " + challengeId + " is set in " + missingForChallenge.Value +
                                  ", which this copy of the game does not include; back to the campaigns (the save keeps it)");
                    }
                    var current = save.currentCampaign;
                    if (current < 0 || current >= save.campaigns.Count) return;
                    var missing = MissingDlc(save.campaigns[current]);
                    if (!missing.HasValue) return;

                    var target = save.campaigns.Count;          // a new slot, unless an existing one is playable
                    for (var i = 0; i < save.campaigns.Count; i++)
                    {
                        if (MissingDlc(save.campaigns[i]).HasValue) continue;
                        target = i;
                        break;
                    }
                    save.currentCampaign = target;               // expands the list and tells the game
                    Redirects++;
                    Trace.Log("campaign " + current + " is set in " + missing.Value + ", which this copy of the game does not include; "
                              + "using campaign " + target + " instead (the save keeps the other one)");
                }
                finally
                {
                    _switching = false;
                }
            }
            catch (Exception error)
            {
                Trace.Log("campaign guard failed: " + error.GetType().Name + ": " + error.Message);
            }
        }
    }
}
