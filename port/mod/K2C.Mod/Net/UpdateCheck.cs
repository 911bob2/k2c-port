// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;
using Coatsink.Common;
using K2C.Mod.Settings;
using UnityEngine;
using UnityEngine.Networking;
using AutomationExtensions = K2C.Mod.Automation.Extensions;

namespace K2C.Mod.Net
{
    /// <summary>
    /// The patch notice (docs/patchers/patcher-versions.md, "The version check"; docs/port/patch-notice.md).
    ///
    /// At start, at most once in 24 hours, the game asks the release file whether a newer patch
    /// exists for its game version: first at the address the build names
    /// (<see cref="ModEnv.ReleaseUrl"/>), then at <c>/release.json</c> on the host of the server
    /// address (<see cref="UpdateRules.Addresses"/>). An ordinary GET, with the stored ETag as
    /// If-None-Match outside a browser (a browser revalidates with its own cache); nothing that
    /// identifies the player or the build is sent. A newer patch is told once per version with
    /// the game's message box (<see cref="Ui.NetPanel.ShowMessage"/>, the multiplayer panel's
    /// box) the first time the game's menu is open while no online session runs: never over
    /// play. Not at the loader screen (ProgramDirector state ShowingSplash): there the box opens
    /// the menu object itself and, when the game goes on to load the kingdom while it is up, its
    /// closing runs into the level being built (seen on the desktop rig as exceptions of the
    /// game's ghost hints); inside an open menu the box is the panel's tested path.
    /// Offline, an error or an unreadable answer is silent, and the next start asks again; an
    /// answer kept from an earlier start is used until it is a day old.
    /// The Mod page's switch "Check for patches" turns it off; off, no request is made.
    ///
    /// Display only: nothing here touches the game's state, a session or the paired hashes.
    /// </summary>
    internal static class UpdateCheck
    {
        public const string SettingKey = "net.update_check";
        public const string Label = "Check for patches";
        public const string Description = "Asks the release file once a day whether a newer patch exists. Nothing else is sent.";

        // Preferences (Isolation: PlayerPrefs, or the rig instance's own preference file).
        private const string AnsweredKey = "K2C.Update.Checked";
        private const string ETagKey = "K2C.Update.ETag";
        private const string BodyKey = "K2C.Update.Body";
        private const string ToldKey = "K2C.Update.Told";
        // A release file larger than this is used but not kept (the next check then asks for all of it).
        private const int KeepBody = 32 * 1024;
        private const int TimeoutSeconds = 15;
        // The menu open for this long before telling: it has faded in by then.
        private const float MenuSettle = 0.5f;

        private enum Phase { Waiting, Asking, Done }

        private static bool _registered;
        private static Phase _phase = Phase.Waiting;
        private static UnityWebRequest _request;
        private static string[] _addresses = new string[0];
        private static int _next;
        private static float _menuSince = -1f;
        private static string _pendingNotice;
        private static string _pendingPatch;

        // For the automation command (update_check) and the log.
        private static string _result = "not started";
        private static readonly List<string> Asked = new List<string>();
        private static readonly List<string> Answers = new List<string>();
        private static string _shownPatch;
        private static string _shownText;

        /// <summary>The page's switch; on by default.</summary>
        public static bool Enabled => ModSettings.Find(SettingKey) == null || ModSettings.GetBool(SettingKey);

        /// <summary>True in a browser: the notice's wording differs and no ETag is sent.</summary>
        private static bool InBrowser => Browser.WebPage.IsWeb || Application.platform == RuntimePlatform.WebGLPlayer;

        internal static void Register()
        {
            if (_registered) return;
            _registered = true;
            try
            {
                ModSettings.RegisterToggle(SettingKey, Label, Description, true, on =>
                {
                    if (!on) Stop("switched off");
                });
                AutomationExtensions.Register("update_check", Command);
            }
            catch (Exception error)
            {
                Debug.LogWarning("[K2C] patch notice: its Mod page entry could not be registered: " + error);
            }
        }

        // ---- per frame (SettingsRuntime) ---------------------------------------------------------

