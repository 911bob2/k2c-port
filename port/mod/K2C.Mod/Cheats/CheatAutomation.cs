// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using Coatsink.Common;
using K2C.Mod.Automation;
using K2C.Mod.Hooks;
using K2C.Mod.Net;
using UnityEngine;
using AutomationExtensions = K2C.Mod.Automation.Extensions;

namespace K2C.Mod.Cheats
{
    /// <summary>
    /// Automation commands of the cheat console (docs/port/automation.md, docs/port/debug-console.md):
    /// <list type="bullet">
    /// <item><c>cheats</c>: the policy, the mark and what they act on; with <c>value</c> 1 or 0 it
    /// first turns the "Allow cheats" switch, as the Mod page does (refused without world authority).</item>
    /// <item><c>cheat</c>: runs <c>text</c> as the player would: with <c>what</c> "console" (the
    /// default) through the pause menu's button, the console's field and its run button; with
    /// "direct" through the same entry point without the menu. Replies with the answer
    /// (status done, refused, failed or info), or "pending" after <c>wait</c> seconds.</item>
    /// <item><c>cheat_console</c>: <c>action</c> open, menu (the pause menu only), close (also closes
    /// the menu), back (only the console, as Escape does), state, dump,
    /// select (puts the menu's selection on the CHEATS button) or save_quit (the menu's
    /// "save and quit", to the title screen).</item>
    /// <item><c>cheat_test_hit</c> (test hook): one blow on monarch <c>value</c> (1 or 2) through
    /// the game's damage call, where the world is.</item>
    /// <item><c>cheat_test_end</c> (test hook, where the world is): ends the reign or the land as
    /// the game itself does, to check what the policy keeps across it. <c>what</c> lose (the call
    /// the game makes when the last crown is taken), loss_reload (its loss in a Greed Queen fight,
    /// which reloads the last save), sail (to land <c>value</c>, as the game's own debug panel sails,
    /// without the boat or the map) or advance (the signal a tap gives, which moves a loss or
    /// sailing screen on).</item>
    /// </list>
    /// Events: <c>cheat</c> where a command was run (its status and text), <c>cheat_result</c> where
    /// a host's answer arrived.
    /// </summary>
    internal static class CheatAutomation
    {
#pragma warning disable 0649 // filled by JsonUtility
        [Serializable]
        private sealed class Request
        {
            public int id;
            public string text;
            public string what;
            public string action;
            public float value = float.NaN;
            public float wait = float.NaN;
        }
#pragma warning restore 0649

        [Serializable]
        private sealed class State
        {
            public bool allowed;
            public bool can_set;
            public bool follows_host;
            public bool host_knows_cheats;
            public bool infinite_money;
            public bool invulnerable;
            public bool marked;
            public int mark_drops;
            public int executed;
            public bool skipping;
            public bool wallet_infinite_money;
            public bool p1_invulnerable;
            public bool p2_invulnerable;
            public int p1_coins = -1;
            public int p1_gems = -1;
            public int p2_coins = -1;
            public int p2_gems = -1;
            public string role;
            public string[] dlc_owned;
            public int biome = -1;
            public bool is_watcher;
            public bool can_use;
            public bool console_ready;
            public bool menu_shown;
            public bool menu_interactable;
            public bool holding_menu;
            public string selected;
            public string program_state;
            public string game_state;
            public int land = -1;
            public int reign = -1;
            public bool invulnerable_note;
            public int saved_invulnerability_cleared;
            public string notice_text;
            public string notice_why;
            public float notice_age = -1f;
            public int notice_count;
            public bool notice_popup;
            public bool notice_popup_visible;
            public string notice_popup_text;
            public int notice_popup_queued;
            public string net_status;
            public bool console_open;
            public bool console_button;
            public bool mark_label;
            public string[] console_lines;
            public int console_results;
            public string[] dump;
            // cheat: the answer
            public string status;
            public string result;
        }

