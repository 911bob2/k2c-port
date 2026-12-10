// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System.Text;
using UnityEngine;
using UnityEngine.Events;
using UnityEngine.EventSystems;
using UnityEngine.UI;

namespace K2C.Mod.Android
{
    /// <summary>
    /// Log lines that describe the touch UI as the scene built it: which objects exist, whether
    /// they are active, where they are on screen (adb coordinates: origin top left) and what
    /// their UnityEvents call. Written once per object on Android touch devices only.
    /// </summary>
    public static class TouchDiagnostics
    {
        public static void DumpBiomeSelect(BiomeSelect self)
        {
            if (self == null) return;
            // One line per object: logcat cuts long messages.
            Trace.Once("touch.dump.biome", "biome select touch objects (as the scene built them):");
            Dump("touchSelectBiome", self._touchSelectBiomeButton);
            Dump("touchSelectDifficulty", self._touchSelectDifficultyButton);
            Dump("touchBackDifficulty", self._touchBackDifficultyButton);
            Dump("touchSelectSkin", self._touchSelectSkinButton);
            Dump("touchBackSkin", self._touchBackSkinButton);
            Dump("scrollBiome", self._scrollHandlerBiome != null ? self._scrollHandlerBiome.gameObject : null);
            Dump("scrollDifficulty", self._scrollHandlerDifficulty != null ? self._scrollHandlerDifficulty.gameObject : null);
            Dump("scrollSkin", self._scrollHandlerSkin != null ? self._scrollHandlerSkin.gameObject : null);
            Dump("selectBiome (key prompt)", self._selectBiomeButton);
        }

        private static void Dump(string label, GameObject gameObject)
        {
            Trace.Once("touch.dump." + label, "touch object " + Describe(label, gameObject).Trim());
        }

        public static void DumpInputModule()
        {
            var system = EventSystem.current;
            if (system == null) return;
            var module = system.currentInputModule;
            var text = "UI input module: " + (module != null ? module.GetType().FullName : "none");
            if (module is Rewired.Integration.UnityUI.RewiredStandaloneInputModule rewired)
                text += ", touch " + rewired.allowTouchInput + ", mouse " + rewired.allowMouseInput +
                        ", mouse with touch " + rewired.allowMouseInputIfTouchSupported;
            Trace.Once("touch.dump.module", text);
        }

        /// <summary>
        /// Device pixels per game screen pixel. On Android the game renders below the display's
        /// resolution (ScreenManager.IsMobile, Screen.SetResolution), and Unity reports touches and
        /// Screen.width in that reduced resolution; adb works in device pixels.
        /// </summary>
        public static float NativeScale
        {
            get
            {
                var native = Display.main != null ? Display.main.systemWidth : 0;
                return native > 0 && Screen.width > 0 ? native / (float)Screen.width : 1f;
            }
        }

        /// <summary>Screen rectangle of a UI object in adb coordinates (device pixels, x, y from the top left, w, h).</summary>
        public static Rect ScreenRect(GameObject gameObject)
        {
            var rect = GameScreenRect(gameObject);
            var scale = NativeScale;
            return new Rect(rect.x * scale, rect.y * scale, rect.width * scale, rect.height * scale);
        }

        private static Rect GameScreenRect(GameObject gameObject)
        {
            var rect = gameObject != null ? gameObject.transform as RectTransform : null;
            if (rect == null) return Rect.zero;
            var canvas = rect.GetComponentInParent<Canvas>();
            var camera = canvas != null && canvas.rootCanvas.renderMode != RenderMode.ScreenSpaceOverlay ? canvas.rootCanvas.worldCamera : null;
            var corners = new Vector3[4];
            rect.GetWorldCorners(corners);
            Vector2 min = new Vector2(float.MaxValue, float.MaxValue), max = new Vector2(float.MinValue, float.MinValue);
            foreach (var corner in corners)
            {
                var point = RectTransformUtility.WorldToScreenPoint(camera, corner);
                min = Vector2.Min(min, point);
                max = Vector2.Max(max, point);
            }
            return new Rect(min.x, Screen.height - max.y, max.x - min.x, max.y - min.y);
        }

        public static string Describe(string label, GameObject gameObject)
        {
            var text = new StringBuilder("  ").Append(label).Append(": ");
            if (gameObject == null) return text.Append("missing\n").ToString();
            text.Append(Path(gameObject.transform)).Append(gameObject.activeSelf ? " active" : " inactive");
            var rect = ScreenRect(gameObject);
            text.AppendFormat(" screen ({0:0},{1:0} {2:0}x{3:0})", rect.x, rect.y, rect.width, rect.height);
            foreach (var component in gameObject.GetComponents<Component>())
            {
                if (component == null || component is Transform) continue;
                text.Append(" [").Append(component.GetType().Name);
                if (component is Graphic graphic) text.Append(graphic.raycastTarget ? " raycast" : " no-raycast");
                if (component is Button button) Listeners(text, "click", button.onClick);
                if (component is ScrollHandler scroll)
                {
                    Listeners(text, "drag", scroll.onDrag);
                    Listeners(text, "end", scroll.onEndDrag);
                }
                if (component is EventTrigger trigger)
                    foreach (var entry in trigger.triggers) Listeners(text, entry.eventID.ToString(), entry.callback);
                text.Append(']');
            }
            return text.Append('\n').ToString();
        }

        private static void Listeners(StringBuilder text, string name, UnityEventBase unityEvent)
        {
            if (unityEvent == null) return;
            var count = unityEvent.GetPersistentEventCount();
            text.Append(' ').Append(name).Append('=');
            for (var i = 0; i < count; i++)
            {
                var target = unityEvent.GetPersistentTarget(i);
                text.Append(i > 0 ? "," : "").Append(target != null ? target.GetType().Name : "null").Append('.')
                    .Append(unityEvent.GetPersistentMethodName(i));
            }
            if (count == 0) text.Append("none");
        }

        private static string Path(Transform transform)
        {
            var path = transform.name;
            for (var parent = transform.parent; parent != null; parent = parent.parent) path = parent.name + "/" + path;
            return path;
        }
    }
}
