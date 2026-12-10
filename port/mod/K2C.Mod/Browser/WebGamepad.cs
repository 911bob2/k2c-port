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
using Rewired;
using Rewired.Platforms.Custom;
using UnityEngine;
using UnityEngine.EventSystems;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// Gamepads in a browser (docs/port/android-input.md, "Gamepad in a browser"). Rewired has no input
    /// of its own in Unity's WebGL player here (its WebGL library is not part of the game), and its
    /// Unity-input fallback does not know a browser pad, so a pad would be an unknown controller
    /// without the game's maps. Instead the mod gives Rewired a custom platform (Rewired's public
    /// API for platforms it has no library for) whose input source is the browser's Gamepad API:
    /// each pad becomes a Rewired joystick recognised as one of the controllers in the game's own
    /// controller data (<see cref="WebGamepadMap"/>), so the game's maps, menus and prompts treat
    /// it as on desktop. Keyboard and mouse stay on Unity's input, as before.
    ///
    /// On in Unity's WebGL player unless the page sets K2C_PAD to "0"; in the desktop rig with
    /// K2C_PAD_TEST=1, where the pads are stand-ins set by the automation command <c>pad</c>
    /// (<see cref="WebGamepadPads.Test"/>). Everywhere else <see cref="Install"/> returns at once.
    /// </summary>
    public static class WebGamepad
    {
        public const string SwitchVariable = "K2C_PAD";
        public const string TestVariable = "K2C_PAD_TEST";

        /// <summary>The custom platform's id and name as Rewired logs them.</summary>
        public const int PlatformId = 1;
        public const string PlatformName = "K2C browser gamepad";

        private static int _active = -1;

        internal static Rewired.InputManager Manager { get; private set; }
        internal static WebGamepadMap Map { get; private set; }
        internal static WebGamepadSource Source { get; private set; }

        /// <summary>True in a browser (unless switched off) and in the rig's test mode.</summary>
        public static bool Active
        {
            get
            {
                if (_active < 0) _active = Decide();
                return _active == 1;
            }
        }

        private static int Decide()
        {
            try
            {
                if (Application.platform == RuntimePlatform.WebGLPlayer)
                    return ModEnv.Get(SwitchVariable, null) == "0" ? 0 : 1;
                if (Application.platform == RuntimePlatform.Android) return 0;
                if (ModEnv.Get(TestVariable, null) == "1")
                {
                    WebGamepadPads.TestMode = true;
                    return 1;
                }
            }
            catch (Exception error)
            {
                Trace.Log("browser gamepad: setting not readable: " + error.Message);
            }
            return 0;
        }

        /// <summary>
        /// Called from RewiredHooks.DetectPlatform, which Rewired runs before it initialises: puts
        /// the custom-platform initializer on the Rewired input manager's object, where Rewired
        /// looks for one right after.
        /// </summary>
        public static void Install(Rewired.InputManager manager)
        {
            if (!Active || manager == null) return;
            try
            {
                if (manager.GetComponent<Initializer>() != null) return;
                Manager = manager;
                manager.gameObject.AddComponent<Initializer>();
                Trace.Once("pad.install", "browser gamepad: Rewired custom platform installed" +
                                          (WebGamepadPads.TestMode ? " (rig test mode, stand-in pads)" : ""));
            }
            catch (Exception error)
            {
                Trace.Log("browser gamepad: not installed: " + error.GetType().Name + ": " + error.Message);
            }
        }

        /// <summary>Rewired asks this component (on its own object) for the custom platform at start-up.</summary>
        private sealed class Initializer : MonoBehaviour, ICustomPlatformInitializer
        {
            public CustomPlatformInitOptions GetCustomPlatformInitOptions()
            {
                try
                {
                    var map = WebGamepadMap.Build(Manager != null ? Manager.dataFiles : null);
                    var configVars = new CustomPlatformConfigVars
                    {
                        // The browser stops delivering pad data to a page without focus by itself,
                        // and the rig runs without a focused window.
                        ignoreInputWhenAppNotInFocus = false,
                        useNativeKeyboard = false,
                        useNativeMouse = false,
                    };
                    var source = new WebGamepadSource(configVars, map);
                    Map = map;
                    Source = source;
                    foreach (var target in map.Targets)
                        Trace.Log("browser gamepad: " + target.Family + " pads are '" + target.Name + "' (" + target.Guid + "), " +
                                  target.Mapped.Count + " elements mapped" +
                                  (target.Missing.Count > 0 ? ", missing: " + string.Join(", ", target.Missing) : ""));
                    return new CustomPlatformInitOptions
                    {
                        platformId = PlatformId,
                        platformIdentifierString = PlatformName,
                        inputSource = source,
                        hardwareJoystickMapCustomPlatformMapProvider = map,
                        configVars = configVars,
                    };
                }
                catch (Exception error)
                {
                    // Null: Rewired goes on with the platform DetectPlatform chose (Unity's input).
                    Trace.Log("browser gamepad: custom platform not set up: " + error.GetType().Name + ": " + error.Message);
                    return null;
                }
            }
        }

        // -- report (automation command pad_report) -------------------------------------------

        /// <summary>Action ids the game reads (Assembly-CSharp: Player, Menu, BiomeSelect, Game).</summary>
        private static readonly int[] GameActions = { 0, 1, 2, 3, 4, 5, 6, 19 };

        /// <summary>What Rewired sees: platform, joysticks, player one's joystick maps, the game's actions, prompts, menu.</summary>
        public static string Report(bool maps, string definitions)
        {
            var text = new StringBuilder("{");
            text.Append("\"active\":").Append(Bool(Active)).Append(",\"test_mode\":").Append(Bool(WebGamepadPads.TestMode));
            text.Append(",\"ready\":").Append(Bool(ReInput.isReady));
            text.Append(",\"custom_platform\":").Append(Bool(Source != null && Source.Updates > 0));
            if (Source != null)
                text.Append(",\"source_updates\":").Append(Source.Updates).Append(",\"ignored_pads\":").Append(Source.IgnoredPads);
            if (Map != null)
            {
                text.Append(",\"targets\":[");
                var first = true;
                foreach (var target in Map.Targets)
                {
                    text.Append(first ? "" : ",").Append("{\"family\":").Append(Quote(target.Family.ToString()))
                        .Append(",\"name\":").Append(Quote(target.Name)).Append(",\"guid\":").Append(Quote(target.Guid.ToString()))
                        .Append(",\"mapped\":").Append(target.Mapped.Count).Append(",\"missing\":").Append(List(target.Missing)).Append('}');
                    first = false;
                }
                text.Append(']');
            }
            if (WebGamepadPads.TestMode) text.Append(",\"stand_in\":").Append(WebGamepadPads.Test.Describe());
            if (!ReInput.isReady) return text.Append('}').ToString();

            var player = ReInput.players.GetPlayer(0);
            text.Append(",\"joysticks\":[");
            var index = 0;
            foreach (var joystick in ReInput.controllers.Joysticks)
            {
                if (index++ > 0) text.Append(',');
                text.Append("{\"id\":").Append(joystick.id).Append(",\"name\":").Append(Quote(joystick.name))
                    .Append(",\"hardware_name\":").Append(Quote(joystick.hardwareName))
                    .Append(",\"hardware_guid\":").Append(Quote(joystick.hardwareTypeGuid.ToString()))
                    .Append(",\"connected\":").Append(Bool(joystick.isConnected))
                    .Append(",\"axes\":").Append(joystick.axisCount).Append(",\"buttons\":").Append(joystick.buttonCount)
                    .Append(",\"players\":[");
                var owners = 0;
                foreach (var candidate in ReInput.players.Players)
                    if (candidate.controllers.ContainsController(joystick))
                        text.Append(owners++ > 0 ? "," : "").Append(candidate.id);
                text.Append("],\"templates\":[");
                var templates = joystick.Templates;
                for (var i = 0; templates != null && i < templates.Count; i++)
                    text.Append(i > 0 ? "," : "").Append(Quote(templates[i].name));
                text.Append(']');
                if (maps && player != null)
                {
                    text.Append(",\"maps\":[");
                    var mapIndex = 0;
                    foreach (var controllerMap in player.controllers.maps.GetMaps(ControllerType.Joystick, joystick.id) ?? new List<ControllerMap>())
                    {
                        text.Append(mapIndex++ > 0 ? "," : "").Append("{\"category\":")
                            .Append(Quote(ReInput.mapping.GetMapCategory(controllerMap.categoryId)?.name))
                            .Append(",\"layout\":").Append(controllerMap.layoutId).Append(",\"enabled\":").Append(Bool(controllerMap.enabled))
                            .Append(",\"elements\":[");
                        var element = 0;
                        foreach (var entry in controllerMap.AllMaps)
                            text.Append(element++ > 0 ? "," : "").Append(Quote(entry.actionId + " " + entry.elementIdentifierName +
                                                                              (entry.axisContribution == Pole.Negative ? " -" : "")));
                        text.Append("]}");
                    }
                    text.Append(']');
                }
                text.Append('}');
            }
            text.Append(']');

            if (player != null)
            {
                text.Append(",\"player_joysticks\":").Append(player.controllers.joystickCount);
                text.Append(",\"player_keyboard\":").Append(Bool(player.controllers.hasKeyboard));
                text.Append(",\"player_custom_controllers\":[");
                var custom = 0;
                foreach (var controller in player.controllers.CustomControllers)
                    text.Append(custom++ > 0 ? "," : "").Append(Quote(controller.name));
                text.Append(']');
                text.Append(",\"actions\":{");
                for (var i = 0; i < GameActions.Length; i++)
                {
                    var id = GameActions[i];
                    var action = ReInput.mapping.GetAction(id);
                    text.Append(i > 0 ? "," : "").Append('"').Append(id).Append("\":{\"name\":").Append(Quote(action?.name))
                        .Append(",\"axis\":").Append(Number(player.GetAxisRaw(id))).Append(",\"button\":").Append(Bool(player.GetButton(id))).Append('}');
                }
                text.Append('}');
                var last = player.controllers.GetLastActiveController();
                text.Append(",\"last_active\":").Append(last == null ? "null" :
                    "{\"type\":" + Quote(last.type.ToString()) + ",\"name\":" + Quote(last.name) + "}");
            }
            text.Append(",\"control_scheme\":").Append(Quote(SafeScheme()));
            AppendMenu(text);
            if (definitions != null && Manager != null)
                text.Append(",\"definitions\":").Append(WebGamepadMap.DescribeDefinitions(Manager.dataFiles, definitions));
            return text.Append('}').ToString();
        }

        private static string SafeScheme()
        {
            try
            {
                return Language.controlScheme.ToString();
            }
            catch (Exception)
            {
                return null;
            }
        }

        private static void AppendMenu(StringBuilder text)
        {
            try
            {
                text.Append(",\"menu_shown\":").Append(Bool(Menu.IsMenuShown));
                var menu = Coatsink.Common.SingletonMonoBehaviour<Menu>.InstExists ? Coatsink.Common.SingletonMonoBehaviour<Menu>.Inst : null;
                if (menu != null) text.Append(",\"menu_depth\":").Append(menu.targetDepth.value);
                var selected = EventSystem.current != null ? EventSystem.current.currentSelectedGameObject : null;
                text.Append(",\"selected\":").Append(Quote(selected != null ? selected.name : null));
                text.Append(",\"selected_path\":").Append(Quote(selected != null ? PathOf(selected.transform) : null));
            }
            catch (Exception error)
            {
                text.Append(",\"menu_error\":").Append(Quote(error.GetType().Name + ": " + error.Message));
            }
        }

        private static string PathOf(Transform transform)
        {
            var parts = new List<string>();
            for (var at = transform; at != null && parts.Count < 4; at = at.parent) parts.Insert(0, at.name);
            return string.Join("/", parts);
        }

        private static string List(List<string> items)
        {
            var text = new StringBuilder("[");
            for (var i = 0; i < items.Count; i++) text.Append(i > 0 ? "," : "").Append(Quote(items[i]));
            return text.Append(']').ToString();
        }

        private static string Quote(string value) => value == null ? "null" : Automation.Extensions.Quote(value);

        private static string Bool(bool value) => value ? "true" : "false";

        private static string Number(float value) =>
            float.IsNaN(value) || float.IsInfinity(value) ? "0" : value.ToString("0.####", CultureInfo.InvariantCulture);
    }
}
