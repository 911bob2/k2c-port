// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Text;
using Coatsink.Common;
using K2C.Mod.Android;
using K2C.Mod.Ui;
using UnityEngine;
using UnityEngine.UI;

namespace K2C.Mod.Net.Ui
{
    /// <summary>
    /// Online co-op in the game's own network panel (pause menu): "allow online joining" hosts a
    /// relay room and shows its code; the address field takes a join code (connect joins that
    /// room) or a ws:// / wss:// server address (connect stores it). The panel
    /// exists in every build of the game, but only the platform code that is not in this build
    /// switched its online part on; the mod does that with the menu's own SetupMultiplayerUI. A
    /// code whose room has its player already gets the offer to watch instead (OK / cancel in the
    /// game's message box). Main thread only. See docs/port/multiplayer.md, "Playing", "Watching" and
    /// "Panel texts".
    ///
    /// Texts are written for the game's menu font (no apostrophes, quotes or '%'; TextFit) and
    /// made to fit: names cut, addresses shown as a short host name, the status line wrapped to
    /// its three lines and the message box's text wrapped to a width that fits the screen.
    /// </summary>
    public static class NetPanel
    {
        private const string FieldHint = "ENTER CODE";

        /// <summary>The status line's room in lines.</summary>
        public const int StatusLines = 3;

        private static Menu _menu;
        private static Text _status;
        private static string _statusLine = "";
        private static float _statusWidth = -1f;
        private static bool _hitAreas;
        private static Vector2Int _hitScreen;
        // The client shows the code of the game it is in, in the field (as the host does).
        private static bool _joinCodeShown;
        // The panel's own disclaimer row ("play over WiFi"), whose text the game hides off phones.
        private static GameObject _disclaimerRow;
        private static GameObject _disclaimerText;
        private static bool _fieldColourKnown;
        private static Color _fieldColour = Color.white;
        /// <summary>The field's text while it does not take typing (as the greyed CONNECT label reads).</summary>
        private static readonly Color DimmedText = new Color32(150, 120, 100, 255);
        // The player who was in the host's game (Session forgets the name as the player leaves).
        private static string _peerName;

        /// <summary>The last passing notice (the game's notification popup) and how many were given.</summary>
        public static string LastNotice { get; private set; } = "";
        public static int NoticeCount { get; private set; }
        /// <summary>The last few notices, oldest first (automation: a test sees a notice that a later one replaced).</summary>
        public static readonly List<string> RecentNotices = new List<string>();
        private const int RecentNoticeCount = 12;
        private static bool _codeShown;
        private static bool _subscribed;
        private static float _nextRefresh;
        // The player acted in the panel and the session that follows is theirs: its failures
        // are shown to them. Sessions started by automation commands stay silent.
        private static bool _uiPending;
        private static bool _uiOwned;
        // A message dialog the panel opened, and the menu depth to return to when it closes.
        private static bool _dialogOpen;
        private static int _dialogDepth;
        // The open message box asks whether to watch (OK) or not (cancel).
        private static bool _offerOpen;

        private const string WatchOfferText =
            "That game has two players already. Watch it instead? You see the kingdom of the host but cannot play.";

        /// <summary>The last message shown to the player, and when (realtime).</summary>
        public static string LastMessage { get; private set; } = "";
        public static float LastMessageAt { get; private set; } = -1f;
        public static int MessageCount { get; private set; }

        /// <summary>True once the panel of the current menu has been set up.</summary>
        public static bool Ready => _menu != null && SingletonMonoBehaviour<Menu>.InstExists &&
                                    ReferenceEquals(SingletonMonoBehaviour<Menu>.Inst, _menu);

        public static Menu CurrentMenu => Ready ? _menu : null;

        /// <summary>The status line the panel shows under the address field, before it is wrapped to the box.</summary>
        public static string StatusText => _status != null ? _statusLine : "";

        /// <summary>The status line as drawn (wrapped, cut to <see cref="StatusLines"/> lines).</summary>
        public static string StatusShown => _status != null ? _status.text : "";

        // ---- per frame ---------------------------------------------------------------------------

        internal static void Tick()
        {
            if (!_subscribed)
            {
                _subscribed = true;
                Session.StateChanged += OnStateChanged;
                Session.Refused += OnRefused;
                Session.WatchOffered += OnWatchOffered;
                Session.JoinRefused += OnJoinRefused;
                Session.PeerNewsRaised += OnPeerNews;
            }
            if (!SingletonMonoBehaviour<Menu>.InstExists)
            {
                _menu = null;
                return;
            }
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            if (!ReferenceEquals(menu, _menu) && !TrySetup(menu)) return;
            if (_dialogOpen) WatchDialog(menu);
            HoldControls(menu);
            if (Time.realtimeSinceStartup < _nextRefresh) return;
            _nextRefresh = Time.realtimeSinceStartup + 0.2f;
            try
            {
                Refresh(menu);
            }
            catch (Exception error)
            {
                Trace.Once("net.panel.refresh", "net panel: refresh failed: " + error.Message);
            }
        }

        // The Steam build switched the panel's online part on from its platform code, which this
        // build does not contain. Direct connect is the mode whose controls fit the relay ("allow
        // joining" and the address field); the invite and proximity sections stay hidden. The
        // local co-op settings the call also takes are passed through unchanged, so split-screen
        // co-op behaves as before.
        private static bool TrySetup(Menu menu)
        {
            _menu = null;
            _status = null;
            _statusLine = "";
            _codeShown = false;
            _hitAreas = false;
            _joinCodeShown = false;
            _holdingBack = false;
            _disclaimerRow = null;
            _disclaimerText = null;
            if (menu.rootNetConnectUI_Root == null || menu.rootNetConnectUI_ConnectIP == null ||
                menu.rootNetConnectUI_JoinAllowed == null || menu.showNetworkingPanel == null)
                return false; // the menu has not initialised yet
            if (NetworkBigBoss.Instance == null) return false;
            if (NetworkBigBoss.UNetRouter == null)
            {
                Trace.Once("net.panel.nonet", "net panel: the game has networking switched off; panel left as it is");
                _menu = menu;
                return true;
            }
            try
            {
                var coopToggle = menu.CoopToggle;
                var coopToggleActive = coopToggle != null && coopToggle.gameObject.activeSelf;
                menu.SetupMultiplayerUI(true, NetworkingSearchMode.DirectConnect, menu.coopAllowed,
                                        menu.coopAllowedForAllMobiles, menu.coopSwapPlayers);
                if (coopToggle != null) coopToggle.gameObject.SetActive(coopToggleActive);
                PrepareField(menu.rootNetConnectUI_ConnectIP);
                _status = CreateStatusLine(menu);
                _menu = menu;
                Trace.Log("net panel: online section set up (direct connect through the relay; local co-op allowed: " +
                          menu.coopAllowed + ")");
                Refresh(menu);
                return true;
            }
            catch (Exception error)
            {
                Debug.LogWarning("[K2C] net panel: setup failed: " + error);
                _menu = menu; // do not retry every frame
                return false;
            }
        }

