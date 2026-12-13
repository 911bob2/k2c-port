// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using K2C.Mod.Automation;
using K2C.Mod.Net;
using UnityEngine;
using AutomationExtensions = K2C.Mod.Automation.Extensions;

namespace K2C.Mod.Cheats
{
    /// <summary>Who asked for a cheat, as the side that runs it sees it.</summary>
    public enum CheatRequester
    {
        /// <summary>This side's own console (a player alone, or the host).</summary>
        Local,
        /// <summary>The playing client of an online game (its monarch is player two).</summary>
        Player,
        /// <summary>A watcher of an online game: never runs anything (only the monarchs cheat).</summary>
        Watcher,
    }

    /// <summary>
    /// Runs console lines (docs/port/debug-console.md). Only the side with world authority changes the game:
    /// alone, or as the host. The playing client's line goes to the host (frame CHEAT), which
    /// checks its policy, runs it and answers (CHEAT_RESULT); the game's own replication then
    /// carries the change, as it carries every change the host makes. A watcher cannot cheat.
    /// Main thread only; ticked from Session.Tick.
    /// </summary>
    public static class CheatRunner
    {
        /// <summary>The clock skips at most this far looking for dawn or dusk.</summary>
        private const float MaxSkipHours = 48f;
        private const float SkipStepHours = 0.5f; // per frame, as the automation's skip_time
        private const float RemoteTimeout = 300f;
        /// <summary>A peer gets at most this many commands taken per window (seconds), then one "slow down".</summary>
        public const int RateLimit = 5;
        public const float RateWindow = 2f;
        private const string OnlyMonarchs = "Only the monarchs can use the debug console; a watcher cannot.";

        private sealed class SkipJob
        {
            public bool ToDawn;
            public bool Passed;
            public float HoursLeft;
            public float Deadline;
            public CheatRequester Who;
            public int Peer = -1;
            public Action<CheatResult> Done;
        }

        private sealed class Pending
        {
            public Action<CheatResult> Done;
            public float Deadline;
        }

        private sealed class Rate
        {
            public readonly Queue<float> Taken = new Queue<float>();
            public float WarnedAt = -1f;
            public float LastSeen;
        }

        internal enum Admission
        {
            Run,
            SlowDown,
            Drop,
        }

        private static SkipJob _skip;
        private static uint _nextId;
        private static readonly Dictionary<uint, Pending> _pending = new Dictionary<uint, Pending>();
        private static readonly Dictionary<int, Rate> _recent = new Dictionary<int, Rate>();
        private static float _nextPrune;
        private static bool _installed;
        private static bool _infiniteApplied;
        private static bool _invulnerableApplied;
        private static float _nextApply;
        private static float _cleanupUntil = -1f;

        /// <summary>Commands this side ran that changed the game (world authority only).</summary>
        public static int Executed { get; private set; }

        /// <summary>True while a skip to dawn or dusk runs.</summary>
        public static bool Skipping => _skip != null;

        /// <summary>Monarchs found invulnerable from a save and set back (see <see cref="ClearSavedInvulnerability"/>).</summary>
        public static int SavedInvulnerabilityCleared { get; private set; }

        // ---- per frame -----------------------------------------------------------------------------

        internal static void Tick()
        {
            if (!_installed)
            {
                _installed = true;
                CheatAutomation.Install();
                // A switch turned off ends the lasting cheats and a running skip in the same frame.
                CheatPolicy.StateChanged += () =>
                {
                    _nextApply = 0f;
                    Guard("apply", ApplyLastingCheats);
                    if (_skip != null && !CheatPolicy.HostAllows) EndSkip(new CheatResult(CheatStatus.Failed, "The debug console was switched off; the clock stopped here."));
                };
                CheatPolicy.CampaignLoaded += () => _cleanupUntil = Time.realtimeSinceStartup + 180f;
            }
            CheatPolicy.Tick();
            Guard("apply", ApplyLastingCheats);
            if (_cleanupUntil > 0f) Guard("saved invulnerability", ClearSavedInvulnerability);
            if (_skip != null) Guard("skip", StepSkip);
            if (_pending.Count > 0) Guard("pending", ExpirePending);
            if (_recent.Count > 0 && Time.realtimeSinceStartup >= _nextPrune) Prune();
            Guard("console", CheatConsole.Tick);
            Guard("notices", CheatNotices.Tick);
        }

