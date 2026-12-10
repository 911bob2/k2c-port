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
using K2C.Mod.Hud;
using Coatsink.Common;
using UnityEngine;
using UnityEngine.EventSystems;
using AutomationExtensions = K2C.Mod.Automation.Extensions;

namespace K2C.Mod.Settings
{
    /// <summary>
    /// Automation commands of the settings, the HUD numbers and the zoom (see docs/port/mod-settings.md):
    /// mod_settings (list, get, set, reset), mod_hud (what the HUD shows next to the game's own
    /// values), mod_zoom (the scale and the cameras' sizes) and mod_ui (the Mod page: state, dump,
    /// fit, open, press, type, move, scroll, back).
    /// </summary>
    internal static class SettingsCommands
    {
#pragma warning disable 0649 // filled by JsonUtility
        [Serializable]
        private sealed class Request
        {
            public string action;
            public string key;
            public string value;
            public float wait = float.NaN;
            // test_live only ("1"/"0"; absent: unchanged)
            public string refuse;
            public string visible;
            public string outside;
            public string refresh;
            // mod_hud layout only
            public string pouch;
            public string text;
            public string gap;
            public string view;
        }
#pragma warning restore 0649

        public static void Install()
        {
            AutomationExtensions.Register("mod_settings", Settings);
            AutomationExtensions.Register("mod_hud", Hud);
            AutomationExtensions.Register("mod_zoom", Zoom);
            AutomationExtensions.Register("mod_ui", Ui);
        }

        private static Request Parse(string line, Action<string, string> reply)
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

        // ---- mod_settings ------------------------------------------------------------------------

        private static bool Settings(string line, Action<string, string> reply)
        {
            var request = Parse(line, reply);
            if (request == null) return true;
            var action = string.IsNullOrEmpty(request.action) ? "list" : request.action;
            switch (action)
            {
                case "list":
                    reply(ListFields(), null);
                    return true;
                case "get":
                {
                    if (string.IsNullOrEmpty(request.key)) { reply(null, "get needs a key"); return true; }
                    reply("{" + EntryFields(request.key) + "}", null);
                    return true;
                }
                case "set":
                {
                    if (string.IsNullOrEmpty(request.key) || request.value == null) { reply(null, "set needs a key and a value"); return true; }
                    var target = ModSettings.Find(request.key);
                    if (target != null && target.Kind == ModSettings.EntryKind.Text)
                    {
                        // A text entry takes the value as text (cleaned as the page's field does).
                        ModSettings.SetText(request.key, request.value);
                        reply("{" + EntryFields(request.key) + "}", null);
                        return true;
                    }
                    if (!TryValue(request.key, request.value, out var value)) { reply(null, "bad value '" + request.value + "' for " + request.key); return true; }
                    ModSettings.SetInt(request.key, value);
                    reply("{" + EntryFields(request.key) + "}", null);
                    return true;
                }
                case "reset":
                {
                    if (string.IsNullOrEmpty(request.key)) { reply(null, "reset needs a key"); return true; }
                    ModSettings.Reset(request.key);
                    reply("{" + EntryFields(request.key) + "}", null);
                    return true;
                }
                case "test_live":
                    TestLive(request, reply);
                    return true;
                default:
                    reply(null, "unknown action '" + action + "' (list, get, set, reset, test_live)");
                    return true;
            }
        }

        // ---- a live toggle for tests (automation only) ---------------------------------------------

        public const string TestLiveKey = "test.live";
        private static bool _testValue;
        private static bool _testRefuse;
        private static bool _testVisible = true;
        private static bool _testRegistered;

        // Registers "test.live", a live toggle backed by a static bool, on first use; then
        // "refuse" makes its set() refuse every change, "visible" shows or hides it, "outside" changes
        // the value as its owner would (without set()), and "refresh" calls ModSettings.Refresh.
        // Answers one frame later, with the entry and what the page shows.
        private static void TestLive(Request request, Action<string, string> reply)
        {
            if (!_testRegistered)
            {
                _testRegistered = true;
                ModSettings.RegisterLiveToggle(TestLiveKey, "Test live", "A live toggle for tests (automation only).",
                    () => _testValue, on => { if (!_testRefuse) _testValue = on; }, () => _testVisible);
            }
            if (request.refuse != null) _testRefuse = request.refuse == "1";
            if (request.visible != null) _testVisible = request.visible == "1";
            if (request.outside != null) _testValue = request.outside == "1";
            if (request.refresh == "1") ModSettings.Refresh(TestLiveKey);
            var frames = 0;
            SettingsRuntime.AddPending(() =>
            {
                if (++frames < 2) return false;
                reply("{" + EntryFields(TestLiveKey) + ",\"refuse\":" + B(_testRefuse) + ",\"backing\":" + B(_testValue) +
                      ",\"ui\":" + UiFields() + "}", null);
                return true;
            });
        }