        // The field was made for IP addresses; codes and relay addresses need letters, ':' and '/'.
        private static void PrepareField(InputField field)
        {
            field.contentType = InputField.ContentType.Standard;
            field.lineType = InputField.LineType.SingleLine;
            field.characterValidation = InputField.CharacterValidation.None;
            field.inputType = InputField.InputType.Standard; // no autocorrect on phone keyboards
            field.keyboardType = TouchScreenKeyboardType.URL;
            field.characterLimit = 200;
            field.text = "";
            if (field.placeholder == null && field.textComponent != null)
            {
                // The field has no hint of its own: a dimmed copy of its text line.
                var copy = UnityEngine.Object.Instantiate(field.textComponent.gameObject, field.transform, false);
                copy.name = "K2C Hint";
                var hint = copy.GetComponent<Text>();
                hint.raycastTarget = false;
                var colour = hint.color;
                colour.a *= 0.5f;
                hint.color = colour;
                field.placeholder = hint;
            }
            if (field.placeholder is Text text)
            {
                // Short enough for the box, and never drawn outside it (no best fit: the size
                // stays the panel's).
                text.horizontalOverflow = HorizontalWrapMode.Wrap;
                text.verticalOverflow = VerticalWrapMode.Truncate;
                text.resizeTextForBestFit = false;
                SetLabel(text, FieldHint);
            }
            // The text and the caret off the frame (a long address touched its edges).
            Fields.InsetText(field);
            // Capitals as typed, as the panel shows codes, also in a phone's input bar
            // (addresses keep their case: TextFit.FieldCase); the text as typed is remembered
            // for Escape (OnFieldEnd).
            field.onValueChanged.AddListener(value =>
            {
                var shown = TextFit.FieldCase(value);
                if (shown != value) field.SetTextWithoutNotify(shown);
                if (field.isFocused) _typed = shown;
            });
            field.onEndEdit.AddListener(_ => OnFieldEnd(field));
            // Enter on a keyboard, OK / done on a phone's keyboard: what CONNECT does.
            field.onSubmit.AddListener(_ => OnFieldSubmit(field));
        }

        // What was typed last while the field had the keys. Escape (and a phone keyboard's cancel
        // or back key) makes Unity's field put back the text it had before editing began,
        // throwing the typing away; the panel keeps it: Escape only leaves the field (a second
        // Escape closes the panel, HoldBack).
        private static string _typed = "";

        private static void OnFieldEnd(InputField field)
        {
            if (field == null || !field.wasCanceled || field.readOnly || _codeShown || _joinCodeShown) return;
            if (field.text != _typed) field.text = _typed;
            Trace.Log("net panel: the field was left with Escape; its text is kept");
        }

        private static void OnFieldSubmit(InputField field)
        {
            var menu = CurrentMenu;
            if (menu == null || field == null || field.readOnly || string.IsNullOrWhiteSpace(field.text)) return;
            var connect = menu.rootNetConnectUI_DirectConnect;
            if (connect == null || !connect.IsActive() || !connect.IsInteractable()) return;
            if (menu.networkingPanel == null || !menu.networkingPanel.gameObject.activeInHierarchy) return;
            Trace.Log("net panel: submitted from the field (Enter or the keyboard's OK): as CONNECT");
            connect.onClick.Invoke();
        }

        // While the field has the keys the menu takes no "back": Escape there leaves the field
        // (keeping the text, OnFieldEnd) and does not also close the panel, as it did. Given back
        // a frame after the field lost the keys, so the Escape that left it is spent; the next
        // Escape closes the panel as before. The menu's private flag, as the debug console's.
        private static bool _holdingBack;
        private static bool _backWasOn;
        private static int _backReleaseFrame;

        private static void HoldBack(Menu menu, InputField field)
        {
            var focused = field != null && field.isFocused;
            if (focused)
            {
                if (!_holdingBack)
                {
                    _holdingBack = true;
                    _backWasOn = menu._interactable;
                    _typed = field.text; // editing begins with what the field shows
                }
                menu._interactable = false;
                _backReleaseFrame = Time.frameCount + 1;
                // A pad's cancel (the field takes no pad buttons, and a pad could not leave it):
                // leaves the field as Escape does, the text kept.
                if (CancelPressed(menu) && !EscapeDown())
                {
                    field.DeactivateInputField();
                    Trace.Log("net panel: the field was left with the cancel button; its text is kept");
                }
                return;
            }
            if (!_holdingBack || Time.frameCount <= _backReleaseFrame) return;
            _holdingBack = false;
            if (_backWasOn && Menu.IsMenuShown) menu._interactable = true;
        }

        private static bool CancelPressed(Menu menu)
        {
            try
            {
                return menu._controllingRewired != null && menu._controllingRewired.GetButtonDown(5);
            }
            catch (Exception)
            {
                return false;
            }
        }

        private static bool EscapeDown()
        {
            try
            {
                return Input.GetKeyDown(KeyCode.Escape);
            }
            catch (Exception)
            {
                return false;
            }
        }

        // ---- the controls --------------------------------------------------------------------------

        // CONNECT does nothing while a session runs (hosting, playing, watching) and the field
        // takes nothing then (it shows the code while hosting): both are switched off, which the
        // game draws greyed, as it does under split-screen co-op. The game sets them on its own
        // events (Menu.UpdateMenuStatus); this keeps them in step every frame, with the game's
        // own rule for the rest.
        private static void HoldControls(Menu menu)
        {
            var field = menu.rootNetConnectUI_ConnectIP;
            var connect = menu.rootNetConnectUI_DirectConnect;
            if (field == null || connect == null || NetworkBigBoss.UNetRouter == null) return;
            var games = !NetworkBigBoss.IsPiaActive && !Managers.COOP_ENABLED;
            var busy = Session.Busy;
            var connectOn = games && !busy;
            if (connect.interactable != connectOn) connect.interactable = connectOn;
            var fieldOn = games && (!busy || _codeShown);
            if (field.interactable != fieldOn)
            {
                if (!fieldOn) field.DeactivateInputField();
                field.interactable = fieldOn;
                // The field's frame has no disabled look of its own: its text goes the dimmed
                // brown-grey of the greyed CONNECT label, so it reads as not for typing.
                var text = field.textComponent;
                if (text != null)
                {
                    if (!_fieldColourKnown)
                    {
                        _fieldColour = text.color;
                        _fieldColourKnown = true;
                    }
                    text.color = fieldOn ? _fieldColour : DimmedText;
                }
            }
            HoldBack(menu, field);
            // Sized again when the screen changes (a browser window, full screen, a phone turned):
            // the area is measured in screen pixels.
            var screen = new Vector2Int(Screen.width, Screen.height);
            if (_hitAreas && screen != _hitScreen && menu.networkingPanel != null && menu.networkingPanel.gameObject.activeInHierarchy)
                _hitAreas = false;
            if (!_hitAreas && menu.networkingPanel != null && menu.networkingPanel.gameObject.activeInHierarchy &&
                ((RectTransform)field.transform).rect.height > 1f)
            {
                _hitAreas = true;
                _hitScreen = screen;
                TouchTargets.Enlarge(field);
                TouchTargets.Enlarge(connect);
                TouchTargets.Enlarge(menu.rootNetConnectUI_JoinAllowed);
            }
        }

