// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Text;
using Rewired;
using Rewired.Data;
using Rewired.Data.Mapping;
using Rewired.Platforms.Custom;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// Tells Rewired which of the controllers in the game's own controller data a browser pad is.
    /// Rewired asks, for each controller definition it knows (by its hardware GUID), whether the
    /// custom platform has a "platform map" for it; this provider answers for two definitions of
    /// the game's data, found by name at start-up (the Xbox 360 controller and the DualShock 4),
    /// with a map from the browser's standard layout to that definition's elements, found by their
    /// names. A pad matched that way gets the game's own controller maps for that definition and
    /// Rewired's name for it, from which the game picks its prompts
    /// (Language.CheckLastControllerInput looks for "xbox" and "sony"). Other families (Nintendo
    /// pads) are shown as the Xbox controller: the game's Switch prompts belong to definitions
    /// named "nintendo", and its "Pro Controller" definitions are not called that.
    /// </summary>
    internal sealed class WebGamepadMap : IHardwareJoystickMapCustomPlatformMapProvider
    {
        /// <summary>Controller definitions tried for each family, in order (names as in Rewired's controller data).</summary>
        private static readonly Dictionary<PadFamily, string[]> Definitions = new Dictionary<PadFamily, string[]>
        {
            { PadFamily.Xbox, new[] { "Xbox 360 Controller" } },
            { PadFamily.PlayStation, new[] { "Sony DualShock 4" } },
        };

        // Element names tried for each part of the standard layout (first found wins). Face buttons by
        // position: the standard layout's 0..3 are bottom, right, left, top on every pad.
        private static readonly string[][] AxisNames =
        {
            new[] { "Left Stick X" },
            new[] { "Left Stick Y" },
            new[] { "Right Stick X" },
            new[] { "Right Stick Y" },
        };

        private static readonly string[][] TriggerNames =
        {
            new[] { "Left Trigger", "L2" },
            new[] { "Right Trigger", "R2" },
        };

        private static readonly Dictionary<PadFamily, string[][]> ButtonNames = new Dictionary<PadFamily, string[][]>
        {
            { PadFamily.Xbox, Buttons(new[] { "A" }, new[] { "B" }, new[] { "X" }, new[] { "Y" }, new[] { "Left Shoulder" },
                new[] { "Right Shoulder" }, new[] { "Back" }, new[] { "Start" }, new[] { "Guide" }) },
            { PadFamily.PlayStation, Buttons(new[] { "Cross" }, new[] { "Circle" }, new[] { "Square" }, new[] { "Triangle" }, new[] { "L1" },
                new[] { "R1" }, new[] { "Share" }, new[] { "Options" }, new[] { "PS Button" }) },
        };

        private static string[][] Buttons(string[] bottom, string[] right, string[] left, string[] top, string[] leftBumper,
            string[] rightBumper, string[] back, string[] start, string[] home)
        {
            var names = new string[WebGamepadRules.StandardButtons][];
            names[WebGamepadRules.ButtonBottom] = bottom;
            names[WebGamepadRules.ButtonRight] = right;
            names[WebGamepadRules.ButtonLeft] = left;
            names[WebGamepadRules.ButtonTop] = top;
            names[WebGamepadRules.ButtonLeftBumper] = leftBumper;
            names[WebGamepadRules.ButtonRightBumper] = rightBumper;
            names[WebGamepadRules.ButtonLeftTrigger] = TriggerNames[0];
            names[WebGamepadRules.ButtonRightTrigger] = TriggerNames[1];
            names[WebGamepadRules.ButtonBack] = back;
            names[WebGamepadRules.ButtonStart] = start;
            names[WebGamepadRules.ButtonLeftStick] = new[] { "Left Stick Button", "L3" };
            names[WebGamepadRules.ButtonRightStick] = new[] { "Right Stick Button", "R3" };
            names[WebGamepadRules.ButtonDpadUp] = new[] { "D-Pad Up" };
            names[WebGamepadRules.ButtonDpadDown] = new[] { "D-Pad Down" };
            names[WebGamepadRules.ButtonDpadLeft] = new[] { "D-Pad Left" };
            names[WebGamepadRules.ButtonDpadRight] = new[] { "D-Pad Right" };
            names[WebGamepadRules.ButtonHome] = home;
            return names;
        }

        /// <summary>The joystick's axes: the four stick axes of the standard layout, then the two triggers.</summary>
        public const int JoystickAxes = WebGamepadRules.StandardAxes + 2;

        public const int JoystickButtons = WebGamepadRules.StandardButtons;

        public const int AxisLeftTrigger = WebGamepadRules.StandardAxes;
        public const int AxisRightTrigger = WebGamepadRules.StandardAxes + 1;

        private readonly Dictionary<Guid, PadPlatformMap> _maps = new Dictionary<Guid, PadPlatformMap>();
        private readonly Dictionary<PadFamily, Target> _targets = new Dictionary<PadFamily, Target>();

        /// <summary>What was found, for the trace and the <c>pad_report</c> command.</summary>
        internal sealed class Target
        {
            public PadFamily Family;
            public Guid Guid;
            public string Name;
            public readonly List<string> Mapped = new List<string>();
            public readonly List<string> Missing = new List<string>();
        }

        public IEnumerable<Target> Targets => _targets.Values;

        public bool Knows(PadFamily family) => _targets.ContainsKey(family);

        public HardwareJoystickMap.Platform GetPlatformMap(int customPlatformId, Guid hardwareTypeGuid) =>
            _maps.TryGetValue(hardwareTypeGuid, out var map) ? map : null;

        /// <summary>Finds the definitions in the game's controller data and builds a map for each.</summary>
        public static WebGamepadMap Build(ControllerDataFiles files)
        {
            var result = new WebGamepadMap();
            if (files == null) return result;
            var byName = new Dictionary<string, HardwareJoystickMap>(StringComparer.OrdinalIgnoreCase);
            foreach (var guid in files.GetJoystickGuids() ?? new Guid[0])
            {
                var definition = files.GetHardwareJoystickMap(guid);
                if (definition != null && !string.IsNullOrEmpty(definition.ControllerName) && !byName.ContainsKey(definition.ControllerName))
                    byName[definition.ControllerName] = definition;
            }
            foreach (var entry in Definitions)
            {
                foreach (var name in entry.Value)
                {
                    if (!byName.TryGetValue(name, out var definition)) continue;
                    var target = new Target { Family = entry.Key, Guid = definition.Guid, Name = definition.ControllerName };
                    var map = BuildMap(entry.Key, definition, target);
                    if (map == null) continue;
                    result._targets[entry.Key] = target;
                    result._maps[definition.Guid] = map;
                    break;
                }
            }
            return result;
        }

        private static PadPlatformMap BuildMap(PadFamily family, HardwareJoystickMap definition, Target target)
        {
            definition.GetElementIdentifierInfo(ControllerElementType.Axis, out var axisNames, out var axisIds);
            definition.GetElementIdentifierInfo(ControllerElementType.Button, out var buttonNames, out var buttonIds);
            var axes = new List<PadPlatformMap.Axis>();
            var buttons = new List<PadPlatformMap.Button>();

            for (var i = 0; i < AxisNames.Length; i++)
            {
                var id = Find(AxisNames[i], axisNames, axisIds);
                if (id < 0)
                {
                    target.Missing.Add(AxisNames[i][0]);
                    continue;
                }
                target.Mapped.Add(AxisNames[i][0]);
                axes.Add(new PadPlatformMap.Axis
                {
                    elementIdentifier = id,
                    sourceType = SourceAxis,
                    sourceAxis = i,
                    sourceAxisRange = AxisRange.Full,
                    // The browser's Y axes point down; Rewired's (and the game's maps') point up.
                    invert = i == WebGamepadRules.AxisLeftY || i == WebGamepadRules.AxisRightY,
                });
            }

            var names = ButtonNames[family];
            for (var button = 0; button < WebGamepadRules.StandardButtons; button++)
            {
                if (button == WebGamepadRules.ButtonLeftTrigger || button == WebGamepadRules.ButtonRightTrigger)
                {
                    // A trigger is an axis in most definitions (0..1), a button in some.
                    var axisSource = button == WebGamepadRules.ButtonLeftTrigger ? AxisLeftTrigger : AxisRightTrigger;
                    var asAxis = Find(names[button], axisNames, axisIds);
                    if (asAxis >= 0)
                    {
                        target.Mapped.Add(names[button][0]);
                        axes.Add(new PadPlatformMap.Axis
                        {
                            elementIdentifier = asAxis, sourceType = SourceAxis, sourceAxis = axisSource,
                            sourceAxisRange = AxisRange.Positive,
                        });
                        continue;
                    }
                }
                var id = Find(names[button], buttonNames, buttonIds);
                if (id < 0)
                {
                    target.Missing.Add(names[button][0]);
                    continue;
                }
                target.Mapped.Add(names[button][0]);
                buttons.Add(new PadPlatformMap.Button { elementIdentifier = id, sourceType = SourceButton, sourceButton = button });
            }
            if (axes.Count == 0 && buttons.Count == 0) return null;
            return new PadPlatformMap
            {
                description = "K2C browser pad as " + definition.ControllerName,
                matchingCriteria = new PadCriteria { family = (int)family, axisCount = -1, buttonCount = -1 },
                elements = new HardwareJoystickMapCustomPlatformMap.Elements { axes = axes.ToArray(), buttons = buttons.ToArray() },
            };
        }

        // Rewired's custom-platform element sources: 0 a button of the joystick, 1 an axis.
        private const int SourceButton = 0;
        private const int SourceAxis = 1;

        private static int Find(string[] candidates, string[] names, int[] ids)
        {
            if (candidates == null || names == null || ids == null) return -1;
            foreach (var candidate in candidates)
                for (var i = 0; i < names.Length && i < ids.Length; i++)
                    if (string.Equals(names[i], candidate, StringComparison.OrdinalIgnoreCase))
                        return ids[i];
            return -1;
        }

        /// <summary>
        /// The game's controller definitions (the <c>pad_report</c> command with <c>definitions</c>):
        /// "*" lists every name, another text the definitions whose name contains it, with their elements.
        /// </summary>
        public static string DescribeDefinitions(ControllerDataFiles files, string filter)
        {
            if (filter == "*") filter = "";
            var text = new StringBuilder("[");
            var first = true;
            foreach (var guid in files?.GetJoystickGuids() ?? new Guid[0])
            {
                var definition = files.GetHardwareJoystickMap(guid);
                if (definition == null) continue;
                var name = definition.ControllerName ?? "";
                if (!string.IsNullOrEmpty(filter) && name.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                if (!first) text.Append(',');
                first = false;
                text.Append("{\"name\":").Append(Automation.Extensions.Quote(name)).Append(",\"guid\":\"").Append(guid).Append('"');
                if (!string.IsNullOrEmpty(filter))
                {
                    definition.GetElementIdentifierInfo(ControllerElementType.Axis, out var axes, out var axisIds);
                    definition.GetElementIdentifierInfo(ControllerElementType.Button, out var buttons, out var buttonIds);
                    text.Append(",\"axes\":").Append(Pairs(axes, axisIds)).Append(",\"buttons\":").Append(Pairs(buttons, buttonIds));
                    var templates = new List<Guid>();
                    definition.GetTemplateGuids(templates);
                    text.Append(",\"templates\":[");
                    for (var i = 0; i < templates.Count; i++) text.Append(i > 0 ? "," : "").Append('"').Append(templates[i]).Append('"');
                    text.Append(']');
                }
                text.Append('}');
            }
            return text.Append(']').ToString();
        }

        private static string Pairs(string[] names, int[] ids)
        {
            var text = new StringBuilder("[");
            for (var i = 0; names != null && ids != null && i < names.Length && i < ids.Length; i++)
                text.Append(i > 0 ? "," : "").Append(Automation.Extensions.Quote(ids[i] + " " + names[i]));
            return text.Append(']').ToString();
        }

        /// <summary>Which pad a joystick is, for the matching criteria (Rewired passes it back as the joystick's custom identifier).</summary>
        internal sealed class PadIdentity
        {
            public readonly PadFamily Family;
            public readonly int Slot;

            public PadIdentity(PadFamily family, int slot)
            {
                Family = family;
                Slot = slot;
            }
        }

        [Serializable]
        internal sealed class PadCriteria : HardwareJoystickMapCustomPlatformMap.MatchingCriteria
        {
            public int family;

            public override bool Matches(object customIdentifier) =>
                customIdentifier is PadIdentity identity && (int)identity.Family == family;

            public override object CreateInstance() => new PadCriteria();

            public override void DeepClone(object destination)
            {
                base.DeepClone(destination);
                ((PadCriteria)destination).family = family;
            }
        }

        [Serializable]
        internal sealed class PadPlatformMap : HardwareJoystickMapCustomPlatformMap<PadCriteria>
        {
            public override object CreateInstance() => new PadPlatformMap();
        }
    }
}