        private static void Guard(string what, Action step)
        {
            try
            {
                step();
            }
            catch (Exception error)
            {
                Trace.Once("cheats.tick." + what, "cheats: " + what + " failed: " + error);
                if (what == "skip" && _skip != null) EndSkip(new CheatResult(CheatStatus.Failed, "The clock could not run forward."));
            }
        }

        // Infinite money is the game's own static switch, read where the purse pays: every side
        // sets it from the policy (on a client or watcher, the host's). Invulnerability is a flag
        // of each monarch; damage is decided only where the world is (Damageable.ReceiveDamage
        // returns at once without world authority) and the game sends the flag to the others when
        // it changes, but not to a peer that joins later, so every side sets it for its own view.
        private static void ApplyLastingCheats()
        {
            if (CheatPolicy.InfiniteMoney)
            {
                if (!Wallet.InfiniteMoney) Wallet.InfiniteMoney = true;
                _infiniteApplied = true;
            }
            else if (_infiniteApplied)
            {
                Wallet.InfiniteMoney = false;
                _infiniteApplied = false;
            }
            var on = CheatPolicy.Invulnerable;
            if (!on && !_invulnerableApplied) return;
            if (on && Time.realtimeSinceStartup < _nextApply) return; // a new monarch is caught within half a second
            _nextApply = Time.realtimeSinceStartup + 0.5f;
            if (!on && _cleanupUntil > 0f)
            {
                // Another campaign was just loaded: its note is its own, and the cleanup below
                // reads it once the monarchs exist.
                _invulnerableApplied = false;
                return;
            }
            SetRulersInvulnerable(on);
            _invulnerableApplied = on;
            // The flag is saved with the monarchs (Damageable's persistent data). The campaign
            // notes that the cheat set it, so a later load with cheats off can set it back.
            if (!CheatPolicy.FollowsHost) CheatPolicy.SetCampaignNote(CheatPolicy.InvulnerableNote, on);
        }

        private static int SetRulersInvulnerable(bool on)
        {
            var kingdom = Kingdom();
            if (kingdom == null) return 0;
            var count = 0;
            foreach (var player in new[] { kingdom.playerOne, kingdom.playerTwo })
            {
                if (player == null) continue;
                var damageable = player.GetComponent<Damageable>();
                if (damageable == null) continue;
                if (damageable.invulnerable != on) damageable.invulnerable = on;
                count++;
            }
            return count;
        }

        /// <summary>
        /// A campaign was loaded with cheats off (they always are then). If it was saved while the
        /// invulnerability cheat was on, its monarchs come back invulnerable from the save: set
        /// them back once they exist. Only then, so the game's own uses of the flag (a monarch on
        /// the boat, a steed's jump attack) are left alone.
        /// </summary>
        private static void ClearSavedInvulnerability()
        {
            if (Time.realtimeSinceStartup > _cleanupUntil || CheatPolicy.FollowsHost)
            {
                _cleanupUntil = -1f;
                return;
            }
            if (!CheatPolicy.HasCampaignNote(CheatPolicy.InvulnerableNote))
            {
                if (CheatPolicy.CampaignPresent) _cleanupUntil = -1f;
                return;
            }
            if (CheatPolicy.Invulnerable) return; // switched on again meanwhile: nothing to undo
            // Once the game plays: by then the saved flags have been applied to the monarchs.
            var state = GameView.GameState;
            if (state != "Playing") return;
            var kingdom = Kingdom();
            if (kingdom == null || kingdom.playerOne == null) return;
            var found = 0;
            foreach (var player in new[] { kingdom.playerOne, kingdom.playerTwo })
            {
                var damageable = player != null ? player.GetComponent<Damageable>() : null;
                if (damageable == null || !damageable.invulnerable) continue;
                damageable.invulnerable = false;
                found++;
            }
            SavedInvulnerabilityCleared += found;
            CheatPolicy.SetCampaignNote(CheatPolicy.InvulnerableNote, false);
            _cleanupUntil = -1f;
            Trace.Log("cheats: the campaign was saved with the invulnerability cheat on; " + found +
                      " monarch(s) came back invulnerable and were set back");
        }