        // A row of text right under the address field, for the join code, the session state and
        // the last message. It is a copy of the panel's own disclaimer row (a layout row with the
        // game's small menu font), so the panel's layout places it.
        private static Text CreateStatusLine(Menu menu)
        {
            var row = menu.rootNetConnectUI_Direct;
            if (row == null || row.parent == null) return null;
            var template = FindTemplateRow(row.parent);
            GameObject copy;
            Text text;
            if (template != null)
            {
                _disclaimerRow = template.gameObject;
                var own = template.GetComponentInChildren<Text>(true);
                _disclaimerText = own != null && own.transform != template ? own.gameObject : null;
                // Copied under an inactive holder so that none of the copy's own scripts start.
                var holder = new GameObject("K2C holder");
                holder.SetActive(false);
                holder.transform.SetParent(row.parent, false);
                copy = UnityEngine.Object.Instantiate(template.gameObject, holder.transform, false);
                foreach (var behaviour in copy.GetComponentsInChildren<MonoBehaviour>(true))
                    if (!(behaviour is Text) && !(behaviour is LayoutElement) && !(behaviour is LayoutGroup))
                        UnityEngine.Object.DestroyImmediate(behaviour);
                copy.transform.SetParent(row.parent, false);
                UnityEngine.Object.Destroy(holder);
                text = copy.GetComponentInChildren<Text>(true);
            }
            else
            {
                // No text row to copy: a new row with a copy of the connect button's label.
                var label = menu.rootNetConnectUI_DirectConnect.GetComponentInChildren<Text>(true);
                if (label == null) return null;
                copy = new GameObject("row", typeof(RectTransform), typeof(LayoutElement));
                copy.transform.SetParent(row.parent, false);
                text = UnityEngine.Object.Instantiate(label.gameObject, copy.transform, false).GetComponent<Text>();
                var rect = (RectTransform)text.transform;
                rect.anchorMin = Vector2.zero;
                rect.anchorMax = Vector2.one;
                rect.offsetMin = rect.offsetMax = Vector2.zero;
            }
            copy.name = "K2C Relay Status";
            copy.transform.SetSiblingIndex(row.GetSiblingIndex() + 1);
            // Only text and layout stay active: no per-platform hiding, no localisation refresh.
            foreach (var behaviour in copy.GetComponentsInChildren<MonoBehaviour>(true))
                if (!(behaviour is Text) && !(behaviour is LayoutElement) && !(behaviour is LayoutGroup)) behaviour.enabled = false;
            foreach (var child in copy.GetComponentsInChildren<Transform>(true)) child.gameObject.SetActive(true);
            text.raycastTarget = false;
            // The lines are wrapped and cut to the box here (Refresh); the box's own wrapping and
            // truncation only guard against a line the measure got wrong.
            text.horizontalOverflow = HorizontalWrapMode.Wrap;
            text.verticalOverflow = VerticalWrapMode.Truncate;
            text.resizeTextForBestFit = false;
            text.alignment = TextAnchor.MiddleCenter;
            text.text = "";
            var layout = copy.GetComponent<LayoutElement>() ?? copy.AddComponent<LayoutElement>();
            layout.ignoreLayout = false;
            var settings = text.GetGenerationSettings(new Vector2(1000f, 0f));
            settings.scaleFactor = 1f;
            var lines = text.cachedTextGeneratorForLayout.GetPreferredHeight("A\nA\nA", settings);
            layout.minHeight = layout.preferredHeight = Mathf.Ceil(Mathf.Max(lines, Mathf.Max(8f, text.fontSize * 1.25f) * StatusLines));
            var textRect = (RectTransform)text.transform;
            if (textRect != copy.transform)
            {
                textRect.anchorMin = Vector2.zero;
                textRect.anchorMax = Vector2.one;
                textRect.offsetMin = textRect.offsetMax = Vector2.zero;
            }
            copy.SetActive(true);
            return text;
        }

        // A row of the panel's layout that holds nothing but one text; of those the widest (the
        // disclaimer, a full-width wrapping line, rather than a section title).
        private static Transform FindTemplateRow(Transform rows)
        {
            Transform best = null;
            var bestWidth = -1f;
            foreach (Transform row in rows)
            {
                if (row.GetComponent<LayoutElement>() == null) continue;
                if (row.GetComponentInChildren<Selectable>(true) != null) continue;
                var texts = row.GetComponentsInChildren<Text>(true);
                if (texts.Length != 1 || texts[0].transform == row || texts[0].transform.parent != row) continue;
                var width = ((RectTransform)texts[0].transform).rect.width;
                if (width > bestWidth)
                {
                    best = row;
                    bestWidth = width;
                }
            }
            return best;
        }

        private static void SetLabel(Text text, string value)
        {
            var localized = text.GetComponent<LocalizedText>();
            if (localized != null) localized.SetText(value);
            else text.text = value;
        }

        // ---- what the panel shows ------------------------------------------------------------------