        // "true"/"false"/"on"/"off", a number, or the text of one of a choice's options.
        private static bool TryValue(string key, string text, out int value)
        {
            value = 0;
            var trimmed = text.Trim();
            switch (trimmed.ToLowerInvariant())
            {
                case "true": case "on": value = 1; return true;
                case "false": case "off": value = 0; return true;
            }
            if (int.TryParse(trimmed, NumberStyles.Integer, CultureInfo.InvariantCulture, out value)) return true;
            var entry = ModSettings.Find(key);
            if (entry == null) return false;
            value = Array.FindIndex(entry.Options, option => string.Equals(option, trimmed, StringComparison.OrdinalIgnoreCase));
            return value >= 0;
        }

        private static string ListFields()
        {
            var text = new StringBuilder("{\"entries\":[");
            var first = true;
            foreach (var entry in ModSettings.Entries)
            {
                if (!first) text.Append(',');
                first = false;
                text.Append('{').Append(EntryFields(entry.Key)).Append('}');
            }
            return text.Append("],\"prefix\":").Append(Q(ModSettings.PreferencePrefix)).Append('}').ToString();
        }

        private static string EntryFields(string key)
        {
            var entry = ModSettings.Find(key);
            var text = new StringBuilder("\"key\":").Append(Q(key)).Append(",\"registered\":").Append(B(entry != null))
                .Append(",\"value\":").Append(ModSettings.GetInt(key)).Append(",\"bool\":").Append(B(ModSettings.GetBool(key)))
                .Append(",\"stored\":").Append(B(Isolation.Prefs_HasKey(ModSettings.PreferencePrefix + key)));
            if (entry == null) return text.ToString();
            text.Append(",\"kind\":").Append(Q(ModPage.KindName(entry.Kind)))
                .Append(",\"label\":").Append(Q(entry.Label)).Append(",\"description\":").Append(Q(entry.Description))
                .Append(",\"default\":").Append(entry.Default).Append(",\"visible\":").Append(B(entry.Visible))
                .Append(",\"value_text\":").Append(Q(entry.ValueText));
            if (entry.Kind == ModSettings.EntryKind.Text)
                text.Append(",\"text\":").Append(Q(ModSettings.GetText(key))).Append(",\"max_length\":").Append(entry.MaxLength)
                    .Append(",\"hint\":").Append(Q(entry.Hint));
            text.Append(",\"options\":[");
            for (var n = 0; n < entry.Options.Length; n++) text.Append(n > 0 ? "," : "").Append(Q(entry.Options[n]));
            return text.Append(']').ToString();
        }

        // ---- mod_hud -----------------------------------------------------------------------------