        internal static void Install()
        {
            AutomationExtensions.Register("cheats", Policy);
            AutomationExtensions.Register("cheat", Cheat);
            AutomationExtensions.Register("cheat_console", ConsoleCommand);
            AutomationExtensions.Register("cheat_test_hit", TestHit);
            AutomationExtensions.Register("cheat_test_end", TestEnd);
        }

        private static Request Read(string line, Action<string, string> reply)
        {
            try
            {
                return JsonUtility.FromJson<Request>(line) ?? new Request();
            }
            catch (Exception error)
            {
                reply(null, "bad request: " + error.Message);
                return null;
            }
        }

        private static float Deadline(Request request, float fallback) =>
            Time.realtimeSinceStartup + (float.IsNaN(request.wait) ? fallback : Mathf.Clamp(request.wait, 0f, 600f));

        private static bool Policy(string line, Action<string, string> reply)
        {
            var request = Read(line, reply);
            if (request == null) return true;
            if (!float.IsNaN(request.value))
            {
                var on = request.value != 0f;
                if (!CheatPolicy.CanSet)
                {
                    reply(null, "only the host of the game (or a player alone, in a campaign) can turn the switch");
                    return true;
                }
                CheatPolicy.SetHostAllows(on);
            }
            reply(Describe(null, false), null);
            return true;
        }

        private static bool Cheat(string line, Action<string, string> reply)
        {
            var request = Read(line, reply);
            if (request == null) return true;
            if (request.text == null)
            {
                reply(null, "cheat needs 'text'");
                return true;
            }
            var controller = Controller.Current;
            if (controller == null) return false;
            var deadline = Deadline(request, 60f);
            var direct = request.what == "direct";
            if (direct)
            {
                CheatResult? answer = null;
                CheatRunner.Submit(request.text, result => answer = result);
                controller.AddPending(() =>
                {
                    if (answer == null && Time.realtimeSinceStartup < deadline) return false;
                    reply(Describe(answer, false), null);
                    return true;
                });
                return true;
            }
            if (request.what != null && request.what != "console")
            {
                reply(null, "what must be console or direct");
                return true;
            }
            var typed = false;
            var results = 0;
            var opener = new Opener();
            controller.AddPending(() =>
            {
                if (!typed)
                {
                    if (!CheatConsole.IsOpen)
                    {
                        if (Time.realtimeSinceStartup > deadline)
                        {
                            reply(null, "the console did not open: " + opener.Why);
                            return true;
                        }
                        opener.Step();
                        return false;
                    }
                    results = CheatConsole.ResultCount;
                    if (!CheatConsole.TypeAndRun(request.text))
                    {
                        reply(null, "the console's run button is not usable");
                        return true;
                    }
                    typed = true;
                }
                if (CheatConsole.ResultCount > results)
                {
                    reply(Describe(CheatConsole.LastResult, false), null);
                    return true;
                }
                if (Time.realtimeSinceStartup < deadline) return false;
                reply(Describe(null, false), null); // still pending
                return true;
            });
            return true;
        }