        private static void Refresh(Menu menu)
        {
            if (menu.rootNetConnectUI_ConnectIP == null) return;
            var field = menu.rootNetConnectUI_ConnectIP;
            var hosting = Session.Role == SessionRole.Host && Session.Code != null &&
                          (Session.State == SessionState.Hosting || Session.State == SessionState.Connected);
            if (hosting)
            {
                // The code sits in the field itself, read-only, where the player looks.
                var code = Session.DisplayCode;
                if (field.text != code) field.text = code;
                field.readOnly = true;
                _codeShown = true;
            }
            else if (_codeShown)
            {
                field.text = "";
                field.readOnly = false;
                _codeShown = false;
            }
            // A player or watcher in another game: that game's code in the field, as the panel
            // writes codes ("K7M-P3Q"), not the letters as typed; the field is greyed then.
            var joined = !hosting && Session.Role != SessionRole.Host && Session.Code != null &&
                         (Session.State == SessionState.Joining || Session.State == SessionState.Waiting ||
                          Session.State == SessionState.Connected);
            if (joined)
            {
                var code = Session.DisplayCode ?? "";
                if (code.Length > 0 && field.text != code) field.SetTextWithoutNotify(code);
                _joinCodeShown = code.Length > 0;
            }
            else if (_joinCodeShown)
            {
                field.SetTextWithoutNotify("");
                _joinCodeShown = false;
            }
            // The disclaimer row ("play over WiFi") keeps its height when the game hides its text
            // (off phones): an empty gap above the field. The row goes with its text.
            if (_disclaimerRow != null && _disclaimerText != null && _disclaimerRow.activeSelf != _disclaimerText.activeSelf)
                _disclaimerRow.SetActive(_disclaimerText.activeSelf);
            if (Session.Role == SessionRole.Host && Session.State == SessionState.Connected && !string.IsNullOrEmpty(Session.RemoteName))
                _peerName = Session.RemoteName;
            if (_status == null) return;
            var line = StatusLine();
            var width = _status.rectTransform.rect.width;
            if (line == _statusLine && Mathf.Abs(width - _statusWidth) < 0.5f) return;
            _statusLine = line;
            _statusWidth = width;
            var shown = FitLines(_status, line, StatusLines);
            if (_status.text != shown) _status.text = shown;
        }

        /// <summary>
        /// <paramref name="value"/> wrapped at blanks to the width of <paramref name="box"/> and
        /// cut to <paramref name="lines"/> lines, the last one ending in "..." when text was left
        /// out, measured with the box's own font and size.
        /// </summary>
        internal static string FitLines(Text box, string value, int lines)
        {
            var width = box.rectTransform.rect.width;
            if (width < 1f || string.IsNullOrEmpty(value)) return value ?? "";
            var measure = Measure(box);
            var wrapped = TextFit.Wrap(value, width, measure);
            if (wrapped.Count <= lines) return string.Join("\n", wrapped.ToArray());
            var kept = wrapped.GetRange(0, lines);
            var last = kept[lines - 1];
            while (last.Length > 0 && measure(last + TextFit.Ellipsis) > width) last = last.Substring(0, last.Length - 1);
            kept[lines - 1] = last.TrimEnd(' ', ',', '.', ':') + TextFit.Ellipsis;
            return string.Join("\n", kept.ToArray());
        }

        /// <summary>How wide a line of <paramref name="box"/>'s font and size is, in its own units.</summary>
        internal static Func<string, float> Measure(Text box)
        {
            var settings = box.GetGenerationSettings(Vector2.zero);
            settings.scaleFactor = 1f;
            settings.horizontalOverflow = HorizontalWrapMode.Overflow;
            settings.verticalOverflow = VerticalWrapMode.Overflow;
            var generator = new TextGenerator();
            return line => generator.GetPreferredWidth(line, settings);
        }

        // At most three lines in the box (StatusLines): a name is cut to 16 letters, an address
        // is its short host name, so that each line fits one line of the box.
        private static string StatusLine()
        {
            if (Session.WatchOfferPending) return "GAME " + Session.DisplayCode + " HAS TWO PLAYERS. WATCH IT?";
            switch (Session.State)
            {
                case SessionState.Connecting:
                    return Session.Role == SessionRole.Host
                        ? "OPENING A GAME ON THE SERVER..."
                        : "LOOKING FOR GAME " + RelayProtocol.DisplayCode(Session.Code ?? "") + "...";
                case SessionState.Hosting:
                    // The code itself is in the field right above (shown once).
                    return "GIVE THE OTHER PLAYER THE CODE ABOVE\nWAITING FOR THEM TO JOIN";
                case SessionState.Joining:
                    return Session.Role == SessionRole.Watcher
                        ? "JOINING GAME " + Session.DisplayCode + " TO WATCH..."
                        : "JOINING GAME " + Session.DisplayCode + "...";
                case SessionState.Waiting:
                    return "WATCHING GAME " + Session.DisplayCode + "\nWAITING FOR ITS SECOND PLAYER";
                case SessionState.Connected:
                    // Every peer with its role (docs/port/player-names.md): the host lists its
                    // player and watchers, a joiner names its host.
                    if (Session.Role == SessionRole.Host)
                        return PeerName(Session.RemoteName, "PLAYER 2") + " IS PLAYING" + WatchersLine() + "\n" + PathLine();
                    return (Session.Role == SessionRole.Watcher ? "WATCHING " : "PLAYING WITH ") + HostWords() +
                           "\n" + PathLine() + DebugConsoleLine();
            }
            if (MessageCount > 0 && Time.realtimeSinceStartup - LastMessageAt < 30f) return Upper(LastMessage);
            var relay = RelaySettings.Effective;
            if (relay.Length == 0) return "NO SERVER SET: TYPE ITS ADDRESS, THEN PRESS CONNECT";
            return "SERVER: " + Upper(TextFit.ShortAddress(relay)) + KeyLine(relay);
        }

        // The server (its address without a key) that last answered "key required": the idle
        // line then says so, until the player stores an address again or a session gets through.
        private static string _keyNeededFor;

        // Under the server's name while it matters: that the server asked for a key, or did not
        // take the one in the address. The key itself is never shown.
        private static string KeyLine(string relay)
        {
            if (_keyNeededFor == null || _keyNeededFor != RelayClient.SafeUrl(relay)) return "";
            bool hasKey;
            try
            {
                hasKey = RelayProtocol.KeyOf(RelayClient.ParseUrl(relay)) != null;
            }
            catch (Exception)
            {
                return "";
            }
            return hasKey
                ? "\nTHE SERVER DID NOT TAKE THIS KEY"
                : "\nTHIS SERVER NEEDS A KEY: TYPE KEY@" + Upper(TextFit.ShortAddress(relay));
        }

        // Host: the watchers on a line of their own ("BEN IS WATCHING"); one who has not said hello yet is "SOMEONE".
        private static string WatchersLine()
        {
            string first = null;
            var count = 0;
            foreach (var peer in Session.ConnectedPeers)
            {
                if (peer.Role != SessionRole.Watcher) continue;
                count++;
                if (first == null) first = peer.Named ? PeerName(peer.Name, "SOMEONE") : "SOMEONE";
            }
            if (count == 0) return "";
            return "\n" + first + (count == 1 ? " IS WATCHING" : " AND " + (count - 1) + " MORE WATCHING");
        }