        private static string HudFields()
        {
            var text = new StringBuilder("{\"coins_on\":").Append(B(ModSettings.GetBool(HudNumbers.CoinsKey)))
                .Append(",\"stamina_on\":").Append(B(ModSettings.GetBool(HudNumbers.StaminaKey)))
                .Append(",\"scale\":").Append(N(HudNumbers.CanvasScale))
                .Append(",\"size\":").Append(HudNumbers.SizeIndex).Append(",\"size_text\":").Append(Q(HudNumbers.SizeOptions[HudNumbers.SizeIndex]))
                .Append(",\"multiplier\":").Append(HudNumbers.Multiplier).Append(",\"pixel\":").Append(N(HudNumbers.GamePixel))
                .Append(",\"text_scale\":").Append(N(HudNumbers.TextScale))
                .Append(",\"font\":").Append(HudNumbers.FontIndex).Append(",\"font_text\":").Append(Q(HudNumbers.FontOptions[HudNumbers.FontIndex]))
                .Append(",\"font_name\":").Append(Q(HudNumbers.FontName)).Append(",\"clear_source\":").Append(Q(HudNumbers.ClearSource))
                .Append(",\"font_size\":").Append(HudNumbers.FontSize)
                .Append(",\"screen\":[").Append(Screen.width).Append(',').Append(Screen.height).Append(']')
                .Append(",\"players\":[");
            var managers = SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst : null;
            var kingdom = managers != null ? managers.kingdom : null;
            for (var slot = 0; slot < 2; slot++)
            {
                var player = kingdom == null ? null : slot == 0 ? kingdom.playerOne : kingdom.playerTwo;
                if (slot > 0) text.Append(',');
                text.Append("{\"slot\":").Append(slot).Append(",\"shown\":").Append(Q(HudNumbers.ShownText(slot)));
                var drawn = HudNumbers.LabelOnScreen(slot, out var textRect, out var pouchRect, out var units);
                text.Append(",\"drawn\":").Append(B(drawn));
                if (drawn)
                {
                    text.Append(",\"text_rect\":").Append(R(textRect)).Append(",\"pouch_rect\":").Append(R(pouchRect))
                        .Append(",\"text_units\":[").Append(N(units.x)).Append(',').Append(N(units.y)).Append(']')
                        .Append(",\"view_rect\":").Append(R(HudNumbers.ViewRect(slot))).Append(",\"side\":").Append(Q(HudNumbers.SideName(slot)))
                        .Append(",\"alpha\":").Append(N(HudNumbers.Alpha(slot))).Append(",\"pieces\":[");
                    var pieces = HudNumbers.Pieces(slot);
                    for (var n = 0; n < pieces.Count; n++) text.Append(n > 0 ? "," : "").Append(Q(pieces[n]));
                    text.Append(']');
                }
                if (player != null)
                {
                    text.Append(",\"local\":").Append(B(player.hasLocalAuthority)).Append(",\"active\":").Append(B(player.isActiveAndEnabled))
                        .Append(",\"coins\":").Append(player.coins).Append(",\"gems\":").Append(player.gems);
                    var steed = player.steed;
                    if (steed != null)
                        text.Append(",\"stamina\":").Append(N(steed.Stamina)).Append(",\"stamina_percent\":")
                            .Append(HudNumbers.StaminaPercent(steed.Stamina)).Append(",\"tired\":").Append(B(steed.IsTired))
                            .Append(",\"well_fed\":").Append(N(steed.WellFedTimer));
                    var bag = player.GetCurrencyBag();
                    if (bag != null)
                        text.Append(",\"bag_active\":").Append(B(bag.gameObject.activeInHierarchy))
                            .Append(",\"bag_state\":").Append(Q(bag.CurrentFadeState.ToString()));
                }
                text.Append('}');
            }
            var marshaller = SingletonMonoBehaviour<CameraMarshaller>.InstExists ? SingletonMonoBehaviour<CameraMarshaller>.Inst : null;
            return text.Append("],\"menu_shown\":").Append(B(Menu.IsMenuShown)).Append(",\"menu_on_screen\":").Append(B(HudNumbers.MenuOnScreen()))
                .Append(",\"split\":").Append(B(marshaller != null && marshaller.camerasCurrentlySplit))
                .Append(",\"menu_depth\":").Append(SingletonMonoBehaviour<Menu>.InstExists ? SingletonMonoBehaviour<Menu>.Inst.targetDepth.value : -1)
                .Append('}').ToString();
        }