        // ---- entry points --------------------------------------------------------------------------

        /// <summary>
        /// Runs one console line as this side's player typed it. <paramref name="done"/> gets the
        /// outcome, now or on a later frame (a skip, or an answer from the host).
        /// </summary>
        public static void Submit(string line, Action<CheatResult> done)
        {
            if (done == null) done = _ => { };
            if (!CheatCommand.Parse(line, out var command, out var error))
            {
                done(new CheatResult(CheatStatus.Failed, error));
                return;
            }
            if (command.Kind == CheatKind.Help)
            {
                done(new CheatResult(CheatStatus.Info, CheatCommand.HelpText));
                return;
            }
            if (CheatPolicy.FollowsHost)
            {
                if (CheatPolicy.IsWatcher)
                {
                    done(new CheatResult(CheatStatus.Refused, OnlyMonarchs));
                    return;
                }
                // Only to a host that said it allows cheats (its CHEATS frame); any other host never hears of them.
                if (!CheatPolicy.HostAllows)
                {
                    done(new CheatResult(CheatStatus.Refused, "The host has not switched the debug console on."));
                    return;
                }
                var id = ++_nextId;
                if (!Session.SendCheatRequest(id, command.ToString()))
                {
                    done(new CheatResult(CheatStatus.Failed, "Not connected to the host."));
                    return;
                }
                _pending[id] = new Pending { Done = done, Deadline = Time.realtimeSinceStartup + RemoteTimeout };
                Trace.Log("cheats: sent '" + command + "' to the host (" + id + ")");
                return;
            }
            Execute(command, CheatRequester.Local, -1, done);
        }

        /// <summary>
        /// Host: whether a well-formed CHEAT from <paramref name="peer"/> is taken. Past the limit the
        /// peer hears "slow down" once per window; anything more is dropped unanswered.
        /// </summary>
        internal static Admission Admit(int peer)
        {
            var now = Time.realtimeSinceStartup;
            if (!_recent.TryGetValue(peer, out var rate)) _recent[peer] = rate = new Rate();
            rate.LastSeen = now;
            while (rate.Taken.Count > 0 && now - rate.Taken.Peek() > RateWindow) rate.Taken.Dequeue();
            if (rate.Taken.Count < RateLimit)
            {
                rate.Taken.Enqueue(now);
                return Admission.Run;
            }
            if (rate.WarnedAt >= 0f && now - rate.WarnedAt <= RateWindow) return Admission.Drop;
            rate.WarnedAt = now;
            Trace.Log("cheats: peer " + peer + " sends commands faster than " + RateLimit + " per " + RateWindow + " s");
            return Admission.SlowDown;
        }

        // Peers not heard from for a while are forgotten (a room sees few, but ids keep growing).
        private static void Prune()
        {
            var now = Time.realtimeSinceStartup;
            _nextPrune = now + 10f;
            List<int> stale = null;
            foreach (var entry in _recent)
                if (now - entry.Value.LastSeen > RateWindow * 2f) (stale ??= new List<int>()).Add(entry.Key);
            if (stale != null)
                foreach (var peer in stale) _recent.Remove(peer);
        }