        // Joiner: the host by name and role ("HOSTY, THE HOST"), or "THE HOST" for a host without a name.
        private static string HostWords()
        {
            var name = PeerName(Session.RemoteName, "");
            return name.Length == 0 ? "THE HOST" : name + ", THE HOST";
        }

        /// <summary>A player name as the panel shows it: capitals, at most 16 letters and "...".</summary>
        internal static string PlayerName(string name, string fallback) => Upper(TextFit.Name(name, fallback));

        /// <summary>
        /// The other player's name as the panel shows it: as <see cref="PlayerName"/>, but a player
        /// who set no name (the port's stand-in "Player") gets <paramref name="fallback"/>.
        /// </summary>
        internal static string PeerName(string name, string fallback) => Upper(TextFit.PeerName(name, fallback));

        // The path to the game's peer in use (docs/port/multiplayer.md, "Direct path"), held steady by
        // Session.ShowsDirect: a path that comes and goes reads as through the server.
        private static string PathLine() => Session.ShowsDirect ? "DIRECT CONNECTION" : "CONNECTED THROUGH THE SERVER";

        // On a joiner, what the host's debug console flags say (docs/port/debug-console.md, "Online").
        private static string DebugConsoleLine()
        {
            var marked = Cheats.CheatPolicy.CampaignMarked;
            var on = Cheats.CheatPolicy.HostAllows;
            if (!marked && !on) return "";
            return "\n" + (marked && on ? "MARKED AS CHEATED, DEBUG CONSOLE ON" : marked ? "CAMPAIGN MARKED AS CHEATED" : "DEBUG CONSOLE ON");
        }

        /// <summary>The status line as it is now (also when the panel is not shown; automation).</summary>
        public static string CurrentLine => StatusLine();

        private static string Upper(string text) => (text ?? "").ToUpperInvariant();

        // ---- the connect button ------------------------------------------------------------------

        /// <summary>Hook of Menu.OnButtonDirectConnect. Always handled here (true: the original is skipped).</summary>
        internal static bool OnConnectPressed(Menu menu)
        {
            try
            {
                HandleConnect(menu, menu.rootNetConnectUI_ConnectIP != null ? menu.rootNetConnectUI_ConnectIP.text : "");
            }
            catch (Exception error)
            {
                Debug.LogException(error);
                ShowMessage("Something went wrong: " + TextFit.Cut(error.Message, 80));
            }
            return true;
        }

        private static void HandleConnect(Menu menu, string typed)
        {
            var text = (typed ?? "").Trim();
            if (_codeShown || (Session.Role == SessionRole.Host && Session.Busy))
            {
                ShowMessage("You are hosting: give the other player your code " + (Session.DisplayCode ?? "") +
                            ". To stop, switch ALLOW ONLINE JOINING off.");
                return;
            }
            if (text.Length == 0)
            {
                ShowMessage("Type the join code from the host, or the address of a server.");
                return;
            }
            var relay = RelaySettings.ParseTyped(text);
            if (relay != null)
            {
                RelaySettings.SetPlayerChoice(relay);
                _keyNeededFor = null;
                ClearField(menu);
                var forced = ModEnv.RelayOverride;
                ShowMessage(forced.Length > 0
                    ? "Server saved: " + TextFit.ShortAddress(relay) + ". This device uses " + TextFit.ShortAddress(forced) + " for now."
                    : "Server saved: " + TextFit.ShortAddress(relay) + ".");
                return;
            }
            if (text.StartsWith("ws:", StringComparison.OrdinalIgnoreCase) ||
                text.StartsWith("wss:", StringComparison.OrdinalIgnoreCase))
            {
                ShowMessage("That server address is not valid: " + TextFit.KeepEnd(text, TextFit.AddressLength) + ".");
                return;
            }
            var code = RelayProtocol.NormalizeCode(text);
            if (!RelayProtocol.IsWellFormedCode(code))
            {
                ShowMessage(TextFit.Cut(text, TextFit.NameLength) + " is not a join code. A join code has 6 letters and digits, like K7M-P3Q.");
                return;
            }
            if (Session.Busy)
            {
                ShowMessage("Leave the current online game first.");
                return;
            }
            _uiPending = true;
            if (Session.Join(null, code, JoinIntent.PlayOrAsk)) Trace.Log("net panel: joining " + RelayProtocol.DisplayCode(code));
            // A refusal arrives through OnRefused and is shown there.
        }

        private static void ClearField(Menu menu)
        {
            if (menu.rootNetConnectUI_ConnectIP != null) menu.rootNetConnectUI_ConnectIP.text = "";
        }

        /// <summary>From the "allow joining" hook: hosting switched on by the player.</summary>
        internal static void NoteHostToggled(bool on)
        {
            if (on) _uiPending = true;
        }

        // ---- messages ------------------------------------------------------------------------------

        private static void OnStateChanged(SessionState previous, SessionState state)
        {
            _nextRefresh = 0f;
            if (Session.Role == SessionRole.Host && state == SessionState.Connected && !string.IsNullOrEmpty(Session.RemoteName))
                _peerName = Session.RemoteName;
            if (Session.Role == SessionRole.Host && previous == SessionState.Connected && state == SessionState.Hosting && _peerName != null)
            {
                // The other player's game dropped out without the relay saying it left (the
                // player's leave notice, OnPeerNews, clears _peerName); hosting goes on.
                Notify(Named(_peerName, "PLAYER 2", " LEFT"), PeerName(_peerName, "THE OTHER PLAYER") + " LEFT YOUR GAME.");
                _peerName = null;
            }
            if (Session.Role != SessionRole.Host && state == SessionState.Connected && previous != SessionState.Connected)
            {
                // A joiner in the host's world: who hosts it.
                Notify(Named(Session.RemoteName, "YOUR HOST", ""),
                       Session.Role == SessionRole.Watcher ? "HOSTS THIS GAME. YOU WATCH." : "HOSTS THIS GAME. YOU PLAY TOO.");
            }
            if (Session.Role != SessionRole.Host && previous == SessionState.Connected && state == SessionState.Failed &&
                Session.LastError == RelayProtocol.Errors.HostLeft)
                Notify(Named(Session.RemoteName, "THE HOST", " LEFT"), "THE ONLINE GAME HAS ENDED.");
            if (state == SessionState.Connecting)
            {
                _uiOwned = _uiPending;
                _uiPending = false;
                return;
            }
            if (state == SessionState.Idle)
            {
                _uiOwned = false;
                return;
            }
            // A closed server said so: remembered for the idle line (also for sessions automation
            // started); forgotten once a session on that server gets as far as a room.
            if (state == SessionState.Failed && Session.LastError == RelayProtocol.Errors.KeyRequired)
                _keyNeededFor = Session.RelayUrl;
            else if ((state == SessionState.Hosting || state == SessionState.Joining) && _keyNeededFor == Session.RelayUrl)
                _keyNeededFor = null;
            if (state != SessionState.Failed || !_uiOwned) return;
            _uiOwned = false;
            // Once a client is in the game's own join flow, the game reports the outcome itself;
            // a watcher sent home is told why.
            var watchEnd = Session.Role == SessionRole.Watcher &&
                           (Session.LastError == "player_left" || Session.LastError == "land_changed");
            if (Session.Role != SessionRole.Host && previous != SessionState.Connecting && previous != SessionState.Waiting && !watchEnd)
                return;
            ShowMessage(Describe(Session.LastError, Session.Role == SessionRole.Host));
        }