        // mod_hud: the HUD state (default); action "layout": where the placement rule puts a
        // text of "text" (w,h) for a pouch at "pouch" (x,y,w,h), on this screen (or in "view"
        // x,y,w,h), with "gap" pixels; action "show_pouch": the local monarchs' pouches fade in as
        // they do when the player pays or picks up coins (display only), answered after the fade;
        // they fade out again 6 s later.
        private static bool Hud(string line, Action<string, string> reply)
        {
            var request = Parse(line, reply);
            if (request == null) return true;
            if (request.action == "show_pouch")
            {
                var managers = SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst : null;
                var kingdom = managers != null ? managers.kingdom : null;
                foreach (var player in kingdom != null ? new[] { kingdom.playerOne, kingdom.playerTwo } : new Player[0])
                {
                    if (player == null || !player.isActiveAndEnabled || !player.hasLocalAuthority) continue;
                    var bag = player.GetCurrencyBag();
                    if (bag == null || !bag.gameObject.activeInHierarchy) continue;
                    bag.StartShow();
                    bag.StartHideLater(6f); // and away again, as the game does after a payment (CurrencyBag.ShowCurrency: 5 s)
                }
                var until = Time.realtimeSinceStartup + 1f;
                SettingsRuntime.AddPending(() =>
                {
                    if (Time.realtimeSinceStartup < until) return false;
                    reply(HudFields(), null);
                    return true;
                });
                return true;
            }
            if (request.action != "layout")
            {
                reply(HudFields(), null);
                return true;
            }
            var pouch = Numbers(request.pouch, 4);
            var size = Numbers(request.text, 2);
            if (pouch == null || size == null)
            {
                reply(null, "layout needs pouch \"x,y,w,h\" and text \"w,h\" (screen pixels)");
                return true;
            }
            float.TryParse(request.gap ?? "1", NumberStyles.Float, CultureInfo.InvariantCulture, out var gap);
            var view = Numbers(request.view, 4);
            var placed = HudNumbers.Layout(new Rect(pouch[0], pouch[1], pouch[2], pouch[3]), new Vector2(size[0], size[1]),
                                           new Vector2(Screen.width, Screen.height), gap,
                                           view != null ? new Rect(view[0], view[1], view[2], view[3]) : (Rect?)null);
            reply("{\"rect\":" + R(placed) + ",\"screen\":[" + Screen.width + "," + Screen.height + "]}", null);
            return true;
        }

        private static float[] Numbers(string text, int count)
        {
            if (string.IsNullOrEmpty(text)) return null;
            var parts = text.Split(',');
            if (parts.Length != count) return null;
            var values = new float[count];
            for (var n = 0; n < count; n++)
                if (!float.TryParse(parts[n].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out values[n])) return null;
            return values;
        }

        private static string R(Rect rect) =>
            "[" + N(rect.x) + "," + N(rect.y) + "," + N(rect.width) + "," + N(rect.height) + "]";

        // ---- mod_zoom ----------------------------------------------------------------------------

        private static bool Zoom(string line, Action<string, string> reply)
        {
            var request = Parse(line, reply);
            if (request == null) return true;
            var action = string.IsNullOrEmpty(request.action) ? "get" : request.action;
            if (action == "set")
            {
                if (request.value == null || !TryValue(ZoomSetting.Key, request.value, out var index))
                {
                    reply(null, "set needs a value: an option index, or an option text such as \"2x\" or \"Game default\"");
                    return true;
                }
                ModSettings.SetInt(ZoomSetting.Key, index);
                // The scale is applied on the next frame; answer after it.
                var frames = 0;
                SettingsRuntime.AddPending(() =>
                {
                    if (++frames < 3) return false;
                    reply(ZoomFields(), null);
                    return true;
                });
                return true;
            }
            if (action != "get")
            {
                reply(null, "unknown action '" + action + "' (get, set)");
                return true;
            }
            reply(ZoomFields(), null);
            return true;
        }

