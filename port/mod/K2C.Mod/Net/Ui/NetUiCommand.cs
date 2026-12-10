// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using Coatsink.Common;
using UnityEngine;
using AutomationExtensions = K2C.Mod.Automation.Extensions;

namespace K2C.Mod.Net.Ui
{
    /// <summary>
    /// Automation command <c>net_ui</c> (docs/port/automation.md): drives the network panel through
    /// its own controls (the menu's open call and its network button, the toggle's value, the
    /// field's text and the connect button's click, the message box's OK button) and reports what
    /// the panel shows. Registered only while automation is on.
    /// </summary>
    internal static class NetUiCommand
    {
#pragma warning disable 0649 // filled by JsonUtility
        [Serializable]
        private sealed class Request
        {
            public string action;
            public string text;
            public float value = float.NaN;
            public float wait = float.NaN;
        }
#pragma warning restore 0649

        [Serializable]
        private sealed class Reply
        {
            public string action;
            public bool ready;
            public bool menu_shown;
            public bool panel_open;
            public bool online_section;
            public bool join_allowed_visible;
            public bool direct_visible;
            public bool disconnect_visible;
            public bool toggle_on;
            public bool toggle_interactable;
            public string field_text;
            public bool field_read_only;
            public string field_hint;
            public string status;
            public string status_shown;
            public bool connect_interactable;
            public bool field_interactable;
            public string notice;
            public int notice_count;
            public string dialog_text;
            public float dialog_wrap_width;
            public string[] hit_areas;
            public string message;
            public int message_count;
            public bool dialog_open;
            public bool watch_offer;
            public string session_state;
            public string session_role;
            public string code;
            public string relay;
            public string relay_source;
            public string net;
            public string game_version;
            public bool game_version_baked;
            public string[] dump;
            // Names (docs/port/player-names.md): the recent notices, this side's name, every peer, the game's name box.
            public string[] notices;
            public string local_name;
            public string status_line; // the status line as it would be now, also with no panel set up
            // "peers" (PeerRow objects) and "user_box" (UserBox) are added by State: JsonUtility
            // leaves out fields of the mod's own classes inside another (the mod is loaded at run time).
        }

        [Serializable]
        private sealed class PeerRow
        {
            public int peer;
            public string role;
            public string name;
            public bool named;
            public int net;
            public string patch;
            public string platform;
            public bool has_info;
        }

        [Serializable]
        private sealed class UserBox
        {
            public bool exists;
            public bool active;
            public bool in_hierarchy;
            public float alpha;
            public string local;
            public string remote;
            public float[] screen_rect;
            // The pixel-font texts drawn over the game's (UserBoxText): whether both exist, what
            // they show, their font and size, the letters that font lacks, the game texts' alpha.
            public bool pixel;
            public string shown_local;
            public string shown_remote;
            public string font;
            public int font_size;
            public string missing;
            public float game_alpha;
        }

        public static void Install(Action<Func<bool>> addPending)
        {
            AutomationExtensions.Register("net_ui", (line, reply) => Handle(line, reply, addPending));
        }

