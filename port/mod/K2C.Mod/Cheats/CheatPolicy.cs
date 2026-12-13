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
    /// switch is off at start and goes off again only when another campaign is played (a lost
    /// crown, sailing and the game's own reload after a loss keep the campaign). A playing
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
        private static bool _lossReloadHooked;
        private static bool _carry;             // the game reloads the campaign's last save after a loss
        private static int _carrySlot;
        private static int _carryChallenge;
        private static bool _carryMarked;

        /// <summary>
        /// (allowed) whenever <see cref="HostAllows"/> changes, on every side. The other values
        /// (<see cref="InfiniteMoney"/>, <see cref="Invulnerable"/>, <see cref="CampaignMarked"/>)
        /// raise <see cref="StateChanged"/>.
        /// </summary>
        public static event Action<bool> Changed;

        /// <summary>Any value of the policy changed (also the mark).</summary>
        public static event Action StateChanged;

        /// <summary>
        /// How often the published mark went from set to unset (for tests). Within one campaign it
        /// never should: only another campaign, or leaving someone else's game, takes it away.
        /// </summary>
        public static int MarkDrops { get; private set; }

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
            if (!_lossReloadHooked)
            {
                _lossReloadHooked = true;
                try
                {
                    Game.OnLossReload += OnLossReload;
                }
                catch (Exception error)
                {
                    Trace.Log("cheats: the game's loss reload cannot be followed: " + error.Message);
                }
            }
            var remote = FollowsHost;
            if (remote != _lastRemote)
            {
                // Into or out of someone else's game: what was heard from a host no longer counts.
                _lastRemote = remote;
                _hostFlags = 0;
                _heardFromHost = false;
                _carry = false;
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
                // The switch belongs to the campaign, not to an island or a reign: the game loads
                // every land through its loading screens (a lost crown, sailing, an island
                // restarted), with no campaign for a while and then the same one again. Only
                // another campaign turns it off (CampaignContinuity).
                var campaign = CurrentCampaign();
                var step = CampaignContinuity.Decide(campaign != null, ReferenceEquals(campaign, _campaign), _carry,
                                                     campaign != null && InCarrySlot(), campaign is CampaignSaveData data && data.isNew);
                switch (step)
                {
                    case CampaignStep.Carried:
                        _carry = false;
                        _campaign = campaign;
                        _nextMarkCheck = 0f;
                        if (_carryMarked && !ReadMark(campaign) && campaign is CampaignSaveData reloaded)
                        {
                            // The save it came back from predates the first command; the campaign was cheated in all the same.
                            reloaded.AddShownOracleHint(MarkKey);
                            Trace.Log("cheats: the campaign came back from a save made before it was marked; marked again");
                        }
                        Trace.Log("cheats: the campaign came back from its last save after a loss; the debug console stays " + (_allows ? "on" : "off"));
                        break;
                    case CampaignStep.Other:
                        _carry = false;
                        if (_allows || _infiniteMoney || _invulnerable) Trace.Log("cheats: another campaign was loaded; cheats are off again");
                        _campaign = campaign;
                        _nextMarkCheck = 0f;
                        _allows = false;
                        EndLastingCheats();
                        try
                        {
                            CampaignLoaded?.Invoke();
                        }
                        catch (Exception error)
                        {
                            Debug.LogException(error);
                        }
                        break;
                    // Gap and Same: everything stays as it is, the mark too, so the host's word
                    // to the others does not flicker while a land loads.
                }
                if (campaign != null && Time.realtimeSinceStartup >= _nextMarkCheck)
                {
                    _nextMarkCheck = Time.realtimeSinceStartup + 0.5f;
                    _marked = ReadMark(campaign);
                }
            }
            Publish();
        }

        // The game's loss in a fight with the Greed Queen does not end the reign: it reloads the
        // campaign's last save (a new campaign object of the same slot). What was on stays on, and
        // a mark set since that save is put back on the copy that comes back.
        private static void OnLossReload()
        {
            if (FollowsHost) return;
            try
            {
                var save = GlobalSaveData.loaded;
                _carrySlot = save.currentCampaign;
                _carryChallenge = save.currentChallenge;
                _carryMarked = _marked || ReadMark(CurrentCampaign());
                _carry = true;
                Trace.Log("cheats: the game reloads the campaign's last save after a loss" + (_carryMarked ? "; it stays marked" : ""));
            }
            catch (Exception error)
            {
                _carry = false;
                Trace.Log("cheats: could not note the loss reload: " + error.Message);
            }
        }

        private static bool InCarrySlot()
        {
            if (!_carry) return false;
            try
            {
                var save = GlobalSaveData.loaded;
                return save.currentCampaign == _carrySlot && save.currentChallenge == _carryChallenge;
            }
            catch (Exception)
            {
                return false;
            }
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
            if ((_lastFlags & Framing.CheatMarked) != 0 && (flags & Framing.CheatMarked) == 0) MarkDrops++;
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