        private static string ZoomFields()
        {
            var screen = ZoomSetting.Screen;
            var text = new StringBuilder("{\"setting\":").Append(ModSettings.GetInt(ZoomSetting.Key))
                .Append(",\"setting_text\":").Append(Q(ModSettings.Find(ZoomSetting.Key)?.ValueText ?? ""))
                .Append(",\"target\":").Append(ZoomSetting.Target).Append(",\"last_source\":").Append(Q(ZoomSetting.LastSource))
                .Append(",\"steps\":[").Append(string.Join(",", Array.ConvertAll(ZoomSetting.Steps, s => s.ToString(CultureInfo.InvariantCulture))))
                .Append("],\"screen_width\":").Append(Screen.width).Append(",\"screen_height\":").Append(Screen.height)
                .Append(",\"native_width\":").Append(Display.main != null ? Display.main.systemWidth : 0)
                .Append(",\"native_height\":").Append(Display.main != null ? Display.main.systemHeight : 0);
            if (screen != null)
            {
                text.Append(",\"zoom\":").Append(screen.Zoom).Append(",\"min\":").Append(screen.MinZoom).Append(",\"max\":").Append(screen.MaxZoom)
                    .Append(",\"orthographic_size\":").Append(N(screen.orthographicSize))
                    .Append(",\"units_wide\":").Append(N(screen.horizontalUnitsShown)).Append(",\"units_high\":").Append(N(screen.verticalUnitsShown))
                    .Append(",\"scaled_width\":").Append(screen.scaledWidth).Append(",\"scaled_height\":").Append(screen.scaledHeight)
                    .Append(",\"preferred_zoom\":").Append(PrefsSaveData.loaded != null ? PrefsSaveData.loaded.GetInt("PreferredZoom", -1) : -1);
                text.Append(",\"cameras\":[");
                var marshaller = SingletonMonoBehaviour<CameraMarshaller>.InstExists ? SingletonMonoBehaviour<CameraMarshaller>.Inst : null;
                var first = true;
                if (marshaller != null && marshaller.cameraRefs != null)
                    foreach (var main in marshaller.cameraRefs)
                    {
                        if (main == null || main._camera == null) continue;
                        text.Append(first ? "" : ",").Append("{\"name\":").Append(Q(main.name)).Append(",\"orthographic_size\":")
                            .Append(N(main._camera.orthographicSize)).Append(",\"enabled\":").Append(B(main._camera.isActiveAndEnabled)).Append('}');
                        first = false;
                    }
                text.Append(']');
            }
            return text.Append('}').ToString();
        }

        // ---- mod_ui ------------------------------------------------------------------------------

        private static bool Ui(string line, Action<string, string> reply)
        {
            var request = Parse(line, reply);
            if (request == null) return true;
            var action = string.IsNullOrEmpty(request.action) ? "state" : request.action;
            var deadline = Time.realtimeSinceStartup + (float.IsNaN(request.wait) ? 30f : Mathf.Clamp(request.wait, 0f, 120f));
            switch (action)
            {
                case "state":
                    reply(UiFields(), null);
                    return true;
                case "dump":
                    reply(Lines(ModPage.Dump()), null);
                    return true;
                case "dump_options":
                    reply(Lines(ModPage.DumpOptions()), null);
                    return true;
                case "fit":
                    reply(FitFields(), null);
                    return true;
                case "open":
                    OpenPage(reply, deadline);
                    return true;
                case "press":
                {
                    var direction = request.value == "-1" || request.value == "left" ? -1 : 1;
                    if (!ModPage.Press(request.key ?? "", direction))
                    {
                        reply(null, "the row '" + request.key + "' cannot be pressed now (page open " + ModPage.IsOpen + ")");
                        return true;
                    }
                    reply(UiFields(), null);
                    return true;
                }
                case "move":
                {
                    // A pad's stick or an arrow key: up, down, left, right.
                    var value = (request.value ?? "").ToLowerInvariant();
                    var direction = value == "up" ? MoveDirection.Up : value == "down" ? MoveDirection.Down :
                                    value == "left" ? MoveDirection.Left : value == "right" ? MoveDirection.Right : MoveDirection.None;
                    if (direction == MoveDirection.None)
                    {
                        reply(null, "move: value is up, down, left or right");
                        return true;
                    }
                    if (!ModPage.Move(direction))
                    {
                        reply(null, "move: nothing of the page is selected (page open " + ModPage.IsOpen + ")");
                        return true;
                    }
                    reply(UiFields(), null);
                    return true;
                }
                case "scroll":
                {
                    // A tap on the marker above (value "up") or below ("down").
                    var up = (request.value ?? "").ToLowerInvariant() == "up";
                    if (!ModPage.TapMarker(up ? -1 : 1))
                    {
                        reply(null, "scroll: no marker " + (up ? "above" : "below") + " is shown (page open " + ModPage.IsOpen + ")");
                        return true;
                    }
                    reply(UiFields(), null);
                    return true;
                }
                case "tap":
                {
                    // A finger: key and value "control" (default), "left" or "label"; or value
                    // "above" / "below" for a marker.
                    var error = ModPage.Tap(request.key ?? "", string.IsNullOrEmpty(request.value) ? "control" : request.value.ToLowerInvariant());
                    reply(error == null ? UiFields() : null, error == null ? null : "tap: " + error);
                    return true;
                }
                case "type":
                {
                    // A text entry: the text typed into its field and the editing ended (Enter).
                    if (!ModPage.TypeInto(request.key ?? "", request.value ?? ""))
                    {
                        reply(null, "the row '" + request.key + "' takes no typing now (page open " + ModPage.IsOpen + ")");
                        return true;
                    }
                    reply(UiFields(), null);
                    return true;
                }
                case "back":
                case "close":
                {
                    // back: one level (the page); close: the whole menu.
                    if (action == "back") ModPage.Back();
                    else if (SingletonMonoBehaviour<Menu>.InstExists && Menu.IsMenuShown) SingletonMonoBehaviour<Menu>.Inst.Hide();
                    SettingsRuntime.AddPending(() =>
                    {
                        var done = action == "back" ? !ModPage.IsOpen && !ModPage.Fading : !Menu.IsMenuShown;
                        if (!done && Time.realtimeSinceStartup < deadline) return false;
                        reply(done ? UiFields() : null, done ? null : action + ": the " + (action == "back" ? "page" : "menu") + " did not close");
                        return true;
                    });
                    return true;
                }
                default:
                    reply(null, "unknown action '" + action + "' (state, dump, dump_options, fit, open, press, tap, type, move, scroll, back, close)");
                    return true;
            }
        }

