// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using K2C.Mod.Net;
using UnityEngine;

namespace K2C.Mod.Cheats
{
    /// <summary>
    /// Whether cheats are allowed, which lasting cheats are on, and whether the campaign carries
    /// the "cheated" mark (docs/port/debug-console.md). No user interface here: the Mod page's "Allow cheats"
    /// switch calls <see cref="SetHostAllows"/> and shows <see cref="HostAllows"/>.
    ///
    /// The side with world authority decides: a player alone, or the host of an online game. Its
    /// switch is off at start and goes off again whenever another campaign is loaded. A playing
    /// client or a watcher learns the host's policy from the host (frame CHEATS) and has none of
    /// its own; without word from the host, cheats are off. Main thread only.
    /// </summary>
    public static class CheatPolicy
    {
        /// <summary>
        /// The campaign's mark: an entry in its list of oracle hints already shown
        /// (<c>CampaignSaveData.shownOracleHints</c>). The game only ever asks that list whether
        /// it holds a hint key, which this text is not, so the entry changes nothing in play; it is
        /// saved and loaded with the campaign on every platform (docs/port/debug-console.md, "The mark").
        /// </summary>
        public const string MarkKey = "k2c.cheated";

        /// <summary>
        /// A second entry in the same list, present while the invulnerability cheat is on: the game
        /// saves each monarch's invulnerable flag, so a campaign saved with it on comes back with
        /// invulnerable monarchs. The note tells the next load that the cheat, not the game, set it.
        /// </summary>
        public const string InvulnerableNote = "k2c.invulnerable";

        private static bool _allows;            // world authority: the switch
        private static bool _infiniteMoney;     // world authority: lasting cheats that are on
        private static bool _invulnerable;
        private static byte _hostFlags;         // client or watcher: CHEATS from the host
        private static bool _heardFromHost;
        private static object _campaign;        // the campaign the switch belongs to
        private static bool _marked;
        private static float _nextMarkCheck;
        private static byte _lastFlags;
        private static bool _lastRemote;

        /// <summary>
        /// (allowed) whenever <see cref="HostAllows"/> changes, on every side. The other values
        /// (<see cref="InfiniteMoney"/>, <see cref="Invulnerable"/>, <see cref="CampaignMarked"/>)
        /// raise <see cref="StateChanged"/>.
        /// </summary>
        public static event Action<bool> Changed;

        /// <summary>Any value of the policy changed (also the mark).</summary>
        public static event Action StateChanged;

        /// <summary>Another campaign is now played on this side (world authority; the switch went off).</summary>
        internal static event Action CampaignLoaded;

        /// <summary>True while this side watches someone else's game.</summary>
        public static bool IsWatcher => FollowsHost && Session.Role == SessionRole.Watcher;

        /// <summary>A campaign of this side's own is being played.</summary>
        internal static bool CampaignPresent => !FollowsHost && CurrentCampaign() != null;

        /// <summary>True while this side follows the host's policy (a playing client or a watcher in an online game).</summary>
        public static bool FollowsHost =>
            Session.Busy && (Session.Role == SessionRole.Client || Session.Role == SessionRole.Watcher);

        /// <summary>Whether cheats may be used now: the switch of this side, or the host's.</summary>
        public static bool HostAllows => FollowsHost ? (_hostFlags & Framing.CheatAllowed) != 0 : _allows;

        /// <summary>True once the host of the current online game said it knows cheats (it sent CHEATS).</summary>
        public static bool HostKnowsCheats => FollowsHost && _heardFromHost;

        /// <summary>
        /// Whether this side may turn the switch: it has world authority (alone, or hosting) and a
        /// campaign is being played (the switch belongs to that campaign).
        /// </summary>
        public static bool CanSet
        {
            get
            {
                if (FollowsHost) return false;
                try
                {
                    return NetworkBigBoss.Instance != null && NetworkBigBoss.HasWorldAuth && CurrentCampaign() != null;
                }
                catch (Exception)
                {
                    return false;
                }
            }
        }