        private static bool Handle(string line, Action<string, string> reply, Action<Func<bool>> addPending)
        {
            Request request;
            try
            {
                request = JsonUtility.FromJson<Request>(line) ?? new Request();
            }
            catch (Exception error)
            {
                reply(null, "bad request: " + error.Message);
                return true;
            }
            var action = string.IsNullOrEmpty(request.action) ? "state" : request.action;
            var deadline = Time.realtimeSinceStartup + (float.IsNaN(request.wait) ? 20f : Mathf.Clamp(request.wait, 0f, 120f));
            switch (action)
            {
                case "state":
                    reply(State(action, false), null);
                    return true;
                case "dump":
                    reply(State(action, true), null);
                    return true;
                case "open":
                    Open(action, reply, addPending, deadline);
                    return true;
                case "close":
                {
                    var menu = NetPanel.CurrentMenu;
                    if (menu != null && Menu.IsMenuShown) menu.Hide();
                    addPending(() =>
                    {
                        if (Menu.IsMenuShown && Time.realtimeSinceStartup < deadline) return false;
                        reply(State(action, false), Menu.IsMenuShown ? "the menu did not close" : null);
                        return true;
                    });
                    return true;
                }
                case "toggle_host":
                {
                    var menu = PanelOrFail(reply);
                    if (menu == null) return true;
                    var toggle = menu.rootNetConnectUI_JoinAllowed;
                    var on = float.IsNaN(request.value) ? !toggle.isOn : request.value != 0f;
                    if (!toggle.gameObject.activeInHierarchy || !toggle.interactable || !PanelIdle(menu))
                    {
                        reply(null, "the allow-joining toggle is not usable now (visible " +
                                    toggle.gameObject.activeInHierarchy + ", interactable " + toggle.interactable +
                                    ", panel waiting for input " + PanelIdle(menu) + ")");
                        return true;
                    }
                    Trace.Log("net_ui: switching allow-joining " + (on ? "on" : "off"));
                    toggle.isOn = on; // fires the toggle's own onValueChanged
                    reply(State(action, false), null);
                    return true;
                }
                case "connect":
                {
                    var menu = PanelOrFail(reply);
                    if (menu == null) return true;
                    var field = menu.rootNetConnectUI_ConnectIP;
                    var button = menu.rootNetConnectUI_DirectConnect;
                    if (request.text != null && !field.readOnly) field.text = request.text;
                    if (!button.gameObject.activeInHierarchy || !button.interactable)
                    {
                        reply(null, "the connect button is not usable now");
                        return true;
                    }
                    Trace.Log("net_ui: connect pressed with \"" + field.text + "\"");
                    button.onClick.Invoke(); // the button's own listeners (the menu's OnButtonDirectConnect)
                    reply(State(action, false), null);
                    return true;
                }
                case "dismiss":
                case "cancel":
                {
                    // dismiss presses OK (also "watch" on the offer to watch), cancel presses cancel.
                    var ok = action == "dismiss";
                    if (!NetPanel.DialogOpen)
                    {
                        reply(null, "no message box is open");
                        return true;
                    }
                    var nextPress = 0f;
                    addPending(() =>
                    {
                        if (!NetPanel.DialogOpen)
                        {
                            reply(State(action, false), null);
                            return true;
                        }
                        if (Time.realtimeSinceStartup > deadline)
                        {
                            reply(null, "the message box did not close");
                            return true;
                        }
                        // OK once the box takes input (after its fade-in); again if a press got lost.
                        if (Time.realtimeSinceStartup >= nextPress && NetPanel.DismissMessage(ok))
                            nextPress = Time.realtimeSinceStartup + 2f;
                        return false;
                    });
                    return true;
                }
                case "confirm_skin":
                {
                    // A joining player picks their appearance during the game's join flow; this
                    // presses "select" on the preselected one and waits for the session's outcome.
                    var shownAt = -1f;
                    addPending(() =>
                    {
                        switch (Session.State)
                        {
                            case SessionState.Connected:
                                reply(State(action, false), null);
                                return true;
                            case SessionState.Failed:
                            case SessionState.Idle:
                                reply(null, "the join ended: " + (Session.LastError ?? "unknown"));
                                return true;
                        }
                        if (Time.realtimeSinceStartup > deadline)
                        {
                            reply(null, "not connected in time (state " + Session.State + ")");
                            return true;
                        }
                        K2C.Mod.Automation.NetCommands.ConfirmSkinSelect(ref shownAt);
                        return false;
                    });
                    return true;
                }
                default:
                    reply(null, "unknown net_ui action '" + action +
                                "' (state, dump, open, close, toggle_host, connect, dismiss, cancel, confirm_skin)");
                    return true;
            }
        }

        // Each control's own rectangle and its touch area, in screen pixels.
        private static string[] HitAreas(params UnityEngine.UI.Selectable[] controls)
        {
            var lines = new System.Collections.Generic.List<string>();
            foreach (var control in controls)
            {
                if (control == null) continue;
                var own = K2C.Mod.Ui.TouchTargets.PixelsPerUnit((RectTransform)control.transform);
                var hit = K2C.Mod.Ui.TouchTargets.HitRect(control);
                var size = ((RectTransform)control.transform).rect.size * own;
                lines.Add(control.name + " size_px=" + size.x.ToString("0") + "x" + size.y.ToString("0") +
                          (hit.HasValue ? " hit_px=" + hit.Value.width.ToString("0") + "x" + hit.Value.height.ToString("0") : " hit=none") +
                          " dpi=" + K2C.Mod.Ui.TouchTargets.ScreenDpi.ToString("0"));
            }
            return lines.ToArray();
        }