        private static bool ConsoleCommand(string line, Action<string, string> reply)
        {
            var request = Read(line, reply);
            if (request == null) return true;
            var controller = Controller.Current;
            if (controller == null) return false;
            var deadline = Deadline(request, 30f);
            switch (string.IsNullOrEmpty(request.action) ? "state" : request.action)
            {
                case "state":
                    reply(Describe(null, false), null);
                    return true;
                case "dump":
                    reply(Describe(null, true), null);
                    return true;
                case "open":
                {
                    var opener = new Opener();
                    controller.AddPending(() =>
                    {
                        if (CheatConsole.IsOpen)
                        {
                            reply(Describe(null, false), null);
                            return true;
                        }
                        if (Time.realtimeSinceStartup > deadline)
                        {
                            reply(null, "the console did not open: " + opener.Why);
                            return true;
                        }
                        opener.Step();
                        return false;
                    });
                    return true;
                }
                case "menu":
                {
                    // The pause menu on its main page, without the console (its layout as the game
                    // has it while the button is not shown). Replies a second after it shows, once
                    // the menu has laid itself out.
                    var opener = new Opener { MenuOnly = true };
                    var shownAt = -1f;
                    controller.AddPending(() =>
                    {
                        var now = Time.realtimeSinceStartup;
                        if (now > deadline)
                        {
                            reply(null, "the menu did not open: " + opener.Why);
                            return true;
                        }
                        if (!Menu.IsMenuShown || (SingletonMonoBehaviour<LoginScreens>.InstExists && SingletonMonoBehaviour<LoginScreens>.Inst.gameObject.activeInHierarchy))
                        {
                            shownAt = -1f;
                            opener.Step();
                            return false;
                        }
                        if (shownAt < 0f) shownAt = now;
                        if (now - shownAt < 1f) return false;
                        reply(Describe(null, false), null);
                        return true;
                    });
                    return true;
                }
                case "close":
                    CheatConsole.Close();
                    if (SingletonMonoBehaviour<Menu>.InstExists && Menu.IsMenuShown) SingletonMonoBehaviour<Menu>.Inst.Hide();
                    controller.AddPending(() =>
                    {
                        if (Menu.IsMenuShown && Time.realtimeSinceStartup < deadline) return false;
                        reply(Describe(null, false), Menu.IsMenuShown ? "the menu did not close" : null);
                        return true;
                    });
                    return true;
                case "back":
                {
                    // The console's own close, as Escape or CLOSE does: the menu stays. Replies two
                    // frames later, once the menu has its "back" again.
                    CheatConsole.Close();
                    var frame = Time.frameCount + 2;
                    controller.AddPending(() =>
                    {
                        if (Time.frameCount < frame && Time.realtimeSinceStartup < deadline) return false;
                        reply(Describe(null, false), null);
                        return true;
                    });
                    return true;
                }
                case "select":
                {
                    var events = UnityEngine.EventSystems.EventSystem.current;
                    if (!CheatConsole.ButtonVisible || events == null)
                    {
                        reply(null, "the CHEATS button is not shown");
                        return true;
                    }
                    CheatConsole.SelectButton();
                    reply(Describe(null, false), null);
                    return true;
                }
                case "save_quit":
                {
                    var opener = new Opener { MenuOnly = true };
                    var pressed = false;
                    controller.AddPending(() =>
                    {
                        if (Time.realtimeSinceStartup > deadline)
                        {
                            reply(Describe(null, false), pressed ? "still not at the title screen" : "the menu did not open: " + opener.Why);
                            return true;
                        }
                        if (!pressed)
                        {
                            if (!Menu.IsMenuShown)
                            {
                                opener.Step();
                                return false;
                            }
                            var menu = SingletonMonoBehaviour<Menu>.Inst;
                            CheatConsole.Close();
                            menu.OnButtonSaveAndQuit(); // the button's own action
                            pressed = true;
                            return false;
                        }
                        if (ProgramDirector.state != ProgramDirector.State.ShowingSplash) return false;
                        reply(Describe(null, false), null);
                        return true;
                    });
                    return true;
                }
                default:
                    reply(null, "unknown cheat_console action (open, close, back, state, dump, select, save_quit)");
                    return true;
            }
        }

        private static bool TestHit(string line, Action<string, string> reply)
        {
            var request = Read(line, reply);
            if (request == null) return true;
            var which = float.IsNaN(request.value) ? 1 : (int)request.value;
            string outcome;
            try
            {
                outcome = CheatRunner.TestHit(which);
            }
            catch (Exception error)
            {
                outcome = "threw " + error.GetType().Name + ": " + error.Message;
            }
            reply(outcome == "hit" ? Describe(null, false) : null, outcome == "hit" ? null : outcome);
            return true;
        }

