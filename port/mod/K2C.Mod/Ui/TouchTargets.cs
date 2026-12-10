// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using UnityEngine;
using UnityEngine.UI;

namespace K2C.Mod.Ui
{
    /// <summary>
    /// Larger touch targets for small controls without changing their looks or the layout: an
    /// invisible image under the control, reaching past its edges, takes the taps and hands them
    /// to the control (Unity sends a press to the first handler among the hit object's parents).
    /// Android asks for 48 dp; the network panel's field and buttons are about 30 dp high on a
    /// phone, its toggle box about 28 dp.
    /// </summary>
    internal static class TouchTargets
    {
        public const string HitName = "K2C Hit Area";
        public const float TargetDp = 48f;

        /// <summary>The most the area reaches past an edge, in the control's own units (keeps it off its neighbours).</summary>
        public const float MaxReach = 8f;

        /// <summary>Adds (or sizes again) the hit area of <paramref name="control"/>; its reach in units, or zero.</summary>
        public static Vector2 Enlarge(Selectable control, float maxReachX = MaxReach, float maxReachY = MaxReach)
        {
            if (control == null) return Vector2.zero;
            try
            {
                var rect = (RectTransform)control.transform;
                var size = rect.rect.size;
                var pixelsPerUnit = PixelsPerUnit(rect);
                if (size.y < 1f || pixelsPerUnit <= 0f) return Vector2.zero;
                var wanted = TargetDp * ScreenDpi / 160f / pixelsPerUnit; // units
                var reach = new Vector2(Mathf.Clamp((wanted - size.x) * 0.5f, 0f, maxReachX),
                                        Mathf.Clamp((wanted - size.y) * 0.5f, 0f, maxReachY));
                var hit = rect.Find(HitName) as RectTransform;
                if (hit == null)
                {
                    var gameObject = new GameObject(HitName, typeof(RectTransform), typeof(CanvasRenderer), typeof(Image), typeof(LayoutElement));
                    hit = (RectTransform)gameObject.transform;
                    hit.SetParent(rect, false);
                    hit.SetAsFirstSibling(); // drawn first: under the control's own art
                    gameObject.GetComponent<LayoutElement>().ignoreLayout = true;
                    var image = gameObject.GetComponent<Image>();
                    image.color = new Color(0f, 0f, 0f, 0f);
                    image.raycastTarget = true;
                }
                hit.anchorMin = Vector2.zero;
                hit.anchorMax = Vector2.one;
                hit.pivot = new Vector2(0.5f, 0.5f);
                hit.offsetMin = -reach;
                hit.offsetMax = reach;
                return reach;
            }
            catch (Exception error)
            {
                Trace.Once("touch.targets." + control.name, "touch targets: " + control.name + " not enlarged (" + error.Message + ")");
                return Vector2.zero;
            }
        }

        /// <summary>
        /// The screen's density in dots per inch as the touch rules count it: Unity's on Android
        /// (160 when it reports none); in a browser the density of the canvas's drawing buffer
        /// (Browser.WebDevice.CanvasDpi), since Unity there reports 96 times the canvas scale
        /// whatever the phone, and the controls are measured in drawing-buffer pixels.
        /// </summary>
        public static float ScreenDpi
        {
            get
            {
                var dpi = Browser.WebPage.IsWeb ? Browser.WebDevice.CanvasDpi : Screen.dpi;
                return dpi > 0f ? dpi : 160f;
            }
        }

        /// <summary>Screen pixels per unit of <paramref name="rect"/> (the menu canvas is drawn by a camera).</summary>
        public static float PixelsPerUnit(RectTransform rect)
        {
            var canvas = rect.GetComponentInParent<Canvas>();
            var root = canvas != null ? canvas.rootCanvas : null;
            var camera = root != null && root.renderMode != RenderMode.ScreenSpaceOverlay ? root.worldCamera : null;
            var corners = new Vector3[4];
            rect.GetWorldCorners(corners);
            var bottom = RectTransformUtility.WorldToScreenPoint(camera, corners[0]);
            var top = RectTransformUtility.WorldToScreenPoint(camera, corners[1]);
            var height = rect.rect.height;
            return height > 0f ? Mathf.Abs(top.y - bottom.y) / height : 0f;
        }

        /// <summary>The control's hit area in screen pixels, or null when it has none (automation).</summary>
        public static Rect? HitRect(Selectable control)
        {
            var hit = control != null ? control.transform.Find(HitName) as RectTransform : null;
            if (hit == null) return null;
            var canvas = hit.GetComponentInParent<Canvas>();
            var root = canvas != null ? canvas.rootCanvas : null;
            var camera = root != null && root.renderMode != RenderMode.ScreenSpaceOverlay ? root.worldCamera : null;
            var corners = new Vector3[4];
            hit.GetWorldCorners(corners);
            var a = RectTransformUtility.WorldToScreenPoint(camera, corners[0]);
            var b = RectTransformUtility.WorldToScreenPoint(camera, corners[2]);
            return Rect.MinMaxRect(Mathf.Min(a.x, b.x), Mathf.Min(a.y, b.y), Mathf.Max(a.x, b.x), Mathf.Max(a.y, b.y));
        }
    }
}