        internal static void Tick()
        {
            if (!_registered) return;
            var atMenu = AtMenu();
            if (!atMenu) _menuSince = -1f;
            else if (_menuSince < 0f) _menuSince = Time.realtimeSinceStartup;
            var settled = atMenu && Time.realtimeSinceStartup - _menuSince >= MenuSettle;
            switch (_phase)
            {
                case Phase.Waiting:
                    Begin();
                    break;
                case Phase.Asking:
                    Poll();
                    break;
                case Phase.Done:
                    if (_pendingNotice != null && settled) Tell();
                    break;
            }
        }

        private static bool InSession() =>
            Session.State != SessionState.Idle && Session.State != SessionState.Failed;

        // The game's own menu is open in a campaign that runs on this device alone.
        private static bool AtMenu()
        {
            try
            {
                return !InSession() && ProgramDirector.state == ProgramDirector.State.RunningGame &&
                       SingletonMonoBehaviour<Menu>.InstExists && Menu.IsMenuShown && Ui.NetPanel.Ready;
            }
            catch (Exception)
            {
                return false;
            }
        }

        // ---- asking ------------------------------------------------------------------------------

        private static void Begin()
        {
            _phase = Phase.Done;
            if (!Enabled)
            {
                Finish("off (Mod page)");
                return;
            }
            // Test instances (the rig, a browser test page) ask only when a test names the address
            // (K2C_RELEASE_URL), so the other suites see no request of their own.
            if (ModEnv.AutomationOn && string.IsNullOrEmpty(ModEnv.Get(ModEnv.ReleaseVariable, null)))
            {
                Finish("off in a test instance without " + ModEnv.ReleaseVariable);
                return;
            }
            var now = Now();
            if (!UpdateRules.Due(now, Isolation.Prefs_GetString(AnsweredKey)))
            {
                Finish("answered less than a day ago; the kept answer is used");
                Decide(Isolation.Prefs_GetString(BodyKey));
                return;
            }
            _addresses = UpdateRules.Addresses(ModEnv.ReleaseUrl, Session.DefaultRelayUrl);
            _next = 0;
            if (_addresses.Length == 0)
            {
                Finish("no address to ask");
                return;
            }
            Send();
        }

        private static void Send()
        {
            var address = _addresses[_next++];
            Asked.Add(address);
            try
            {
                _request = UnityWebRequest.Get(address);
                _request.timeout = TimeoutSeconds;
                _request.redirectLimit = 3;
                var etag = Isolation.Prefs_GetString(ETagKey);
                if (!InBrowser && etag.Length > 0 && Isolation.Prefs_GetString(BodyKey).Length > 0)
                    _request.SetRequestHeader("If-None-Match", etag);
                _request.SendWebRequest();
                _phase = Phase.Asking;
                _result = "asking";
                Trace.Log("patch notice: asking " + address);
            }
            catch (Exception error)
            {
                Dispose();
                Answers.Add("could not ask: " + error.Message);
                NextOrGiveUp();
            }
        }

        private static void Poll()
        {
            if (_request == null || !_request.isDone) return;
            var code = _request.responseCode;
            string body = null;
            var ok = false;
            string why;
            if (!string.IsNullOrEmpty(_request.error) && code != 304)
            {
                why = "no answer (" + _request.error + ")";
            }
            else if (code == 304)
            {
                body = Isolation.Prefs_GetString(BodyKey);
                ok = ReleaseEntry.Readable(body);
                why = ok ? "unchanged (304)" : "304 without a kept answer";
            }
            else if (code == 200)
            {
                body = _request.downloadHandler != null ? _request.downloadHandler.text : null;
                ok = ReleaseEntry.Readable(body);
                why = ok ? "answered (200)" : "200 but not a release file";
            }
            else
            {
                why = "HTTP " + code.ToString(CultureInfo.InvariantCulture);
            }
            var etag = ok && code == 200 ? _request.GetResponseHeader("ETag") : null;
            Dispose();
            Answers.Add(why);
            Trace.Log("patch notice: " + why);
            if (!ok)
            {
                NextOrGiveUp();
                return;
            }
            Isolation.Prefs_SetString(AnsweredKey, Now().ToString(CultureInfo.InvariantCulture));
            if (code == 200)
            {
                var keep = body.Length <= KeepBody;
                Isolation.Prefs_SetString(BodyKey, keep ? body : "");
                Isolation.Prefs_SetString(ETagKey, keep && !string.IsNullOrEmpty(etag) && etag.Length <= 200 ? etag : "");
            }
            Isolation.Prefs_Save();
            _phase = Phase.Done;
            Finish(why);
            Decide(body);
        }