        private static Menu PanelOrFail(Action<string, string> reply)
        {
            var menu = NetPanel.CurrentMenu;
            if (menu == null)
            {
                reply(null, "the network panel is not set up (no menu yet)");
                return null;
            }
            if (!PanelOpen(menu))
            {
                reply(null, "the network panel is not open (net_ui open)");
                return null;
            }
            return menu;
        }

        // Shown and accepting input: the menu makes the panel interactable at the end of its fade-in.
        private static bool PanelOpen(Menu menu) =>
            menu != null && menu.networkingPanel != null && menu.networkingPanel.gameObject.activeInHierarchy &&
            menu.networkingPanel.alpha > 0.99f && menu.networkingPanel.interactable;

        // The panel's routine is at its "wait for a button" step (not fading in, not running an
        // earlier press). A press made before that is lost, for a player as well.
        private static bool PanelIdle(Menu menu) =>
            PanelOpen(menu) && menu.showNetworkingPanel is IHaglet routine && routine.directCalleeCount == 0;

        // As a player does: the pause menu (the game's own "show menu" request), then its network
        // button.
        private static void Open(string action, Action<string, string> reply, Action<Func<bool>> addPending, float deadline)
        {
            var nextPress = 0f;
            var asked = false;
            addPending(() =>
            {
                var menu = NetPanel.CurrentMenu;
                if (menu != null && PanelIdle(menu))
                {
                    reply(State(action, false), null);
                    return true;
                }
                if (Time.realtimeSinceStartup > deadline)
                {
                    reply(null, "the network panel did not open (menu shown " + Menu.IsMenuShown + ", game " +
                                Automation.GameView.GameState + ")");
                    return true;
                }
                if (menu == null) return false;
                if (!Menu.IsMenuShown)
                {
                    if (!asked && SingletonMonoBehaviour<Managers>.InstExists && SingletonMonoBehaviour<Managers>.Inst.game != null)
                    {
                        asked = true;
                        SingletonMonoBehaviour<Managers>.Inst.game.TryShowMenu(0);
                    }
                    nextPress = Time.realtimeSinceStartup + 0.5f; // let the main panel come up
                    return false;
                }
                if (SingletonMonoBehaviour<LoginScreens>.InstExists &&
                    SingletonMonoBehaviour<LoginScreens>.Inst.gameObject.activeInHierarchy)
                {
                    // The first menu of a session offers the cloud-save login; a player closes it.
                    if (Time.realtimeSinceStartup >= nextPress)
                    {
                        nextPress = Time.realtimeSinceStartup + 1f;
                        Trace.Log("net_ui: closing the cloud-save login screen");
                        SingletonMonoBehaviour<LoginScreens>.Inst.OnContinueClick();
                    }
                    return false;
                }
                if (menu.showNetworkingPanel.started && !menu.showNetworkingPanel.completed)
                    return false; // opening (fading in)
                if (Time.realtimeSinceStartup >= nextPress)
                {
                    // The main panel's multiplayer button.
                    nextPress = Time.realtimeSinceStartup + 3f;
                    menu.OnButtonOpenNetMenu();
                }
                return false;
            });
        }

