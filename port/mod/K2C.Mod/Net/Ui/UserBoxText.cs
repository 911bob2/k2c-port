// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using Coatsink.Common;
using TMPro;
using UnityEngine;
using UnityEngine.UI;

namespace K2C.Mod.Net.Ui
{
    /// <summary>
    /// The game's pause-screen name box (<c>Menu.remoteUserPanel</c>) in the game's pixel font
    /// (docs/port/player-names.md): its two names are TextMeshPro texts in a smooth font, made
    /// for Steam names. Each gets a Unity text over it in the menu's font and size, as the
    /// network panel, the notices and the overlay draw names, in capitals; the game's own text
    /// stays where it is with its value (the router and <c>Session.SyncUserBox</c> keep setting
    /// it) and is drawn transparent. A letter the pixel font lacks is drawn by Unity from a
    /// system font, as in those other texts. Display only: nothing here is read by the game.
    /// </summary>
    internal static class UserBoxText
    {
        public const string PixelName = "K2C pixel name";

        private static Menu _menu;
        private static readonly Text[] Pixel = new Text[2];
        private static readonly TMP_Text[] Source = new TMP_Text[2];

        /// <summary>Each frame (SettingsRuntime, after the game's update): the pixel texts follow the game's.</summary>
        internal static void Tick()
        {
            if (!SingletonMonoBehaviour<Menu>.InstExists)
            {
                _menu = null;
                return;
            }
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            if (!ReferenceEquals(menu, _menu))
            {
                _menu = menu;
                Pixel[0] = Pixel[1] = null;
                Source[0] = Source[1] = null;
            }
            if (menu.remoteUserPanel == null || !menu.remoteUserPanel.gameObject.activeInHierarchy) return;
            Mirror(0, menu.localUserText);
            Mirror(1, menu.remoteUserText);
        }

        private static void Mirror(int slot, TMP_Text source)
        {
            if (source == null) return;
            var text = Pixel[slot];
            if (text == null || !ReferenceEquals(Source[slot], source))
            {
                text = Create(source);
                if (text == null) return; // no menu font yet: the game's text stays as it is
                Pixel[slot] = text;
                Source[slot] = source;
            }
            var shown = Display(source.text);
            if (text.text != shown) text.text = shown;
            // The game's text keeps its value and its place in the layout, drawn transparent.
            if (source.alpha > 0f) source.alpha = 0f;
        }

        /// <summary>What the box shows for a name: in capitals, as every name in the port's menus.</summary>
        public static string Display(string name) => (name ?? "").ToUpperInvariant();

        private static Text Create(TMP_Text source)
        {
            var font = K2C.Mod.Hud.HudNumbers.MenuFont(out var size);
            if (font == null) return null;
            var old = source.transform.Find(PixelName);
            if (old != null) UnityEngine.Object.Destroy(old.gameObject);
            var piece = new GameObject(PixelName, typeof(RectTransform));
            piece.transform.SetParent(source.transform, false);
            var rect = (RectTransform)piece.transform;
            rect.anchorMin = Vector2.zero;
            rect.anchorMax = Vector2.one;
            rect.pivot = new Vector2(0.5f, 0.5f);
            rect.offsetMin = rect.offsetMax = Vector2.zero;
            piece.AddComponent<LayoutElement>().ignoreLayout = true;
            var text = piece.AddComponent<Text>();
            text.font = font;
            text.fontSize = size;
            text.alignment = Alignment(source);
            text.horizontalOverflow = HorizontalWrapMode.Overflow;
            text.verticalOverflow = VerticalWrapMode.Overflow;
            text.supportRichText = false; // a name is shown as typed, never as markup
            text.raycastTarget = false;
            var colour = source.color;
            colour.a = 1f;
            text.color = colour;
            Trace.Log("names: the pause screen's name box drawn in " + font.name + " " + size);
            return text;
        }

        private static TextAnchor Alignment(TMP_Text source)
        {
            var name = source.alignment.ToString();
            return name.IndexOf("Left", StringComparison.Ordinal) >= 0 ? TextAnchor.MiddleLeft :
                   name.IndexOf("Right", StringComparison.Ordinal) >= 0 ? TextAnchor.MiddleRight : TextAnchor.MiddleCenter;
        }

        // ---- automation -----------------------------------------------------------------------------

        /// <summary>The pixel text of the local (slot 0) or other (slot 1) name, or null before the box was shown.</summary>
        public static Text PixelText(int slot)
        {
            var text = slot >= 0 && slot < Pixel.Length ? Pixel[slot] : null;
            return text != null ? text : null;
        }
    }
}