        private static void NextOrGiveUp()
        {
            if (_next < _addresses.Length)
            {
                Send();
                return;
            }
            _phase = Phase.Done;
            Finish("no usable answer; silent until the next start");
        }

        private static void Decide(string body)
        {
            var patch = UpdateRules.ToShow(body, ModEnv.GameVersion, ModEnv.ModVersion, Isolation.Prefs_GetString(ToldKey));
            if (patch == null) return;
            _pendingPatch = patch;
            _pendingNotice = VersionTexts.PatchAvailable(patch, InBrowser);
        }

        // ---- telling -----------------------------------------------------------------------------

        private static void Tell()
        {
            if (!Enabled)
            {
                _pendingNotice = _pendingPatch = null;
                return;
            }
            // Not over another message (a refused join, the watch offer): a later frame with the menu open.
            if (Ui.NetPanel.DialogOpen) return;
            var text = _pendingNotice;
            var patch = _pendingPatch;
            _pendingNotice = _pendingPatch = null;
            // Told once per version: kept before the box is up, so a crash cannot repeat it forever.
            Isolation.Prefs_SetString(ToldKey, patch);
            Isolation.Prefs_Save();
            _shownPatch = patch;
            _shownText = text;
            Trace.Log("patch notice: telling the player about patch " + patch);
            Ui.NetPanel.ShowMessage(text);
        }

        // ---- helpers -----------------------------------------------------------------------------

        private static void Stop(string why)
        {
            if (_request != null) _request.Abort();
            Dispose();
            _pendingNotice = _pendingPatch = null;
            if (_phase != Phase.Done)
            {
                _phase = Phase.Done;
                Finish(why);
            }
        }

        private static void Finish(string result)
        {
            _result = result;
            Trace.Log("patch notice: " + result);
        }

        private static void Dispose()
        {
            if (_request == null) return;
            try
            {
                _request.Dispose();
            }
            catch (Exception)
            {
                // already gone
            }
            _request = null;
        }

        private static long Now() => (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;

        // ---- automation: update_check ------------------------------------------------------------

#pragma warning disable 0649 // filled by JsonUtility
        [Serializable]
        private sealed class Request
        {
            public string action;
        }
#pragma warning restore 0649

        private static bool Command(string line, Action<string, string> reply)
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
            if (action != "state")
            {
                reply(null, "unknown action '" + action + "' (state)");
                return true;
            }
            var json = new StringBuilder("{");
            json.Append("\"enabled\":").Append(Enabled ? "true" : "false");
            json.Append(",\"phase\":").Append(Q(_phase.ToString()));
            json.Append(",\"result\":").Append(Q(_result));
            json.Append(",\"asked\":").Append(List(Asked));
            json.Append(",\"answers\":").Append(List(Answers));
            json.Append(",\"shown_patch\":").Append(Q(_shownPatch));
            json.Append(",\"shown_text\":").Append(Q(_shownText));
            json.Append(",\"pending\":").Append(Q(_pendingNotice));
            json.Append(",\"told\":").Append(Q(Isolation.Prefs_GetString(ToldKey)));
            json.Append(",\"answered_at\":").Append(Q(Isolation.Prefs_GetString(AnsweredKey)));
            json.Append(",\"etag\":").Append(Q(Isolation.Prefs_GetString(ETagKey)));
            json.Append(",\"at_menu\":").Append(AtMenu() ? "true" : "false");
            json.Append(",\"game_patch\":").Append(Q(ModEnv.GamePatch));
            json.Append(",\"protocol\":").Append(Session.NetVersion.ToString(CultureInfo.InvariantCulture));
            json.Append(",\"release_url\":").Append(Q(ModEnv.ReleaseUrl));
            json.Append(",\"message_shown\":").Append(Q(Ui.NetPanel.LastMessage));
            json.Append(",\"dialog_open\":").Append(Ui.NetPanel.DialogOpen ? "true" : "false");
            json.Append('}');
            reply(json.ToString(), null);
            return true;
        }

        private static string Q(string value) => value == null ? "null" : AutomationExtensions.Quote(value);

        private static string List(List<string> values)
        {
            var parts = new List<string>();
            foreach (var value in values) parts.Add(Q(value));
            return "[" + string.Join(",", parts.ToArray()) + "]";
        }
    }
}