        private static void OnWatchOffered()
        {
            if (!_uiOwned) return;
            _offerOpen = false;
            if (!_dialogOpen) ShowMessage(WatchOfferText, Menu.GenericDialogueType.OkCancel);
            _offerOpen = _dialogOpen && LastMessage == WatchOfferText;
            if (_offerOpen) return;
            // No box to ask with (another one is up): stay in this game.
            Session.Leave();
            ShowMessage(Describe(RelayProtocol.Errors.RoomFull, false));
        }

        private static float _lastRefusalNotice = -100f;

        // Host: the relay turned a joiner away for its version. Said in passing, at most once in
        // ten seconds (a joiner who keeps pressing CONNECT must not fill the host's screen), and
        // only when the two tags tell who has to update.
        private static void OnJoinRefused(string code, string joinerNet, string joinerPatch)
        {
            if (code != RelayProtocol.Errors.NetMismatch) return;
            var lines = VersionTexts.Host(Session.NetTag, joinerNet);
            if (lines == null || Time.realtimeSinceStartup - _lastRefusalNotice < 10f) return;
            _lastRefusalNotice = Time.realtimeSinceStartup;
            Notify(lines[0], lines[1]);
        }

        private static void OnRefused(string error)
        {
            if (!_uiPending) return;
            _uiPending = false;
            ShowMessage(Describe(error, Session.Role == SessionRole.Host || error == "no_relay"));
        }

        /// <summary>A sentence for the player for one of the session's error identifiers.</summary>
        public static string Describe(string error, bool hosting)
        {
            var relay = RelaySettings.Effective;
            // Written for the game's menu font and the message box (docs/port/multiplayer.md, "Panel
            // texts"): "server" for the relay, no apostrophes or quotes, an address as its short
            // host name, at most about 120 letters.
            switch (error)
            {
                case "no_relay":
                    return "No server is set. Type its address into the field, then press CONNECT.";
                case RelayProtocol.Errors.RoomNotFound:
                    return "There is no game with that code. Check the code with the host.";
                case RelayProtocol.Errors.RoomFull:
                    return "That game already has two players.";
                case RelayProtocol.Errors.NetMismatch:
                    // Who has to update, when the relay told the host's version (docs/port/multiplayer.md, "Versions").
                    return VersionTexts.Joiner(Session.NetTag, Session.LastErrorHostNet, Session.LastErrorHostPatch);
                case RelayProtocol.Errors.KeyRequired:
                    return "This server needs a key. Type it in front of the address: KEY@" + TextFit.ShortAddress(relay) + ".";
                case RelayProtocol.Errors.Forbidden:
                    return "The server " + TextFit.ShortAddress(relay) + " refused the connection.";
                case RelayProtocol.Errors.RateLimited:
                    return "Too many attempts. Wait a minute, then try again.";
                case RelayProtocol.Errors.Unreachable:
                case RelayProtocol.Errors.Timeout:
                case RelayProtocol.Errors.ServerBusy:
                case RelayProtocol.Errors.ServerFull:
                    return "Could not reach the server " + TextFit.ShortAddress(relay) + ". Check the connection and the server address.";
                case RelayProtocol.Errors.UnsupportedProto:
                    // The relay speaks another relay protocol number than this build (RelayProtocol.Proto).
                    return "The server " + TextFit.ShortAddress(relay) +
                           " speaks another online protocol. Update with the K2C Port patcher or ask its owner to update it.";
                case RelayProtocol.Errors.BadUrl:
                    return "The server address is not valid: " + TextFit.ShortAddress(relay) + ".";
                case "busy":
                case "already_online":
                    return "Leave the current online game first.";
                case RelayProtocol.Errors.HostLeft:
                    return "The host left the game.";
                case "player_left":
                    return "The other player left, so there is nothing to watch any more.";
                case "land_changed":
                    return "The host sailed to another land. Join with the code again to keep watching.";
                case RelayProtocol.Errors.ConnectionLost:
                case "disconnected":
                    return hosting ? "The connection to the server was lost. Hosting has stopped." : "The connection was lost.";
                case "game_not_ready":
                    return hosting ? "Hosting is possible only while playing." : "Joining is not possible right now.";
                default:
                    return (hosting ? "Could not host the game" : "Could not join the game") + " (" + TextFit.Cut(error ?? "unknown", 24) + ").";
            }
        }

        // ---- notices -------------------------------------------------------------------------------

        // The notice's first line holds at most 20 large letters, the second 37 small ones.
        private const int NoticeLine1 = 20;

        /// <summary>
        /// A first notice line of a name and a word after it ("ANNA JOINED"): the name in capitals,
        /// cut with "..." so that the line keeps to 20 letters; a player who set no name gets
        /// <paramref name="fallback"/>.
        /// </summary>
        internal static string Named(string name, string fallback, string after)
        {
            var shown = PeerName(name, fallback);
            var room = NoticeLine1 - (after ?? "").Length;
            if (shown.Length > room)
            {
                var keep = Math.Max(1, room - TextFit.Ellipsis.Length);
                if (char.IsHighSurrogate(shown[keep - 1])) keep--;
                shown = shown.Substring(0, keep).TrimEnd() + TextFit.Ellipsis;
            }
            return shown + (after ?? "");
        }

        private static readonly Dictionary<int, float> _renameNoticeAt = new Dictionary<int, float>();