        // Opens the menu, its options panel and the Mod page, pressing what a player presses.
        private static void OpenPage(Action<string, string> reply, float deadline)
        {
            var asked = false;
            var next = 0f;
            SettingsRuntime.AddPending(() =>
            {
                if (ModPage.IsOpen)
                {
                    reply(UiFields(), null);
                    return true;
                }
                if (Time.realtimeSinceStartup > deadline)
                {
                    reply(null, "the Mod page did not open (menu shown " + Menu.IsMenuShown + ", page ready " + ModPage.Ready + ")");
                    return true;
                }
                if (!SingletonMonoBehaviour<Menu>.InstExists || !ModPage.Ready) return false;
                var menu = SingletonMonoBehaviour<Menu>.Inst;
                if (!Menu.IsMenuShown)
                {
                    if (!asked && SingletonMonoBehaviour<Managers>.InstExists && SingletonMonoBehaviour<Managers>.Inst.game != null)
                    {
                        asked = true;
                        SingletonMonoBehaviour<Managers>.Inst.game.TryShowMenu(0);
                    }
                    next = Time.realtimeSinceStartup + 0.5f;
                    return false;
                }
                if (Time.realtimeSinceStartup < next || ModPage.Fading) return false;
                if (SingletonMonoBehaviour<LoginScreens>.InstExists && SingletonMonoBehaviour<LoginScreens>.Inst.gameObject.activeInHierarchy)
                {
                    next = Time.realtimeSinceStartup + 1f;
                    SingletonMonoBehaviour<LoginScreens>.Inst.OnContinueClick();
                    return false;
                }
                var options = menu.optionsPanel;
                if (options != null && options.gameObject.activeInHierarchy && options.alpha >= 0.99f && options.interactable)
                {
                    next = Time.realtimeSinceStartup + 2f;
                    ModPage.ModButton.onClick.Invoke(); // the button's own listener, as a click
                }
                else if (options == null || !options.gameObject.activeInHierarchy)
                {
                    next = Time.realtimeSinceStartup + 3f;
                    menu.OnButtonOptions(); // the main panel's OPTIONS button
                }
                return false;
            });
        }

