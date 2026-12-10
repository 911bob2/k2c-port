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
using K2C.Mod.Net;
using UnityEngine;

namespace K2C.Mod.Cheats
{
    /// <summary>
    /// Passing notices about the debug console in an online game (docs/port/debug-console.md,
    /// "Online"): a joiner learns that the host's campaign is marked as cheated and when the host
    /// switches the console on or off; the host learns that its player can use it too. Shown with
    /// the game's own notification popup (<c>InterfaceOverlay.AddNotification</c>, the one its
    /// party invitations use): two lines for five seconds, local display only, nothing paused or
    /// blocked, also over the pause menu. The same facts stay in the network panel's status line
    /// on a joiner (NetPanel). Main thread only.
    /// </summary>
    public static class CheatNotices
    {
        private const float SettleSeconds = 3f; // after the session is connected, before the first notice

        private struct Notice
        {
            public string Line1, Line2, Why;
        }

        private static readonly Queue<Notice> _waiting = new Queue<Notice>();
        private static float _connectedSince = -1f;
        private static bool _hostHadPlayer;

        /// <summary>The last notice: its text, why it was given, and when (realtime).</summary>
        public static string LastText { get; private set; } = "";
        public static string LastWhy { get; private set; } = "";
        public static float LastAt { get; private set; } = -1f;
        /// <summary>Notices given so far (this run of the game).</summary>
        public static int Count { get; private set; }
        /// <summary>Whether the last one went to the game's popup (false: only the log and the status line).</summary>
        public static bool LastPopup { get; private set; }

        // The game's popup draws the first line large and the second small in a box about 20
        // large or 37 small letters wide on a phone (measured on the emulator, 2400x1080): longer
        // lines run out of the box. Keep line 1 to 20 letters and line 2 to 37.

        /// <summary>Joiner: a CHEATS frame. <paramref name="first"/> when it is the first of this session.</summary>
        internal static void OnHostFlags(bool first, byte before, byte now)
        {
            var watcher = CheatPolicy.IsWatcher;
            var on = (now & Framing.CheatAllowed) != 0;
            var marked = (now & Framing.CheatMarked) != 0;
            if (first)
            {
                // One notice at join, saying both when both hold.
                if (marked && on)
                    Queue("MARKED AS CHEATED", "THE DEBUG CONSOLE IS ON.", "join_marked_on");
                else if (marked)
                    Queue("MARKED AS CHEATED", "THE DEBUG CONSOLE WAS USED HERE.", "join_marked");
                else if (on)
                    Queue("DEBUG CONSOLE ON", watcher ? "THE HOST HAS IT ON." : "YOU CAN USE IT FROM THE PAUSE MENU.", "join_on");
                return;
            }
            var wasOn = (before & Framing.CheatAllowed) != 0;
            var wasMarked = (before & Framing.CheatMarked) != 0;
            if (on && !wasOn)
                Queue("CONSOLE SWITCHED ON", watcher ? "BY THE HOST." : "YOU CAN USE IT FROM THE PAUSE MENU.", "on");
            else if (!on && wasOn)
                Queue("CONSOLE SWITCHED OFF", "BY THE HOST.", "off");
            if (marked && !wasMarked)
                Queue("MARKED AS CHEATED", "THE DEBUG CONSOLE WAS JUST USED.", "marked");
        }

        /// <summary>Host: the switch went on (or a player joined while it is on).</summary>
        private static void HostLine(string why)
        {
            // The name is cut to 16 letters (with "...", 19 at most): line 2 stays within its 37.
            Queue("DEBUG CONSOLE ON", Net.Ui.NetPanel.PeerName(Session.RemoteName, "THE OTHER PLAYER") + " CAN USE IT TOO.", why);
        }

        internal static void OnSwitch(bool on)
        {
            if (on && Session.Role == SessionRole.Host && Session.State == SessionState.Connected) HostLine("host_on");
        }

        private static void Queue(string line1, string line2, string why)
        {
            _waiting.Enqueue(new Notice { Line1 = line1, Line2 = line2 ?? "", Why = why });
        }

        internal static void Tick()
        {
            var connected = Session.Busy && Session.State == SessionState.Connected;
            if (!connected)
            {
                _connectedSince = -1f;
                _hostHadPlayer = false;
                if (!Session.Busy) _waiting.Clear();
                return;
            }
            var now = Time.realtimeSinceStartup;
            if (_connectedSince < 0f) _connectedSince = now;
            if (Session.Role == SessionRole.Host)
            {
                // A player joined while the console is on.
                if (!_hostHadPlayer && CheatPolicy.HostAllows) HostLine("host_player_joined");
                _hostHadPlayer = true;
            }
            if (_waiting.Count == 0 || now - _connectedSince < SettleSeconds) return;
            // Handed over all at once: the game's popup queues them itself and shows one after the
            // other (InterfaceOverlay.AddNotification, about five seconds each and one between),
            // so two that come close together do not cover each other.
            while (_waiting.Count > 0) Show(_waiting.Dequeue());
        }

        private static void Show(Notice notice)
        {
            LastText = notice.Line2.Length > 0 ? notice.Line1 + "\n" + notice.Line2 : notice.Line1;
            LastWhy = notice.Why;
            LastAt = Time.realtimeSinceStartup;
            Count++;
            LastPopup = false;
            try
            {
                var managers = GameView.Managers;
                var overlay = managers != null && managers.game != null ? managers.game.interfaceOverlay : null;
                if (overlay != null && overlay.notificationPopup != null && !InterfaceOverlay.DebugDisable)
                {
                    overlay.AddNotification(notice.Line1, notice.Line2, null, allowInMenu: true);
                    LastPopup = true;
                }
            }
            catch (Exception error)
            {
                Trace.Once("cheats.notice", "debug console: the game's notification popup failed: " + error.Message);
            }
            Trace.Log("debug console notice (" + notice.Why + "): " + LastText.Replace('\n', ' '));
        }

        /// <summary>Whether the game's popup shows now (automation).</summary>
        public static bool PopupVisible
        {
            get
            {
                try
                {
                    var managers = GameView.Managers;
                    var overlay = managers != null && managers.game != null ? managers.game.interfaceOverlay : null;
                    return overlay != null && overlay.notificationPopup != null && overlay.notificationPopup.gameObject.activeInHierarchy;
                }
                catch (Exception)
                {
                    return false;
                }
            }
        }

        /// <summary>The two lines the game's popup shows now ("" while hidden; automation).</summary>
        public static string PopupText
        {
            get
            {
                try
                {
                    var managers = GameView.Managers;
                    var popup = managers != null && managers.game != null && managers.game.interfaceOverlay != null ? managers.game.interfaceOverlay.notificationPopup : null;
                    if (popup == null || !popup.gameObject.activeInHierarchy) return "";
                    return (popup.Text1 != null ? popup.Text1.text : "") + "\n" + (popup.Text2 != null ? popup.Text2.text : "");
                }
                catch (Exception)
                {
                    return "";
                }
            }
        }

        /// <summary>Notices waiting in the game's popup queue behind the one shown (automation).</summary>
        public static int PopupQueued
        {
            get
            {
                try
                {
                    var managers = GameView.Managers;
                    var overlay = managers != null && managers.game != null ? managers.game.interfaceOverlay : null;
                    return overlay != null && overlay._notificationsQueue != null ? overlay._notificationsQueue.Count : 0;
                }
                catch (Exception)
                {
                    return 0;
                }
            }
        }
    }
}
