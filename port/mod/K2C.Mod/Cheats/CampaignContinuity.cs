// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

namespace K2C.Mod.Cheats
{
    /// <summary>What happens to the debug console's switch when the campaign played is looked at again.</summary>
    internal enum CampaignStep
    {
        /// <summary>No campaign of this side's own right now (loading between lands, a lost crown's reload): everything is held.</summary>
        Gap,

        /// <summary>The campaign the switch belongs to: it stays as it is.</summary>
        Same,

        /// <summary>
        /// The same campaign back from its last save after a loss that reloads it: the switch and
        /// the lasting commands stay, and a mark the campaign had is put back if the save predates it.
        /// </summary>
        Carried,

        /// <summary>Another campaign: the switch and the lasting commands go off; its own mark counts.</summary>
        Other,
    }

    /// <summary>
    /// The rule behind <see cref="CheatPolicy"/>'s switch (docs/port/debug-console.md, "The switch"):
    /// it belongs to the campaign being played, so it stays through anything that keeps that
    /// campaign (a lost crown, sailing, an island restarted, a loss that reloads the last save) and
    /// goes off only when another campaign is played. Game-free, so tests/unit/net checks it.
    /// </summary>
    internal static class CampaignContinuity
    {
        /// <param name="present">a campaign of this side's own is being played now</param>
        /// <param name="sameObject">it is the very campaign object the switch belongs to</param>
        /// <param name="lossReloadPending">the game reloaded the last save after a loss, and no campaign has been played since</param>
        /// <param name="sameSlot">the campaign now played is in the slot (campaign and challenge) of that reload</param>
        /// <param name="isNew">the campaign now played has not been played at all yet</param>
        public static CampaignStep Decide(bool present, bool sameObject, bool lossReloadPending, bool sameSlot, bool isNew)
        {
            if (!present) return CampaignStep.Gap;
            if (sameObject) return CampaignStep.Same;
            if (lossReloadPending && sameSlot && !isNew) return CampaignStep.Carried;
            return CampaignStep.Other;
        }
    }
}