        private static string State(string action, bool dump)
        {
            NetPanel.RefreshNow();
            var reply = new Reply
            {
                action = action, ready = NetPanel.Ready, menu_shown = Menu.IsMenuShown, status = NetPanel.StatusText,
                status_shown = NetPanel.StatusShown, notice = NetPanel.LastNotice, notice_count = NetPanel.NoticeCount,
                dialog_text = NetPanel.DialogOpen ? NetPanel.DialogShown : "", dialog_wrap_width = NetPanel.DialogWrapWidth,
                message = NetPanel.LastMessage, message_count = NetPanel.MessageCount, dialog_open = NetPanel.DialogOpen,
                session_state = Session.State.ToString(), code = Session.Code ?? "",
                watch_offer = NetPanel.WatchOfferOpen, session_role = Session.Role.ToString(),
                relay = RelayClient.SafeUrl(RelaySettings.Effective), relay_source = RelaySettings.Source, game_version = ModEnv.GameVersion,
                game_version_baked = ModEnv.GameVersionBaked, field_text = "", field_hint = "",
            };
            try
            {
                reply.net = Session.NetTag;
            }
            catch (Exception)
            {
                reply.net = "";
            }
            var menu = NetPanel.CurrentMenu;
            if (menu != null)
            {
                reply.panel_open = PanelOpen(menu);
                reply.online_section = menu.rootNetConnectUI_OnlineCoopSection != null && menu.rootNetConnectUI_OnlineCoopSection.activeSelf;
                reply.join_allowed_visible = menu.rootNetConnectUI_JoinAllowed.gameObject.activeSelf;
                reply.direct_visible = menu.rootNetConnectUI_Direct != null && menu.rootNetConnectUI_Direct.gameObject.activeSelf;
                reply.disconnect_visible = menu.rootNetConnectUI_Disconnect != null && menu.rootNetConnectUI_Disconnect.gameObject.activeSelf;
                reply.toggle_on = menu.rootNetConnectUI_JoinAllowed.isOn;
                reply.toggle_interactable = menu.rootNetConnectUI_JoinAllowed.interactable;
                var field = menu.rootNetConnectUI_ConnectIP;
                reply.field_text = field.text ?? "";
                reply.field_read_only = field.readOnly;
                reply.field_hint = field.placeholder is UnityEngine.UI.Text hint ? hint.text : "";
                reply.field_interactable = field.interactable;
                reply.connect_interactable = menu.rootNetConnectUI_DirectConnect != null && menu.rootNetConnectUI_DirectConnect.interactable;
                reply.hit_areas = HitAreas(field, menu.rootNetConnectUI_DirectConnect, menu.rootNetConnectUI_JoinAllowed);
            }
            if (dump) reply.dump = NetPanel.Dump();
            reply.notices = NetPanel.RecentNotices.ToArray();
            reply.status_line = NetPanel.CurrentLine;
            reply.local_name = Session.LocalName;
            var json = new System.Text.StringBuilder(JsonUtility.ToJson(reply));
            json.Length--; // the closing brace
            json.Append(",\"peers\":[");
            var peers = Session.ConnectedPeers;
            for (var i = 0; i < peers.Count; i++)
            {
                var p = peers[i];
                if (i > 0) json.Append(',');
                json.Append(JsonUtility.ToJson(new PeerRow
                {
                    peer = p.Peer, role = p.Role.ToString(), name = p.Name, named = p.Named, net = p.NetVersion,
                    patch = p.Patch ?? "", platform = p.HasInfo ? Hud.NetOverlayText.PlatformName(p.Platform) : "", has_info = p.HasInfo,
                }));
            }
            json.Append("],\"user_box\":").Append(JsonUtility.ToJson(UserBoxState())).Append('}');
            return json.ToString();
        }

        // The game's pause-screen name box (Menu.remoteUserPanel): whether it is there and shown, and its texts.
        private static UserBox UserBoxState()
        {
            var box = new UserBox { local = "", remote = "", screen_rect = new float[0] };
            if (!SingletonMonoBehaviour<Menu>.InstExists) return box;
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            if (menu.remoteUserPanel == null) return box;
            box.exists = true;
            box.active = menu.remoteUserPanel.gameObject.activeSelf;
            box.in_hierarchy = menu.remoteUserPanel.gameObject.activeInHierarchy;
            box.alpha = menu.remoteUserPanel.alpha;
            box.local = menu.localUserText != null ? menu.localUserText.text ?? "" : "";
            box.remote = menu.remoteUserText != null ? menu.remoteUserText.text ?? "" : "";
            var local = UserBoxText.PixelText(0);
            var remote = UserBoxText.PixelText(1);
            box.pixel = local != null && remote != null;
            box.shown_local = local != null ? local.text : "";
            box.shown_remote = remote != null ? remote.text : "";
            box.font = local != null && local.font != null ? local.font.name : menu.localUserText != null && menu.localUserText.font != null ? menu.localUserText.font.name : "";
            box.font_size = local != null ? local.fontSize : 0;
            box.missing = local != null ? K2C.Mod.Settings.UiDump.Missing(local.font, box.shown_local + box.shown_remote) : "";
            box.game_alpha = menu.localUserText != null ? menu.localUserText.alpha : -1f;
            if (menu.remoteUserPanel.transform is RectTransform rect)
            {
                var corners = new Vector3[4];
                rect.GetWorldCorners(corners);
                var canvas = rect.GetComponentInParent<Canvas>();
                var camera = canvas != null && canvas.renderMode != RenderMode.ScreenSpaceOverlay ? canvas.worldCamera : null;
                var a = RectTransformUtility.WorldToScreenPoint(camera, corners[0]);
                var b = RectTransformUtility.WorldToScreenPoint(camera, corners[2]);
                box.screen_rect = new[] { a.x, a.y, b.x - a.x, b.y - a.y };
            }
            return box;
        }
    }
}