        /// <summary>Host, after <see cref="Admit"/>: a console line from the player or a watcher.</summary>
        internal static void OnRemoteRequest(int peer, CheatRequester who, uint id, string line)
        {
            Action<CheatResult> answer = result => Session.SendCheatResult(peer, id, (byte)result.Status, result.Text);
            if (who == CheatRequester.Watcher)
            {
                Trace.Log("cheats: refused a command from watcher " + peer + " (only the monarchs cheat)");
                answer(new CheatResult(CheatStatus.Refused, OnlyMonarchs));
                return;
            }
            if (!CheatCommand.Parse(line, out var command, out var error))
            {
                answer(new CheatResult(CheatStatus.Failed, error));
                return;
            }
            if (command.Kind == CheatKind.Help)
            {
                answer(new CheatResult(CheatStatus.Info, CheatCommand.HelpText));
                return;
            }
            Execute(command, who, peer, answer);
        }

        /// <summary>Joiner: the host's answer to one of our lines.</summary>
        internal static void OnRemoteResult(uint id, byte status, string text)
        {
            if (!_pending.TryGetValue(id, out var pending)) return;
            _pending.Remove(id);
            var known = status <= (byte)CheatStatus.Info ? (CheatStatus)status : CheatStatus.Failed;
            Trace.Log("cheats: the host answered " + id + ": " + CheatResult.StatusName(known));
            Emit("cheat_result", known, text, "remote");
            Call(pending.Done, new CheatResult(known, text));
        }

        private static void ExpirePending()
        {
            var now = Time.realtimeSinceStartup;
            var connected = CheatPolicy.FollowsHost;
            List<uint> gone = null;
            foreach (var entry in _pending)
                if (!connected || now > entry.Value.Deadline) (gone ??= new List<uint>()).Add(entry.Key);
            if (gone == null) return;
            foreach (var id in gone)
            {
                var pending = _pending[id];
                _pending.Remove(id);
                Call(pending.Done, new CheatResult(CheatStatus.Failed, connected ? "The host did not answer." : "The online game ended."));
            }
        }

        // ---- running a command (world authority) -----------------------------------------------------

        private static void Execute(CheatCommand command, CheatRequester who, int peer, Action<CheatResult> done)
        {
            Action<CheatResult> finish = result =>
            {
                if (result.Status == CheatStatus.Done)
                {
                    Executed++;
                    CheatPolicy.MarkCampaign();
                }
                Trace.Log("cheats: " + Name(who) + " ran '" + command + "': " + CheatResult.StatusName(result.Status) +
                          (result.Text.Length > 0 ? " (" + result.Text.Replace('\n', ' ') + ")" : ""));
                Emit("cheat", result.Status, result.Text, Name(who), command.ToString());
                Call(done, result);
            };
            if (who == CheatRequester.Watcher)
            {
                finish(new CheatResult(CheatStatus.Refused, OnlyMonarchs));
                return;
            }
            if (!CheatPolicy.HostAllows)
            {
                finish(new CheatResult(CheatStatus.Refused, who == CheatRequester.Local
                    ? "The debug console is off. Switch it on on the Mod page first."
                    : "The host has not switched the debug console on."));
                return;
            }
            if (CheatPolicy.FollowsHost || !HasWorldAuthority())
            {
                finish(new CheatResult(CheatStatus.Refused, "Only the host can run debug console commands."));
                return;
            }
            var kingdom = Kingdom();
            if (!WorldReady() || kingdom == null)
            {
                finish(new CheatResult(CheatStatus.Failed, "No game is running."));
                return;
            }
            // From here on the game may change. A throwing game call ends the command as failed,
            // and the campaign is marked if anything may have been applied: never an effect
            // without the mark.
            var touched = false;
            CheatResult result;
            try
            {
                switch (command.Kind)
                {
                    case CheatKind.Coins:
                    case CheatKind.Gems:
                        result = AddCurrency(kingdom, who, command, ref touched);
                        break;
                    case CheatKind.Invulnerable:
                        touched = true;
                        CheatPolicy.SetInvulnerable(command.On);
                        _nextApply = 0f;
                        ApplyLastingCheats();
                        result = new CheatResult(CheatStatus.Done, command.On ? "The monarchs are invulnerable." : "The monarchs can be hurt again.");
                        break;
                    case CheatKind.InfiniteMoney:
                        touched = true;
                        CheatPolicy.SetInfiniteMoney(command.On);
                        ApplyLastingCheats();
                        result = new CheatResult(CheatStatus.Done, command.On ? "Paying no longer empties the purse." : "Paying costs again.");
                        break;
                    case CheatKind.SkipToDawn:
                    case CheatKind.SkipToDusk:
                        if (_skip != null)
                        {
                            result = new CheatResult(CheatStatus.Failed, "The clock is already running forward.");
                            break;
                        }
                        touched = true;
                        StartSkip(command.Kind == CheatKind.SkipToDawn, who, peer, finish);
                        return; // answered when the skip ends
                    default:
                        result = new CheatResult(CheatStatus.Failed, "That command cannot be run here.");
                        break;
                }
            }
            catch (Exception error)
            {
                Debug.LogException(error);
                result = new CheatResult(CheatStatus.Failed, "The game could not carry that out.");
            }
            finally
            {
                if (touched) CheatPolicy.MarkCampaign();
            }
            finish(result);
        }