        // A peer joined, left or took a new name (Session.PeerNewsRaised). Joins and leaves are the
        // host's to tell (a joiner hears of its host at Connected and when the game ends).
        private static void OnPeerNews(PeerNews news)
        {
            _nextRefresh = 0f;
            var watcher = news.Role == SessionRole.Watcher;
            switch (news.Kind)
            {
                case PeerNewsKind.Joined:
                    if (Session.Role != SessionRole.Host) return;
                    _renameNoticeAt.Remove(news.Peer);
                    if (watcher) Notify(Named(news.Name, "A WATCHER", " JOINED"), "TO WATCH YOUR GAME.");
                    else Notify(Named(news.Name, "PLAYER 2", " JOINED"), "AS THE SECOND PLAYER.");
                    break;
                case PeerNewsKind.Left:
                    if (Session.Role != SessionRole.Host) return;
                    if (watcher)
                    {
                        Notify(Named(news.Name, "THE WATCHER", " LEFT"), "STOPPED WATCHING YOUR GAME.");
                    }
                    else
                    {
                        Notify(Named(news.Name, "PLAYER 2", " LEFT"), PeerName(news.Name, "THE OTHER PLAYER") + " LEFT YOUR GAME.");
                        _peerName = null; // told: the state change that follows says nothing more
                    }
                    break;
                case PeerNewsKind.Renamed:
                    // At most one notice per peer in 5 s: a peer that keeps renaming does not fill the screen.
                    var now = Time.realtimeSinceStartup;
                    if (_renameNoticeAt.TryGetValue(news.Peer, out var last) && now - last < 5f) return;
                    _renameNoticeAt[news.Peer] = now;
                    if (!watcher && Session.Role == SessionRole.Host) _peerName = news.Name;
                    Notify(Named(news.Name, "PLAYER", ""), "IS THE NEW NAME OF " + PeerName(news.OldName, "PLAYER") + ".");
                    break;
            }
        }

        // A passing notice in the game's own popup (the one CheatNotices uses), for news that
        // needs no answer while the player plays: two lines, at most 20 large and 37 small letters.
        private static void Notify(string line1, string line2)
        {
            LastNotice = line1 + "\n" + line2;
            NoticeCount++;
            RecentNotices.Add(LastNotice);
            if (RecentNotices.Count > RecentNoticeCount) RecentNotices.RemoveAt(0);
            Trace.Log("net panel: notice: " + line1 + " " + line2);
            try
            {
                var managers = Automation.GameView.Managers;
                var overlay = managers != null && managers.game != null ? managers.game.interfaceOverlay : null;
                if (overlay != null && overlay.notificationPopup != null && !InterfaceOverlay.DebugDisable)
                    overlay.AddNotification(line1, line2, null, allowInMenu: true);
            }
            catch (Exception error)
            {
                Trace.Once("net.panel.notice", "net panel: the game's notification popup failed: " + error.Message);
            }
        }

        /// <summary>
        /// Shows a short message with the game's own message box (the one it uses for "connection
        /// failed") and keeps it in the panel's status line for a while.
        /// </summary>
        public static void ShowMessage(string message) => ShowMessage(message, Menu.GenericDialogueType.Confirm);

        private static void ShowMessage(string message, Menu.GenericDialogueType type)
        {
            LastMessage = message ?? "";
            LastMessageAt = Time.realtimeSinceStartup;
            MessageCount++;
            Trace.Log("net panel: message: " + LastMessage);
            _nextRefresh = 0f;
            if (!SingletonMonoBehaviour<Menu>.InstExists) return;
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            try
            {
                var dialog = menu.ShowGenericDialog;
                if (type == Menu.GenericDialogueType.Confirm && _dialogOpen && dialog != null && dialog.started &&
                    !dialog.completed && !dialog.stopped && menu.genericDialogText != null)
                {
                    // A box is up already: the newer message replaces its text (restarting the
                    // routine would skip its clean-up of the menu's buttons and time scale).
                    menu.genericDialogText.text = DialogText(menu, LastMessage);
                    return;
                }
                _dialogDepth = menu.targetDepth.value;
                menu.ShowGenericDialog.Start(DialogText(menu, LastMessage), type, Menu.GenericDialogueReturn.Ok, true);
                _dialogOpen = true;
            }
            catch (Exception error)
            {
                Trace.Once("net.panel.dialog", "net panel: message box unavailable (" + error.Message + "); status line only");
            }
        }

        /// <summary>The share of the screen's width a message's lines may take.</summary>
        public const float DialogWidthShare = 0.6f;

        /// <summary>The width in the message text's own units that its lines are wrapped to (0 when unknown).</summary>
        public static float DialogWrapWidth { get; private set; }

        // The game's message box grows with its text and never wraps it, so a long sentence ran
        // off the screen: the text is broken at blanks into lines of at most 60% of the screen's
        // width, measured in the font and size the box takes (the game sets both when it opens).
        private static string DialogText(Menu menu, string message)
        {
            var text = (message ?? "").ToUpperInvariant();
            var box = menu.genericDialogText;
            if (box == null) return text;
            try
            {
                var font = box.font;
                var size = box.fontSize;
                try
                {
                    var menuFont = Language.current != null ? Language.current.menuFont : null;
                    if (menuFont != null && menuFont.font != null)
                    {
                        font = menuFont.font;
                        size = menuFont.size;
                    }
                }
                catch (Exception)
                {
                    // the box's own font then
                }
                var canvas = box.canvas != null ? box.canvas.rootCanvas : null;
                if (canvas == null || font == null) return text;
                var canvasRect = (RectTransform)canvas.transform;
                var ratio = box.transform.lossyScale.x > 0f ? canvasRect.lossyScale.x / box.transform.lossyScale.x : 1f;
                var width = canvasRect.rect.width * ratio * DialogWidthShare;
                if (width < 50f) return text;
                DialogWrapWidth = width;
                var settings = box.GetGenerationSettings(Vector2.zero);
                settings.font = font;
                settings.fontSize = size;
                settings.scaleFactor = 1f;
                settings.horizontalOverflow = HorizontalWrapMode.Overflow;
                settings.verticalOverflow = VerticalWrapMode.Overflow;
                settings.resizeTextForBestFit = false;
                var generator = new TextGenerator();
                return TextFit.WrapText(text, width, line => generator.GetPreferredWidth(line, settings));
            }
            catch (Exception error)
            {
                Trace.Once("net.panel.wrap", "net panel: message not wrapped (" + error.Message + ")");
                return text;
            }
        }

        /// <summary>The message box's text as drawn and its width on the screen in pixels (automation).</summary>
        public static string DialogShown
        {
            get
            {
                if (!SingletonMonoBehaviour<Menu>.InstExists) return "";
                var box = SingletonMonoBehaviour<Menu>.Inst.genericDialogText;
                return box != null ? box.text : "";
            }
        }

        /// <summary>Whether the panel's message box is up.</summary>
        public static bool DialogOpen => _dialogOpen;