        /// <summary>Paying does not empty the purse (the game's own <c>Wallet.InfiniteMoney</c>).</summary>
        public static bool InfiniteMoney => FollowsHost ? (_hostFlags & Framing.CheatInfiniteMoney) != 0 : _infiniteMoney;

        /// <summary>The monarchs take no damage.</summary>
        public static bool Invulnerable => FollowsHost ? (_hostFlags & Framing.CheatInvulnerable) != 0 : _invulnerable;

        /// <summary>The campaign being played carries the mark (online: the host's campaign).</summary>
        public static bool CampaignMarked => FollowsHost ? (_hostFlags & Framing.CheatMarked) != 0 : _marked;

        /// <summary>The policy as the host sends it (frame CHEATS).</summary>
        public static byte WireFlags =>
            (byte)((HostAllows ? Framing.CheatAllowed : 0) | (InfiniteMoney ? Framing.CheatInfiniteMoney : 0) |
                   (Invulnerable ? Framing.CheatInvulnerable : 0) | (CampaignMarked ? Framing.CheatMarked : 0));

        /// <summary>
        /// Turns cheats on or off for the campaign being played. Only with world authority (see
        /// <see cref="CanSet"/>); elsewhere the call does nothing. Turning them off also ends the
        /// lasting cheats; the campaign's mark stays.
        /// </summary>
        public static void SetHostAllows(bool value)
        {
            if (!CanSet)
            {
                Trace.Log("cheats: only the host of the game (or a player alone) can " + (value ? "allow" : "forbid") + " cheats");
                return;
            }
            if (_allows == value) return;
            _allows = value;
            _campaign = CurrentCampaign();
            if (!value) EndLastingCheats();
            CheatNotices.OnSwitch(value);
            Trace.Log("cheats: " + (value ? "allowed" : "not allowed") + " in this campaign");
            Publish();
        }

        // ---- the runner's side -----------------------------------------------------------------

        internal static void SetInfiniteMoney(bool on)
        {
            _infiniteMoney = on;
            Publish();
        }

        internal static void SetInvulnerable(bool on)
        {
            _invulnerable = on;
            Publish();
        }

        /// <summary>Marks the campaign being played (world authority only). True when it is marked afterwards.</summary>
        internal static bool MarkCampaign()
        {
            if (FollowsHost) return false;
            try
            {
                if (NetworkBigBoss.Instance != null && NetworkBigBoss.Instance.clientCampaignStub != null) return false;
                var campaign = CampaignSaveData.current;
                if (campaign == null) return false;
                if (campaign.AddShownOracleHint(MarkKey))
                    Trace.Log("cheats: this campaign is now marked as cheated");
                _marked = campaign.shownOracleHints.Contains(MarkKey);
            }
            catch (Exception error)
            {
                Debug.LogWarning("[K2C] cheats: could not mark the campaign: " + error.Message);
            }
            Publish();
            return _marked;
        }

        /// <summary>Adds or removes one of this mod's entries in the campaign's hint list (world authority only).</summary>
        internal static void SetCampaignNote(string key, bool present)
        {
            if (FollowsHost) return;
            try
            {
                if (CurrentCampaign() is CampaignSaveData campaign && campaign.shownOracleHints != null)
                {
                    if (present) campaign.AddShownOracleHint(key);
                    else campaign.shownOracleHints.Remove(key);
                }
            }
            catch (Exception error)
            {
                Trace.Once("cheats.note", "cheats: could not note '" + key + "' in the campaign: " + error.Message);
            }
        }

        /// <summary>Whether the campaign being played carries one of this mod's entries.</summary>
        internal static bool HasCampaignNote(string key)
        {
            try
            {
                return !FollowsHost && CurrentCampaign() is CampaignSaveData campaign && campaign.shownOracleHints != null &&
                       campaign.shownOracleHints.Contains(key);
            }
            catch (Exception)
            {
                return false;
            }
        }