        private static CheatResult AddCurrency(Kingdom kingdom, CheatRequester who, CheatCommand command, ref bool touched)
        {
            var player = who == CheatRequester.Player ? kingdom.playerTwo : kingdom.playerOne;
            var noun = command.Kind == CheatKind.Coins ? "coins" : "gems";
            if (player == null || player.wallet == null) return new CheatResult(CheatStatus.Failed, "Your monarch has no purse right now.");
            var type = command.Kind == CheatKind.Coins ? CurrencyType.Coins : CurrencyType.Gems;
            var wallet = player.wallet;
            var before = wallet.GetCurrency(type);
            touched = true;
            wallet.SetCurrency(type, before + command.Amount);
            var after = wallet.GetCurrency(type);
            // The other side's monarch: its own game holds the purse and takes the host's count
            // (the game's wallet message, as when the host corrects it).
            if (!player.hasLocalAuthority && after != before) player.SendWalletCurrencyCount(type);
            if (after <= before)
            {
                touched = false; // nothing changed
                return new CheatResult(CheatStatus.Failed, "The purse is full (" + after + " " + noun + ").");
            }
            return new CheatResult(CheatStatus.Done, "+" + (after - before) + " " + noun + " (" + after + " in the purse).");
        }

        // ---- skipping to dawn or dusk --------------------------------------------------------------

        private static void StartSkip(bool toDawn, CheatRequester who, int peer, Action<CheatResult> finish)
        {
            var director = GameView.Director;
            var atTarget = toDawn ? !director.IsNight : director.IsNight;
            _skip = new SkipJob
            {
                ToDawn = toDawn, Passed = !atTarget, HoursLeft = MaxSkipHours, Done = finish, Who = who, Peer = peer,
                Deadline = Time.realtimeSinceStartup + 900f,
            };
            Trace.Log("cheats: running the clock to the next " + (toDawn ? "dawn" : "dusk"));
        }

        private static void EndSkip(CheatResult result)
        {
            var job = _skip;
            _skip = null;
            if (job != null) job.Done(result);
        }