        /// <summary>
        /// Whether the message box is waiting for its button: shown and done fading in (a press
        /// before that is lost, for a player as well).
        /// </summary>
        public static bool DialogAcceptsInput
        {
            get
            {
                if (!_dialogOpen || !SingletonMonoBehaviour<Menu>.InstExists) return false;
                var dialog = SingletonMonoBehaviour<Menu>.Inst.ShowGenericDialog;
                return dialog != null && dialog.started && !dialog.completed && !dialog.stopped &&
                       dialog is IHaglet routine && routine.directCalleeCount == 0;
            }
        }

        /// <summary>Presses the message box's OK (or cancel) button as a player would. False when it does not take input now.</summary>
        public static bool DismissMessage(bool ok = true)
        {
            if (!DialogAcceptsInput) return false;
            if (ok) SingletonMonoBehaviour<Menu>.Inst.OnGenericDialogButtonOk();
            else SingletonMonoBehaviour<Menu>.Inst.OnGenericDialogButtonCancel();
            return true;
        }

        /// <summary>Whether the open message box is the offer to watch.</summary>
        public static bool WatchOfferOpen => _offerOpen;

        /// <summary>Brings the field and the status line up to date now (automation reads them).</summary>
        public static void RefreshNow()
        {
            var menu = CurrentMenu;
            if (menu == null) return;
            if (_dialogOpen) WatchDialog(menu);
            Refresh(menu);
        }

        // The message box leaves the menu one level deeper than before; put it back so that the
        // panel's own back button keeps working.
        private static void WatchDialog(Menu menu)
        {
            var dialog = menu.ShowGenericDialog;
            if (dialog == null || (dialog.started && !dialog.completed && !dialog.stopped)) return;
            _dialogOpen = false;
            if (Menu.IsMenuShown && menu.targetDepth.value > _dialogDepth) menu.targetDepth.value = _dialogDepth;
            if (!_offerOpen) return;
            _offerOpen = false;
            var watch = dialog.completed && dialog.popReturnValue == Menu.GenericDialogueReturn.Ok;
            Trace.Log("net panel: the player " + (watch ? "watches" : "does not watch"));
            if (!watch || !Session.AcceptWatch()) Session.Leave();
        }

        // ---- inspection (automation) ---------------------------------------------------------------

        /// <summary>The panel's objects with their state, one line each (automation "net_ui dump").</summary>
        public static string[] Dump()
        {
            var lines = new List<string>();
            if (!SingletonMonoBehaviour<Menu>.InstExists)
            {
                lines.Add("no menu");
                return lines.ToArray();
            }
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            lines.Add("menu shown=" + Menu.IsMenuShown + " depth=" + menu.targetDepth.value + " coopAllowed=" + menu.coopAllowed +
                      " multiplayerButton=" + (menu.multiplayerButton != null && menu.multiplayerButton.gameObject.activeInHierarchy) +
                      " modes=" + (NetworkBigBoss.Instance != null ? NetworkBigBoss.Instance.enabledModes.ToString() : "?") +
                      " mainPanel started=" + menu.ShowMainPanel.started + " completed=" + menu.ShowMainPanel.completed +
                      " netPanel started=" + menu.showNetworkingPanel.started + " completed=" + menu.showNetworkingPanel.completed +
                      " login=" + (SingletonMonoBehaviour<LoginScreens>.InstExists && SingletonMonoBehaviour<LoginScreens>.Inst.gameObject.activeInHierarchy) +
                      " cloudSaves=" + menu.cloudSavesEnabled + " mainMenuActive=" + (menu.mainMenu != null && menu.mainMenu.activeInHierarchy));
            Inspect("netPanel routine", menu.showNetworkingPanel as IHaglet, lines);
            if (menu.networkingPanel != null) Walk(menu.networkingPanel.transform, "", lines, 0);
            return lines.ToArray();
        }

        // Where a game routine waits (the haglet's own inspection: state, line, wait clauses).
        private static void Inspect(string label, IHaglet haglet, List<string> lines)
        {
            if (haglet == null)
            {
                lines.Add(label + ": none");
                return;
            }
            try
            {
                var info = haglet.Inspect();
                var line = new StringBuilder(label).Append(": state=").Append(info.state).Append(" line=").Append(info.lineNumber)
                    .Append(" pc=").Append(info.pc).Append(" callees=").Append(haglet.directCalleeCount)
                    .Append(" stack=").Append(haglet.GetNameStack());
                if (info.clauses != null)
                    foreach (var clause in info.clauses)
                        line.Append(" | ").Append(clause.str).Append(" @").Append(clause.fileName).Append(':').Append(clause.lineNumber);
                lines.Add(line.ToString());
            }
            catch (Exception error)
            {
                lines.Add(label + ": inspection failed: " + error.GetType().Name + " " + error.Message);
            }
        }

        private static void Walk(Transform transform, string path, List<string> lines, int depth)
        {
            if (lines.Count > 400 || depth > 12) return;
            var name = path.Length == 0 ? transform.name : path + "/" + transform.name;
            var line = new StringBuilder(name).Append(transform.gameObject.activeSelf ? " [on]" : " [off]");
            if (transform is RectTransform rect)
                line.Append(" pos=").Append(rect.anchoredPosition.ToString("0")).Append(" size=").Append(rect.rect.size.ToString("0"));
            foreach (var component in transform.GetComponents<Component>())
            {
                if (component == null || component is Transform) continue;
                line.Append(' ').Append(component.GetType().Name);
                if (component is Text text)
                    line.Append("=\"").Append(text.text.Replace("\n", "\\n")).Append('"').Append(K2C.Mod.Settings.UiDump.Fit(text));
                if (component is InputField input) line.Append("{text=\"").Append(input.text).Append("\" ro=").Append(input.readOnly).Append('}');
                if (component is Toggle toggle)
                    line.Append("{on=").Append(toggle.isOn).Append(" interactable=").Append(toggle.interactable)
                        .Append(" calls=").Append(Listeners(toggle.onValueChanged)).Append('}');
                if (component is Button button)
                    line.Append("{interactable=").Append(button.interactable).Append(" calls=").Append(Listeners(button.onClick)).Append('}');
            }
            lines.Add(line.ToString());
            foreach (Transform child in transform) Walk(child, name, lines, depth + 1);
        }

        private static string Listeners(UnityEngine.Events.UnityEventBase unityEvent)
        {
            var names = new List<string>();
            for (var n = 0; n < unityEvent.GetPersistentEventCount(); n++)
            {
                var target = unityEvent.GetPersistentTarget(n);
                names.Add((target != null ? target.GetType().Name : "null") + "." + unityEvent.GetPersistentMethodName(n));
            }
            return "[" + string.Join(",", names.ToArray()) + "]";
        }
    }
}