        // mod_ui fit: every registered description measured against the page's description row
        // (canvas units, the row's font and width), so a test sees that each one fits; and the
        // page as laid out now (panel units): the rows, which are shown, the markers, and every
        // problem the fit check finds (PageLayout.Problems).
        private static string FitFields()
        {
            var rows = new List<ModPage.FitRow>();
            var page = ModPage.Fit(rows);
            var problems = K2C.Mod.Ui.PageLayout.Problems(page);
            var text = new StringBuilder("{\"ready\":").Append(B(ModPage.Ready)).Append(",\"open\":").Append(B(ModPage.IsOpen))
                .Append(",\"row_height\":").Append(N(ModPage.DescriptionRowHeight))
                .Append(",\"width\":").Append(N(ModPage.DescriptionWidth))
                .Append(",\"clean\":").Append(B(problems.Count == 0)).Append(",\"problems\":[");
            for (var n = 0; n < problems.Count; n++) text.Append(n > 0 ? "," : "").Append(Q(problems[n]));
            text.Append("],\"capacity\":").Append(ModPage.Capacity).Append(",\"first\":").Append(ModPage.First)
                .Append(",\"game_row_height\":").Append(N(ModPage.GameRowHeight)).Append(",\"game_label_size\":").Append(ModPage.GameLabelSize)
                .Append(",\"more_above\":").Append(B(ModPage.MoreAbove)).Append(",\"more_below\":").Append(B(ModPage.MoreBelow))
                .Append(",\"marker_above\":").Append(Rect(ModPage.MarkerRect(-1))).Append(",\"marker_below\":").Append(Rect(ModPage.MarkerRect(1)))
                .Append(",\"inside\":").Append(Rect(Area(page.Inside))).Append(",\"screen\":").Append(Rect(page.HasScreen ? Area(page.Screen) : null))
                .Append(",\"description_rect\":").Append(Rect(page.HasDescription ? Area(page.Description) : null))
                .Append(",\"description_gap\":").Append(page.HasDescription && page.HasVersion ? N(page.Description.Y - page.Version.YMax) : "null")
                .Append(",\"description_bottom_aligned\":").Append(B(page.DescriptionBottomAligned))
                .Append(",\"version_rect\":").Append(Rect(page.HasVersion ? Area(page.Version) : null))
                .Append(",\"rows\":[");
            for (var n = 0; n < rows.Count; n++) text.Append(n > 0 ? "," : "").Append(JsonUtility.ToJson(rows[n]));
            text.Append("],\"entries\":[");
            var first = true;
            foreach (var entry in ModSettings.Entries)
            {
                text.Append(first ? "" : ",").Append("{\"key\":").Append(Q(entry.Key)).Append(",\"length\":").Append((entry.Description ?? "").Length)
                    .Append(",\"height\":").Append(N(ModPage.DescriptionHeight(entry.Description)))
                    .Append(",\"unsafe\":").Append(Q(K2C.Mod.Ui.TextFit.Unsafe(entry.Description + entry.Label))).Append('}');
                first = false;
            }
            return text.Append("]}").ToString();
        }

        private static float[] Area(K2C.Mod.Hud.Box box) => new[] { box.X, box.Y, box.W, box.H };

        private static string Rect(float[] rect)
        {
            if (rect == null) return "null";
            var text = new StringBuilder("[");
            for (var n = 0; n < rect.Length; n++) text.Append(n > 0 ? "," : "").Append(N(rect[n]));
            return text.Append(']').ToString();
        }

        private static string UiFields()
        {
            var text = new StringBuilder("{\"ready\":").Append(B(ModPage.Ready)).Append(",\"open\":").Append(B(ModPage.IsOpen))
                .Append(",\"opens\":").Append(ModPage.OpenCount).Append(",\"menu_shown\":").Append(B(Menu.IsMenuShown))
                .Append(",\"selected\":").Append(Q(ModPage.RowKey)).Append(",\"focus\":").Append(Q(ModPage.FocusKey))
                .Append(",\"first\":").Append(ModPage.First)
                .Append(",\"capacity\":").Append(ModPage.Capacity).Append(",\"more_above\":").Append(B(ModPage.MoreAbove))
                .Append(",\"more_below\":").Append(B(ModPage.MoreBelow))
                .Append(",\"description\":").Append(Q(ModPage.DescriptionText))
                .Append(",\"version\":").Append(Q(ModPage.VersionText)).Append(",\"rows\":[");
            var first = true;
            foreach (var row in ModPage.RowStates())
            {
                text.Append(first ? "" : ",").Append(JsonUtility.ToJson(row));
                first = false;
            }
            return text.Append("]}").ToString();
        }

        private static string Lines(string[] lines)
        {
            var text = new StringBuilder("{\"dump\":[");
            for (var n = 0; n < lines.Length; n++) text.Append(n > 0 ? "," : "").Append(Q(lines[n]));
            return text.Append("]}").ToString();
        }

        // ---- JSON bits ---------------------------------------------------------------------------

        private static string Q(string value) => AutomationExtensions.Quote(value ?? "");

        private static string B(bool value) => value ? "true" : "false";

        private static string N(float value) =>
            float.IsNaN(value) || float.IsInfinity(value) ? "0" : value.ToString("0.####", CultureInfo.InvariantCulture);
    }
}