        // Test hook: the game's own calls that end a reign or a land. Only where the world is (a
        // player alone or the host), and only while the game plays, except the tap.
        private static bool TestEnd(string line, Action<string, string> reply)
        {
            var request = Read(line, reply);
            if (request == null) return true;
            var game = SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst.game : null;
            if (game == null || !NetworkBigBoss.HasWorldAuth || CheatPolicy.FollowsHost)
            {
                reply(null, "only where the world is, in a game");
                return true;
            }
            var what = request.what ?? "";
            if (what != "advance" && game.state != Game.State.Playing)
            {
                reply(null, "the game is not playing (" + game.state + ")");
                return true;
            }
            try
            {
                switch (what)
                {
                    case "lose":
                        game.Lose();
                        break;
                    case "loss_reload":
                        game.LossReload();
                        break;
                    case "sail":
                    {
                        var campaign = CampaignSaveData.current;
                        var land = float.IsNaN(request.value) ? -1 : (int)request.value;
                        if (campaign == null || land < 0 || land >= campaign.MaxIslands)
                        {
                            reply(null, "sail needs a land 'value' from 0 to " + (campaign != null ? campaign.MaxIslands - 1 : 0));
                            return true;
                        }
                        game.SailAway(SailAwayGroup.None, land);
                        break;
                    }
                    case "advance":
                        // The signal the game's own tap sends on these screens (Game.ShortTap), which
                        // its loss-reload screen also waits for.
                        if (game.state != Game.State.Loss && game.state != Game.State.LossReload && game.state != Game.State.SailingAway)
                        {
                            reply(null, "no ending to move on (" + game.state + ")");
                            return true;
                        }
                        game.run.SetArg0(Game.RunSignal.AdvanceEnding);
                        break;
                    default:
                        reply(null, "what must be lose, loss_reload, sail or advance");
                        return true;
                }
            }
            catch (Exception error)
            {
                reply(null, "threw " + error.GetType().Name + ": " + error.Message);
                return true;
            }
            reply(Describe(null, false), null);
            return true;
        }

        // As a player: the pause menu (the game's own "show menu" request), then its "CHEATS" button.
        private sealed class Opener
        {
            private int _asks;
            private float _next;
            public string Why = "not tried";
            public bool MenuOnly;

            public void Step()
            {
                var now = Time.realtimeSinceStartup;
                if (!MenuOnly && !CheatConsole.CanUse)
                {
                    Why = CheatPolicy.IsWatcher ? "a watcher's pause menu has no debug console button"
                        : "the debug console is off, so the pause menu has no debug console button";
                    return;
                }
                if (!Menu.IsMenuShown)
                {
                    // Asked again now and then: the game turns the request down while it is busy.
                    if (now >= _next && SingletonMonoBehaviour<Managers>.InstExists && SingletonMonoBehaviour<Managers>.Inst.game != null)
                    {
                        var game = SingletonMonoBehaviour<Managers>.Inst.game;
                        _asks++;
                        game.TryShowMenu(0);
                        _next = now + 1.5f;
                    }
                    Why = "the pause menu is not shown (asked " + _asks + " times; game " + GameView.GameState + ")";
                    return;
                }
                if (SingletonMonoBehaviour<LoginScreens>.InstExists && SingletonMonoBehaviour<LoginScreens>.Inst.gameObject.activeInHierarchy)
                {
                    Why = "the cloud-save login screen is up";
                    if (now >= _next)
                    {
                        _next = now + 1f;
                        SingletonMonoBehaviour<LoginScreens>.Inst.OnContinueClick();
                    }
                    return;
                }
                if (MenuOnly) return;
                if (!CheatConsole.ButtonVisible)
                {
                    Why = "the debug console button is not shown (console set up: " + CheatConsole.Ready + ")";
                    return;
                }
                if (now < _next) return;
                _next = now + 2f;
                Why = "pressed CHEATS";
                CheatConsole.Open(); // the button's own action
            }
        }