        // Half an hour per frame, so dusk, night and the day's turn happen through the game's own
        // per-frame logic. While the game is paused (alone, with the menu open) the clock waits.
        // The skip stops when cheats are switched off (StateChanged), when the game stops, and
        // when the client that asked for it is no longer in the game.
        private static void StepSkip()
        {
            var job = _skip;
            var director = GameView.Director;
            if (director == null || !WorldReady())
            {
                EndSkip(new CheatResult(CheatStatus.Failed, "The game stopped while the clock ran forward."));
                return;
            }
            if (!CheatPolicy.HostAllows)
            {
                EndSkip(new CheatResult(CheatStatus.Failed, "The debug console was switched off; the clock stopped here."));
                return;
            }
            if (job.Who == CheatRequester.Player && !Session.IsPlayingPeer(job.Peer))
            {
                EndSkip(new CheatResult(CheatStatus.Failed, "The player who asked left; the clock stopped here."));
                return;
            }
            if (Time.realtimeSinceStartup > job.Deadline)
            {
                EndSkip(new CheatResult(CheatStatus.Failed, "The clock did not get there in time."));
                return;
            }
            if (Time.timeScale <= 0f) return;
            var atTarget = job.ToDawn ? !director.IsNight : director.IsNight;
            if (job.Passed && atTarget)
            {
                EndSkip(new CheatResult(CheatStatus.Done, (job.ToDawn ? "Dawn of day " : "Dusk of day ") + GameView.Day + "."));
                return;
            }
            if (!atTarget) job.Passed = true;
            if (job.HoursLeft <= 0f)
            {
                EndSkip(new CheatResult(CheatStatus.Failed, "No " + (job.ToDawn ? "dawn" : "dusk") + " within " + MaxSkipHours + " hours."));
                return;
            }
            director.AdvanceTime(SkipStepHours);
            job.HoursLeft -= SkipStepHours;
        }

        // ---- helpers --------------------------------------------------------------------------------

        private static bool HasWorldAuthority()
        {
            try
            {
                return NetworkBigBoss.Instance != null && NetworkBigBoss.HasWorldAuth &&
                       NetworkBigBoss.Instance.clientCampaignStub == null;
            }
            catch (Exception)
            {
                return false;
            }
        }

        // A campaign's world is loaded and running (it may be paused: alone, with the menu open).
        private static bool WorldReady()
        {
            try
            {
                return ProgramDirector.state == ProgramDirector.State.RunningGame && Kingdom() != null && GameView.Director != null;
            }
            catch (Exception)
            {
                return false;
            }
        }

        internal static Kingdom Kingdom()
        {
            var managers = GameView.Managers;
            return managers != null && ProgramDirector.IsMainSceneActive() ? managers.kingdom : null;
        }

        private static string Name(CheatRequester who) =>
            who == CheatRequester.Local ? "the local player" : who == CheatRequester.Player ? "the client" : "a watcher";

        private static void Call(Action<CheatResult> done, CheatResult result)
        {
            try
            {
                done(result);
            }
            catch (Exception error)
            {
                Debug.LogException(error);
            }
        }

        private static void Emit(string name, CheatStatus status, string text, string who, string command = null)
        {
            if (Controller.Current == null) return;
            AutomationExtensions.Emit(name, "{\"status\":" + AutomationExtensions.Quote(CheatResult.StatusName(status)) +
                                  ",\"text\":" + AutomationExtensions.Quote(text ?? "") + ",\"who\":" + AutomationExtensions.Quote(who) +
                                  (command != null ? ",\"command\":" + AutomationExtensions.Quote(command) : "") +
                                  ",\"marked\":" + (CheatPolicy.CampaignMarked ? "true" : "false") + "}");
        }

        // ---- test aid (automation only) ---------------------------------------------------------------

        /// <summary>
        /// Test aid: one hit on a monarch through the game's own damage call (as an enemy's blow),
        /// on the side with world authority. Returns what happened, for the automation reply.
        /// </summary>
        internal static string TestHit(int playerIndex)
        {
            var kingdom = Kingdom();
            if (kingdom == null) return "no kingdom";
            var player = playerIndex == 2 ? kingdom.playerTwo : kingdom.playerOne;
            var damageable = player != null ? player.GetComponent<Damageable>() : null;
            if (damageable == null) return "no such monarch";
            if (!HasWorldAuthority()) return "no world authority here";
            damageable.ReceiveDamage(1, null, DamageSource.Troll);
            return "hit";
        }
    }
}
