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
    /// <summary>Looks of the text fields the port uses (the network panel's address field and its copies).</summary>
    internal static class Fields
    {
        /// <summary>Room between a field's frame and its text, in the field's own units, left and right.</summary>
        public const float TextInset = 4f;

        /// <summary>
        /// Keeps the typed text and the hint <paramref name="inset"/> units inside the field's
        /// left and right edges: the game's address field put a long address and the caret right
        /// on its frame. The caret follows the text's box (the field copies it there).
        /// </summary>
        public static void InsetText(InputField field, float inset = TextInset)
        {
            if (field == null) return;
            try
            {
                Inset(field.textComponent != null ? field.textComponent.rectTransform : null, inset);
                Inset(field.placeholder != null ? field.placeholder.rectTransform : null, inset);
            }
            catch (Exception error)
            {
                Trace.Once("ui.fields.inset." + field.name, "fields: " + field.name + " text not inset (" + error.Message + ")");
            }
        }

        private static void Inset(RectTransform rect, float inset)
        {
            if (rect == null) return;
            var parent = rect.parent as RectTransform;
            if (parent == null) return;
            // Horizontally stretched over the field, the vertical placement as it was.
            rect.anchorMin = new Vector2(0f, rect.anchorMin.y);
            rect.anchorMax = new Vector2(1f, rect.anchorMax.y);
            rect.offsetMin = new Vector2(inset, rect.offsetMin.y);
            rect.offsetMax = new Vector2(-inset, rect.offsetMax.y);
        }
    }
}