        private static string Describe(CheatResult? answer, bool dump)
        {
            var state = new State
            {
                allowed = CheatPolicy.HostAllows, can_set = CheatPolicy.CanSet, follows_host = CheatPolicy.FollowsHost,
                host_knows_cheats = CheatPolicy.HostKnowsCheats, infinite_money = CheatPolicy.InfiniteMoney,
                invulnerable = CheatPolicy.Invulnerable, marked = CheatPolicy.CampaignMarked, mark_drops = CheatPolicy.MarkDrops, executed = CheatRunner.Executed,
                skipping = CheatRunner.Skipping, wallet_infinite_money = Wallet.InfiniteMoney, role = Session.Role.ToString(),
                console_ready = CheatConsole.Ready, console_open = CheatConsole.IsOpen, console_button = CheatConsole.ButtonVisible,
                mark_label = CheatConsole.MarkLabelVisible, console_results = CheatConsole.ResultCount,
                is_watcher = CheatPolicy.IsWatcher, can_use = CheatConsole.CanUse, holding_menu = CheatConsole.HoldingMenu,
                invulnerable_note = CheatPolicy.HasCampaignNote(CheatPolicy.InvulnerableNote),
                saved_invulnerability_cleared = CheatRunner.SavedInvulnerabilityCleared,
                notice_text = CheatNotices.LastText, notice_why = CheatNotices.LastWhy, notice_count = CheatNotices.Count,
                notice_age = CheatNotices.LastAt < 0f ? -1f : Time.realtimeSinceStartup - CheatNotices.LastAt,
                notice_popup = CheatNotices.LastPopup, notice_popup_visible = CheatNotices.PopupVisible,
                notice_popup_text = CheatNotices.PopupText, notice_popup_queued = CheatNotices.PopupQueued,
                net_status = K2C.Mod.Net.Ui.NetPanel.CurrentLine,
                status = answer.HasValue ? CheatResult.StatusName(answer.Value.Status) : "pending",
                result = answer.HasValue ? answer.Value.Text : "",
            };
            try
            {
                state.program_state = ProgramDirector.state.ToString();
                state.game_state = GameView.GameState;
                state.menu_shown = Menu.IsMenuShown;
                if (SingletonMonoBehaviour<Menu>.InstExists) state.menu_interactable = SingletonMonoBehaviour<Menu>.Inst._interactable;
                var events = UnityEngine.EventSystems.EventSystem.current;
                var selected = events != null ? events.currentSelectedGameObject : null;
                state.selected = selected != null ? selected.name : "";
            }
            catch (Exception)
            {
                // between scenes
            }
            var lines = new List<string>(CheatConsole.Lines);
            state.console_lines = lines.ToArray();
            try
            {
                var kingdom = CheatRunner.Kingdom();
                if (kingdom != null)
                {
                    Read(kingdom.playerOne, out state.p1_coins, out state.p1_gems, out state.p1_invulnerable);
                    Read(kingdom.playerTwo, out state.p2_coins, out state.p2_gems, out state.p2_invulnerable);
                }
                var campaign = CampaignSaveData.current;
                if (campaign != null)
                {
                    state.biome = campaign.BiomeIndex;
                    state.land = campaign.CurrentLand;
                    state.reign = campaign.reign;
                }
            }
            catch (Exception)
            {
                // the world is being built or torn down
            }
            var owned = new List<string>();
            foreach (DlcType dlc in Enum.GetValues(typeof(DlcType)))
                if (OwnedListDlcProvider.Ownership(dlc) == true) owned.Add(dlc.ToString());
            state.dlc_owned = owned.ToArray();
            if (dump) state.dump = CheatConsole.Dump();
            return JsonUtility.ToJson(state);
        }

        private static void Read(Player player, out int coins, out int gems, out bool invulnerable)
        {
            coins = gems = -1;
            invulnerable = false;
            if (player == null) return;
            if (player.wallet != null)
            {
                coins = player.wallet.GetCurrency(CurrencyType.Coins);
                gems = player.wallet.GetCurrency(CurrencyType.Gems);
            }
            var damageable = player.GetComponent<Damageable>();
            invulnerable = damageable != null && damageable.invulnerable;
        }
    }
}
