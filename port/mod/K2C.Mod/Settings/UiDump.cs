// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System.Collections.Generic;
using System.Text;
using UnityEngine;
using UnityEngine.UI;

namespace K2C.Mod.Settings
{
    /// <summary>A text listing of a UI subtree (names, state, layout, texts, listeners), for diagnostics.</summary>
    internal static class UiDump
    {
        public static void Walk(Transform transform, string path, List<string> lines, int depth, int maxLines = 600)
        {
            if (transform == null || lines.Count > maxLines || depth > 14) return;
            var name = path.Length == 0 ? transform.name : path + "/" + transform.name;
            var line = new StringBuilder(name).Append(transform.gameObject.activeSelf ? " [on]" : " [off]");
            if (transform is RectTransform rect)
                line.Append(" pos=").Append(rect.anchoredPosition.ToString("0")).Append(" size=").Append(rect.rect.size.ToString("0"));
            foreach (var component in transform.GetComponents<Component>())
            {
                if (component == null || component is Transform) continue;
                line.Append(' ').Append(component.GetType().Name);
                if (component is Text text)
                    line.Append("=\"").Append(text.text.Replace("\n", "\\n")).Append("\"(").Append(text.fontSize).Append(')').Append(Fit(text));
                if (component is Selectable selectable)
                    line.Append("{nav=").Append(selectable.navigation.mode).Append(" interactable=").Append(selectable.interactable).Append('}');
                if (component is Toggle toggle)
                    line.Append("{on=").Append(toggle.isOn).Append(" calls=").Append(Listeners(toggle.onValueChanged)).Append('}');
                if (component is Button button) line.Append("{calls=").Append(Listeners(button.onClick)).Append('}');
                if (component is CanvasGroup group) line.Append("{alpha=").Append(group.alpha.ToString("0.##")).Append('}');
                if (component is Canvas canvas) line.Append("{mode=").Append(canvas.renderMode).Append(" order=").Append(canvas.sortingOrder).Append('}');
            }
            lines.Add(line.ToString());
            foreach (Transform child in transform) Walk(child, name, lines, depth + 1, maxLines);
        }

        /// <summary>
        /// Whether a text fits its box: " want=(w,h) fits=yes|no" with the size the text needs
        /// (canvas units; a wrapping text at its box's width), "clipped" for a text the box cuts
        /// off on purpose (vertical truncation), and the letters its font lacks (Unity draws those
        /// from a system font).
        /// </summary>
        public static string Fit(Text text)
        {
            if (text == null || !text.isActiveAndEnabled || string.IsNullOrEmpty(text.text)) return "";
            var box = text.rectTransform.rect.size;
            var width = text.preferredWidth;
            var height = text.preferredHeight;
            var wide = text.horizontalOverflow == HorizontalWrapMode.Overflow && width > box.x + 0.5f;
            var tall = height > box.y + 0.5f;
            var fits = !wide && (!tall || text.verticalOverflow == VerticalWrapMode.Truncate);
            var line = new StringBuilder(" want=(").Append(width.ToString("0")).Append(',').Append(height.ToString("0")).Append(") fits=")
                .Append(fits ? (tall ? "clipped" : "yes") : "no");
            var missing = Missing(text.font, text.text);
            if (missing.Length > 0) line.Append(" missing=\"").Append(missing).Append('"');
            return line.ToString();
        }

        /// <summary>The letters of <paramref name="value"/> that <paramref name="font"/> has no glyph for (blanks aside).</summary>
        public static string Missing(Font font, string value)
        {
            if (font == null || string.IsNullOrEmpty(value)) return "";
            var missing = new StringBuilder();
            foreach (var c in value)
                if (!char.IsWhiteSpace(c) && !font.HasCharacter(c) && missing.ToString().IndexOf(c) < 0) missing.Append(c);
            return missing.ToString();
        }

        public static string Listeners(UnityEngine.Events.UnityEventBase unityEvent)
        {
            var names = new List<string>();
            for (var n = 0; n < unityEvent.GetPersistentEventCount(); n++)
            {
                var target = unityEvent.GetPersistentTarget(n);
                names.Add((target != null ? target.GetType().Name : "null") + "." + unityEvent.GetPersistentMethodName(n));
            }
            return "[" + string.Join(",", names) + "]";
        }
    }
}