        /// <summary>A CHEATS frame from the host.</summary>
        internal static void OnHostFlags(byte flags)
        {
            var first = !_heardFromHost;
            _heardFromHost = true;
            try
            {
                CheatNotices.OnHostFlags(first, _hostFlags, flags);
            }
            catch (Exception error)
            {
                Debug.LogException(error);
            }
            if (_hostFlags == flags) return;
            _hostFlags = flags;
            Trace.Log("cheats: the host " + ((flags & Framing.CheatAllowed) != 0 ? "allows" : "does not allow") + " cheats" +
                      ((flags & Framing.CheatMarked) != 0 ? "; its campaign is marked as cheated" : ""));
            Publish();
        }

        // ---- per frame -----------------------------------------------------------------------------

        internal static void Tick()
        {
            var remote = FollowsHost;
            if (remote != _lastRemote)
            {
                // Into or out of someone else's game: what was heard from a host no longer counts.
                _lastRemote = remote;
                _hostFlags = 0;
                _heardFromHost = false;
                if (remote)
                {
                    // This side's own switch does not wait in the background for its return.
                    _allows = false;
                    EndLastingCheats();
                    _campaign = null;
                }
            }
            if (!remote)
            {
                // Between lands and while loading there is no campaign for a moment; that is not
                // another one. The title screen, or a different campaign, is.
                var campaign = CurrentCampaign();
                var atTitle = AtTitle();
                if (atTitle || (campaign != null && !ReferenceEquals(campaign, _campaign)))
                {
                    if (!ReferenceEquals(campaign, _campaign) && (_allows || _infiniteMoney || _invulnerable))
                        Trace.Log("cheats: " + (atTitle ? "back at the title screen" : "another campaign was loaded") + "; cheats are off again");
                    if (!ReferenceEquals(campaign, _campaign)) _nextMarkCheck = 0f;
                    _campaign = campaign;
                    _allows = false;
                    EndLastingCheats();
                    if (campaign == null) _marked = false;
                    else
                    {
                        try
                        {
                            CampaignLoaded?.Invoke();
                        }
                        catch (Exception error)
                        {
                            Debug.LogException(error);
                        }
                    }
                }
                if (campaign != null && Time.realtimeSinceStartup >= _nextMarkCheck)
                {
                    _nextMarkCheck = Time.realtimeSinceStartup + 0.5f;
                    _marked = ReadMark(campaign);
                }
            }
            Publish();
        }

        private static void EndLastingCheats()
        {
            _infiniteMoney = false;
            _invulnerable = false;
        }

        // Raises the events once per change; the host also tells its peers.
        private static void Publish()
        {
            var flags = WireFlags;
            if (flags == _lastFlags) return;
            var allowedBefore = (_lastFlags & Framing.CheatAllowed) != 0;
            _lastFlags = flags;
            if (Session.Role == SessionRole.Host) Session.SendCheatState(flags);
            var allowed = (flags & Framing.CheatAllowed) != 0;
            try
            {
                if (allowed != allowedBefore) Changed?.Invoke(allowed);
                StateChanged?.Invoke();
            }
            catch (Exception error)
            {
                Debug.LogException(error);
            }
        }

        private static bool AtTitle()
        {
            try
            {
                return ProgramDirector.state == ProgramDirector.State.ShowingSplash;
            }
            catch (Exception)
            {
                return false;
            }
        }

        // The campaign this side plays, or null (title screen, loading, someone else's game).
        private static object CurrentCampaign()
        {
            try
            {
                if (ProgramDirector.state != ProgramDirector.State.RunningGame || NetworkBigBoss.Instance == null ||
                    NetworkBigBoss.Instance.clientCampaignStub != null)
                    return null;
                return CampaignSaveData.current;
            }
            catch (Exception)
            {
                return null;
            }
        }

        private static bool ReadMark(object campaign)
        {
            try
            {
                return campaign is CampaignSaveData data && data.shownOracleHints != null && data.shownOracleHints.Contains(MarkKey);
            }
            catch (Exception)
            {
                return false;
            }
        }

        /// <summary>Whether a campaign's saved data carries the mark (for tools and tests).</summary>
        public static bool IsMarked(CampaignSaveData campaign) => ReadMark(campaign);
    }
}
