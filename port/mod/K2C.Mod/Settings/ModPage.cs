// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using Coatsink.Common;
using K2C.Mod.Hud;
using K2C.Mod.Ui;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.UI;

namespace K2C.Mod.Settings
{
    /// <summary>
    /// The "Mod" page of the options menu. A MOD button sits in the options panel's CONTROLS row
    /// (in the row's empty left slot); it opens a page built from a copy of the options panel
    /// itself, with one row per registered <see cref="ModSettings"/> entry: a toggle row (a copy
    /// of TUTORIALS) or a choice row with arrows (a copy of ZOOM), then a line with the selected
    /// entry's description. The page works like the game's own sub-panels: it takes one level of
    /// the menu's depth, so BACK, the cancel input and closing the menu close it, and touch,
    /// mouse, keyboard and pad use the copied controls the way they use the originals.
    /// More entries than the panel holds scroll (<see cref="PageLayout"/>): the rows that fit are
    /// shown, the window follows the selection, and arrow markers beside the first and last
    /// shown rows say that more is above or below and scroll a page when tapped.
    /// </summary>
    internal static class ModPage
    {
        public const string ButtonName = "K2C_ModButton";
        public const string RowPrefix = "K2C_Mod_";
        public const string MoreAboveName = "K2C_Mod_MoreAbove";
        public const string MoreBelowName = "K2C_Mod_MoreBelow";
        private const float FadeTime = 0.2f;

        /// <summary>The selected row's label: the orange of the game's buttons (190, 110, 53), lightened to read on the panel.</summary>
        public static readonly Color32 Highlight = new Color32(240, 160, 90, 255);

        private sealed class Row
        {
            public ModSettings.Entry Entry;
            public GameObject GameObject;
            public Text Label;
            public Text Value;
            public Toggle Toggle;
            public Button Left;
            public Button Right;
            /// <summary>A text entry's field (a copy of the network panel's address field).</summary>
            public InputField Field;
            /// <summary>Hides the row while it is outside the window (drawn transparent, takes no taps).</summary>
            public CanvasGroup Group;
            /// <summary>In the window: drawn and taking taps.</summary>
            public bool Shown = true;
            public Color LabelColour = Color.white;
            public Selectable Primary => Toggle != null ? (Selectable)Toggle : Field != null ? Field : Right;
        }

        private static Menu _menu;
        private static bool _failed;
        private static Button _button;
        private static CanvasGroup _overlay;
        private static Transform _rows;
        private static Button _back;
        private static Text _description;
        private static Text _version;
        private static GameObject _gap; // between the description and the build's line
        private static GameObject _toggleTemplate;
        private static GameObject _choiceTemplate;
        private static GameObject _textTemplate;
        private static float _rowHeight = 22f;
        // The copied options panel (the backdrop with its frame) and the column's layout.
        private static RectTransform _panel;
        private static VerticalLayoutGroup _column;
        // The window over the visible rows: the first shown and how many the panel holds.
        private static int _first;
        private static int _capacity = 1;
        private static string _followedKey = "";
        private static Button _moreAbove;
        private static Button _moreBelow;
        private static readonly List<Row> Rows = new List<Row>();
        private static int _revision = -1;
        private static string _visibleSignature = "";
        // The page's row: the one lit and described. Followed from the event system's selection
        // while that is on the page (a row's control: that row; BACK: none), and set by taps and
        // presses; a touch or a mouse move leaves the event system with nothing selected (the
        // game's Menu.OnPointerExit and its mouse-move rule), and the row stays (Track).
        private static Row _row;
        private const float RefreshInterval = 0.25f;
        private static float _nextRefresh;
        private static int _seenRefresh = -1;

        // Open state: the menu depth the page holds, and the fade.
        private static int _depth;
        private static bool _open;
        private static bool _closing;
        private static float _fade;
        private static int _opens;

        /// <summary>The MOD button exists in the current menu.</summary>
        public static bool Ready => _menu != null && _button != null && _overlay != null && SingletonMonoBehaviour<Menu>.InstExists &&
                                    ReferenceEquals(SingletonMonoBehaviour<Menu>.Inst, _menu);

        /// <summary>The page is shown and takes input (faded in, not closing).</summary>
        public static bool IsOpen => _open && !_closing && _overlay != null && _overlay.interactable;

        /// <summary>The page is fading in or out.</summary>
        public static bool Fading => _open && (_closing || _fade < 1f);

        public static int OpenCount => _opens;

        public static Button ModButton => _button;

        public static Button BackButton => _back;

        public static string DescriptionText => _description != null ? _description.text : "";

        /// <summary>The page's last line: what this build is called, game version, dash, patch version.</summary>
        public static string VersionText => _version != null ? _version.text : "";

        // ---- per frame ---------------------------------------------------------------------------

        internal static void Tick()
        {
            if (!SingletonMonoBehaviour<Menu>.InstExists)
            {
                Forget();
                return;
            }
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            if (!ReferenceEquals(menu, _menu))
            {
                Forget();
                _menu = menu;
                if (!TrySetup(menu)) _menu = null;
            }
            if (_overlay == null) return;
            if (_revision != ModSettings.Revision) Rebuild();
            if (_open) Run(menu);
        }

        private static void Forget()
        {
            _menu = null;
            _button = null;
            _overlay = null;
            _rows = null;
            _back = null;
            _description = null;
            _version = null;
            _gap = null;
            _panel = null;
            _column = null;
            _moreAbove = _moreBelow = null;
            _first = 0;
            _followedKey = "";
            _row = null;
            Rows.Clear();
            _open = _closing = false;
            _revision = -1;
        }

        // ---- building --------------------------------------------------------------------------

        private static bool TrySetup(Menu menu)
        {
            if (_failed) return false;
            var options = menu.optionsPanel;
            var controls = FindControlsButton(options);
            if (options == null || controls == null || menu.tutorialToggle == null || menu.zoomButtonLeft == null) return false;
            try
            {
                _button = CreateButton(controls);
                _overlay = CreateOverlay(menu, options);
                AddToMenuSelection(menu);
                _revision = -1;
                Rebuild();
                Trace.Log("mod page: MOD button and page set up (" + Rows.Count + " entries)");
                return true;
            }
            catch (Exception error)
            {
                _failed = true; // a menu that does not look as expected: leave it alone
                Debug.LogWarning("[K2C] mod page: setup failed: " + error);
                if (_button != null) UnityEngine.Object.Destroy(_button.gameObject);
                if (_overlay != null) UnityEngine.Object.Destroy(_overlay.gameObject);
                _button = null;
                _overlay = null;
                return false;
            }
        }

        // The options panel's CONTROLS button: the one whose click calls Menu.OnButtonControls.
        private static Button FindControlsButton(CanvasGroup options)
        {
            if (options == null) return null;
            foreach (var button in options.GetComponentsInChildren<Button>(true))
                for (var n = 0; n < button.onClick.GetPersistentEventCount(); n++)
                    if (button.onClick.GetPersistentMethodName(n) == "OnButtonControls") return button;
            return null;
        }

        // A copy of CONTROLS in the empty left slot of its row.
        private static Button CreateButton(Button controls)
        {
            var row = controls.transform.parent;
            var copy = Copy(controls.gameObject, row);
            copy.name = ButtonName;
            var spacer = FirstSpacer(row, controls.transform);
            if (spacer != null)
            {
                copy.transform.SetSiblingIndex(spacer.GetSiblingIndex());
                spacer.gameObject.SetActive(false);
            }
            else copy.transform.SetSiblingIndex(controls.transform.GetSiblingIndex());
            var button = copy.GetComponent<Button>();
            button.onClick = new Button.ButtonClickedEvent();
            button.onClick.AddListener(Open);
            SetText(copy.GetComponentInChildren<Text>(true), "MOD");
            var nav = controls.navigation;
            var mine = nav;
            mine.selectOnLeft = null;
            mine.selectOnRight = controls;
            button.navigation = mine;
            nav.selectOnLeft = button;
            controls.navigation = nav;
            copy.SetActive(true);
            return button;
        }

        // A child of the row that only takes room (no graphic, no control), as the CONTROLS row's "Alignment".
        private static Transform FirstSpacer(Transform row, Transform except)
        {
            foreach (Transform child in row)
            {
                if (child == except || !child.gameObject.activeSelf) continue;
                if (child.GetComponentInChildren<Selectable>(true) != null || child.GetComponentInChildren<Graphic>(true) != null) continue;
                return child;
            }
            return null;
        }

        // A copy of the whole options overlay (backdrop, panel, BACK), emptied, next to the original.
        private static CanvasGroup CreateOverlay(Menu menu, CanvasGroup options)
        {
            var copy = Copy(options.gameObject, options.transform.parent);
            copy.name = "K2C Mod Overlay";
            copy.transform.SetSiblingIndex(options.transform.GetSiblingIndex() + 1);

            // Templates: the counterparts of the menu's TUTORIALS toggle and ZOOM row, and a label.
            var toggleRow = Counterpart(options.transform, copy.transform, menu.tutorialToggle.transform);
            var choiceRow = Counterpart(options.transform, copy.transform, menu.zoomButtonLeft.transform)?.parent?.parent;
            if (toggleRow == null || choiceRow == null) throw new InvalidOperationException("options rows not found in the copy");
            _rows = toggleRow.parent;
            _panel = _rows.parent as RectTransform;
            _rowHeight = Mathf.Max(16f, ((RectTransform)toggleRow).rect.height);
            var holder = new GameObject("K2C templates");
            holder.SetActive(false);
            holder.transform.SetParent(copy.transform, false);
            toggleRow.SetParent(holder.transform, false);
            choiceRow.SetParent(holder.transform, false);
            _toggleTemplate = toggleRow.gameObject;
            _choiceTemplate = choiceRow.gameObject;
            _textTemplate = toggleRow.GetComponentInChildren<Text>(true).gameObject;
            for (var n = _rows.childCount - 1; n >= 0; n--) UnityEngine.Object.DestroyImmediate(_rows.GetChild(n).gameObject);
            // The options panel's rows fill its height; the page's fewer rows keep their own height, from the top.
            var layout = _rows.GetComponent<VerticalLayoutGroup>();
            if (layout != null)
            {
                layout.childForceExpandHeight = false;
                layout.childAlignment = TextAnchor.UpperCenter;
            }
            _column = layout;

            // The game's controls in the copy keep only their looks: no menu calls, no localisation.
            foreach (var localized in copy.GetComponentsInChildren<LocalizedText>(true)) UnityEngine.Object.DestroyImmediate(localized);
            foreach (var button in copy.GetComponentsInChildren<Button>(true))
            {
                if (Calls(button.onClick, "HideOne") || Calls(button.onClick, "OnButtonHideCurrentPanel"))
                {
                    _back = button;
                    continue;
                }
                button.onClick = new Button.ButtonClickedEvent();
            }
            foreach (var toggle in copy.GetComponentsInChildren<Toggle>(true)) toggle.onValueChanged = new Toggle.ToggleEvent();

            _description = CreateTextRow("K2C_Mod_Description", 3);
            // Its last line sits on the line's bottom, so the gap to the build's line below is
            // the same at one, two and three lines (PageLayout.DescriptionGap).
            _description.alignment = TextAnchor.LowerCenter;
            _gap = new GameObject("K2C_Mod_Gap", typeof(RectTransform), typeof(LayoutElement));
            _gap.transform.SetParent(_rows, false);
            var gap = _gap.GetComponent<LayoutElement>();
            // The column's spacing comes on both sides of it (-0.5 in the game's options panel).
            gap.minHeight = gap.preferredHeight = PageLayout.GapRowHeight(_column != null ? _column.spacing : 0f);
            // What to tell somebody who asks which build this is, and what the patcher compares.
            _version = CreateTextRow("K2C_Mod_Version", 1);
            _version.alignment = TextAnchor.MiddleCenter;
            _version.text = Display("K2C Port " + ModEnv.GamePatch);

            // The scroll markers: copies of the ZOOM row's left arrow, turned to point up and down.
            Button arrow = null;
            foreach (var button in choiceRow.GetComponentsInChildren<Button>(true))
            {
                var key = button.GetComponent<HorizontalArrowKey>();
                if (arrow == null || (key != null && key.direction == HorizontalArrowKey.Direction.Left)) arrow = button;
            }
            if (arrow != null)
            {
                _moreAbove = CreateMarker(arrow, MoreAboveName, -1);
                _moreBelow = CreateMarker(arrow, MoreBelowName, +1);
            }
            if (_panel != null && _panel.GetComponent<Wheel>() == null) _panel.gameObject.AddComponent<Wheel>();

            var group = copy.GetComponent<CanvasGroup>();
            group.alpha = 0f;
            group.interactable = false;
            copy.SetActive(false);
            return group;
        }

        private static Transform Counterpart(Transform original, Transform copy, Transform target)
        {
            var path = new List<int>();
            for (var at = target; at != null && at != original; at = at.parent) path.Add(at.GetSiblingIndex());
            var found = copy;
            for (var n = path.Count - 1; n >= 0 && found != null; n--)
                found = path[n] < found.childCount ? found.GetChild(path[n]) : null;
            return found;
        }

        private static bool Calls(UnityEngine.Events.UnityEventBase unityEvent, string method)
        {
            for (var n = 0; n < unityEvent.GetPersistentEventCount(); n++)
                if (unityEvent.GetPersistentMethodName(n) == method) return true;
            return false;
        }

        // Copied under an inactive holder so that none of the copy's scripts wake before it is ready.
        private static GameObject Copy(GameObject original, Transform parent)
        {
            var holder = new GameObject("K2C holder");
            holder.SetActive(false);
            holder.transform.SetParent(parent, false);
            var copy = UnityEngine.Object.Instantiate(original, holder.transform, false);
            copy.SetActive(false);
            copy.transform.SetParent(parent, false);
            UnityEngine.Object.Destroy(holder);
            foreach (var localized in copy.GetComponentsInChildren<LocalizedText>(true)) UnityEngine.Object.DestroyImmediate(localized);
            return copy;
        }

        // A full-width row with one wrapping text line, for the title and the description.
        private static Text CreateTextRow(string name, int lines)
        {
            var row = new GameObject(name, typeof(RectTransform), typeof(LayoutElement));
            row.transform.SetParent(_rows, false);
            var text = UnityEngine.Object.Instantiate(_textTemplate, row.transform, false).GetComponent<Text>();
            var rect = (RectTransform)text.transform;
            rect.anchorMin = Vector2.zero;
            rect.anchorMax = Vector2.one;
            rect.offsetMin = rect.offsetMax = Vector2.zero;
            text.raycastTarget = false;
            text.horizontalOverflow = HorizontalWrapMode.Wrap;
            text.verticalOverflow = VerticalWrapMode.Overflow;
            text.text = "";
            text.gameObject.SetActive(true);
            var layout = row.GetComponent<LayoutElement>();
            layout.minHeight = layout.preferredHeight = Mathf.Max(10f, text.fontSize * 1.4f) * lines;
            layout.preferredWidth = ((RectTransform)_toggleTemplate.transform).rect.width;
            return text;
        }

        // A scroll marker: the arrow button turned to point up (direction -1) or down, beside the
        // rows in the panel's right margin, outside the column's layout and the pad's path (a pad
        // and the keys scroll by moving the selection). A tap scrolls a page.
        private static Button CreateMarker(Button arrow, string name, int direction)
        {
            var copy = UnityEngine.Object.Instantiate(arrow.gameObject, _rows, false);
            copy.name = name;
            // Only Unity's own UI behaviours stay: no arrow-key presses, no menu handlers.
            var behaviours = copy.GetComponentsInChildren<MonoBehaviour>(true);
            for (var n = behaviours.Length - 1; n >= 0; n--)
            {
                var space = behaviours[n] != null ? behaviours[n].GetType().Namespace ?? "" : "";
                if (behaviours[n] != null && space != "UnityEngine.UI") UnityEngine.Object.DestroyImmediate(behaviours[n]);
            }
            var layout = copy.GetComponent<LayoutElement>() ?? copy.AddComponent<LayoutElement>();
            layout.ignoreLayout = true;
            var rect = (RectTransform)copy.transform;
            rect.anchorMin = rect.anchorMax = new Vector2(0.5f, 0.5f);
            rect.pivot = new Vector2(0.5f, 0.5f);
            rect.localScale = Vector3.one;
            rect.localRotation = Quaternion.Euler(0f, 0f, direction < 0 ? -90f : 90f); // the left arrow turned up or down
            var button = copy.GetComponent<Button>();
            button.onClick = new Button.ButtonClickedEvent();
            var rows = direction;
            button.onClick.AddListener(() => ScrollBy(rows * PageLayout.Page(_capacity), true));
            button.navigation = new Navigation { mode = Navigation.Mode.None };
            copy.SetActive(false);
            return button;
        }

        /// <summary>The mouse wheel over the panel scrolls the rows, a row a notch.</summary>
        internal sealed class Wheel : MonoBehaviour, IScrollHandler
        {
            public void OnScroll(PointerEventData eventData)
            {
                var notch = eventData != null ? eventData.scrollDelta.y : 0f;
                if (Mathf.Abs(notch) < 0.01f) return;
                ScrollBy(notch > 0f ? -1 : 1, false);
            }
        }

        // ---- the window over the rows ----------------------------------------------------------

        private static List<Row> VisibleRows() => Rows.FindAll(row => row.GameObject != null && row.GameObject.activeSelf);

        /// <summary>A rectangle of <paramref name="target"/> in the units of <paramref name="space"/>.</summary>
        private static Box BoxIn(RectTransform target, Transform space)
        {
            var corners = new Vector3[4];
            target.GetWorldCorners(corners);
            var a = space.InverseTransformPoint(corners[0]);
            var b = space.InverseTransformPoint(corners[2]);
            return new Box(Mathf.Min(a.x, b.x), Mathf.Min(a.y, b.y), Mathf.Abs(b.x - a.x), Mathf.Abs(b.y - a.y));
        }

        /// <summary>The panel inside its frame, in the units of <paramref name="space"/>.</summary>
        private static Box Inside(Transform space)
        {
            if (_panel == null) return new Box();
            var outer = BoxIn(_panel, space);
            var inset = PageLayout.PanelInset * (outer.H / Mathf.Max(1f, _panel.rect.height));
            return new Box(outer.X + inset, outer.Y + inset, outer.W - 2f * inset, outer.H - 2f * inset);
        }

        // How many rows the panel holds under the column's top, with the description (as tall as
        // the tallest description) and the build's line below them. The panel's units are the
        // same at every screen shape (the canvas grows around it), so this is too.
        private static void UpdateCapacity()
        {
            if (_rows == null || _panel == null) return;
            var column = (RectTransform)_rows;
            var space = column.rect.yMax - Inside(_rows).Y;
            var spacing = _column != null ? _column.spacing : 0f;
            var padding = _column != null ? _column.padding.top : 0;
            var fixedHeight = padding + DescriptionRowHeight + spacing + (_gap != null ? PageLayout.GapRowHeight(spacing) + spacing : 0f) +
                              VersionRowHeight + spacing;
            var capacity = PageLayout.Capacity(space, _rowHeight, spacing, fixedHeight);
            if (capacity != _capacity) Trace.Log("mod page: room for " + capacity + " rows (" + space.ToString("0.#") + " units under the column's top)");
            _capacity = capacity;
        }

        private static float VersionRowHeight
        {
            get
            {
                var layout = _version != null ? _version.transform.parent.GetComponent<LayoutElement>() : null;
                return layout != null ? layout.preferredHeight : 0f;
            }
        }

        // The window follows the selection (a pad, the arrow keys, a page action): a selected row
        // outside it comes in with a row beyond it; a shown row selected by a tap leaves it as it is.
        private static void Follow(bool force)
        {
            if (_rows == null) return;
            var selected = Selected();
            var key = selected != null ? selected.Entry.Key : "";
            if (!force && key == _followedKey && (selected == null || selected.Shown)) return;
            _followedKey = key;
            var visible = VisibleRows();
            var first = PageLayout.Follow(_first, visible.Count, _capacity, selected != null ? visible.IndexOf(selected) : -1);
            if (!force && first == _first && (selected == null || selected.Shown)) return;
            _first = first;
            ApplyWindow(visible);
        }

        // A marker or the wheel: the window moves, the selection stays if it is still shown, else
        // goes to the shown row nearest to it.
        private static void ScrollBy(int rows, bool sound)
        {
            if (!IsOpen) return;
            var visible = VisibleRows();
            var first = PageLayout.Scroll(_first, visible.Count, _capacity, rows);
            if (first == _first) return;
            if (sound) PlayPress();
            _first = first;
            var selected = Selected();
            var index = selected != null ? visible.IndexOf(selected) : -1;
            var keep = PageLayout.KeepSelection(_first, visible.Count, _capacity, index);
            if (keep >= 0 && keep != index)
            {
                _row = visible[keep];
                // The event system follows only while it has a row (a wheel under a pad or keys
                // user); after a touch it keeps nothing selected, as the game's menus leave it.
                var system = EventSystem.current;
                var current = system != null ? system.currentSelectedGameObject : null;
                if (current != null && _row.Primary != null && current.transform.IsChildOf(_overlay.transform) &&
                    (_back == null || current != _back.gameObject))
                    system.SetSelectedGameObject(_row.Primary.gameObject);
            }
            ApplyWindow(visible);
            ShowDescription();
        }

        private static void ApplyWindow(List<Row> visible)
        {
            _first = PageLayout.Window(_first, visible.Count, _capacity, -1);
            var shown = PageLayout.Shown(visible.Count, _capacity);
            for (var n = 0; n < visible.Count; n++) SetShown(visible[n], n >= _first && n < _first + shown);
            foreach (var row in Rows)
                if (row.GameObject != null && !row.GameObject.activeSelf) SetShown(row, true); // shown again in the window when it comes back
            if (_rows is RectTransform column && column.gameObject.activeInHierarchy) LayoutRebuilder.ForceRebuildLayoutImmediate(column);
            PlaceMarker(_moreAbove, PageLayout.MoreAbove(_first, visible.Count, _capacity), shown > 0 ? visible[_first] : null);
            PlaceMarker(_moreBelow, PageLayout.MoreBelow(_first, visible.Count, _capacity), shown > 0 ? visible[_first + shown - 1] : null);
        }

        private static void SetShown(Row row, bool shown)
        {
            if (row.Group == null) row.Group = row.GameObject.GetComponent<CanvasGroup>() ?? row.GameObject.AddComponent<CanvasGroup>();
            row.Shown = shown;
            row.Group.alpha = shown ? 1f : 0f;
            row.Group.blocksRaycasts = shown;
            var layout = row.GameObject.GetComponent<LayoutElement>();
            if (layout != null && layout.ignoreLayout == shown) layout.ignoreLayout = !shown;
        }

        // A marker beside the first (above) or last (below) shown row, in the margin right of the
        // rows, inside the panel's frame.
        private static void PlaceMarker(Button marker, bool on, Row beside)
        {
            if (marker == null) return;
            if (!on || beside == null)
            {
                if (marker.gameObject.activeSelf) marker.gameObject.SetActive(false);
                return;
            }
            var row = BoxIn((RectTransform)beside.GameObject.transform, _rows);
            var inside = Inside(_rows);
            var rect = (RectTransform)marker.transform;
            var half = Mathf.Max(rect.rect.width, rect.rect.height) * 0.5f;
            var x = Mathf.Min(row.XMax + 6f + half, inside.XMax - half - 1f);
            rect.localPosition = new Vector3(x, row.CenterY, 0f);
            if (!marker.gameObject.activeSelf) marker.gameObject.SetActive(true);
            TouchTargets.Enlarge(marker, 6f, 6f);
        }

        // The rows, from the registry: rebuilt when an entry is registered or replaced.
        private static void Rebuild()
        {
            _revision = ModSettings.Revision;
            // What was selected, by its key: an entry registered again (the zoom's choices change
            // with the screen's size, so a resize or full screen rebuilds the page) leaves the
            // selection, the description and the arrow keys where they were.
            var system = EventSystem.current;
            var selected = system != null ? system.currentSelectedGameObject : null;
            string selectedKey = null;
            var selectedLeft = false;
            foreach (var row in Rows)
                if (selected != null && row.GameObject != null && selected.transform.IsChildOf(row.GameObject.transform))
                {
                    selectedKey = row.Entry.Key;
                    selectedLeft = row.Left != null && selected == row.Left.gameObject;
                }
            var lastKey = _row != null ? _row.Entry.Key : null;
            foreach (var row in Rows) UnityEngine.Object.DestroyImmediate(row.GameObject);
            Rows.Clear();
            _row = null;
            var index = 0;
            foreach (var entry in ModSettings.Entries)
            {
                var row = entry.IsToggle ? CreateToggleRow(entry) : entry.Kind == ModSettings.EntryKind.Text ? CreateFieldRow(entry) : CreateChoiceRow(entry);
                row.GameObject.transform.SetSiblingIndex(index++);
                // The options panel's height, not a share of the page's.
                var layout = row.GameObject.GetComponent<LayoutElement>() ?? row.GameObject.AddComponent<LayoutElement>();
                layout.flexibleHeight = 0f;
                layout.minHeight = layout.preferredHeight = _rowHeight;
                Rows.Add(row);
            }
            _description.transform.parent.SetAsLastSibling();
            if (_gap != null) _gap.transform.SetAsLastSibling();
            if (_version != null) _version.transform.parent.SetAsLastSibling();
            FitDescription();
            UpdateCapacity();
            _visibleSignature = "";
            if (lastKey != null) _row = Rows.Find(row => row.Entry.Key == lastKey);
            Refresh();
            if (selectedKey == null || system == null)
            {
                Follow(true);
                return;
            }
            var again = Rows.Find(row => row.Entry.Key == selectedKey);
            if (again != null && again.GameObject.activeSelf)
            {
                var control = selectedLeft && again.Left != null ? again.Left : again.Primary;
                system.SetSelectedGameObject(control != null ? control.gameObject : null);
            }
            else
            {
                // The entry is gone or hidden now: the first row, as when the page opens.
                var first = Rows.Find(row => row.GameObject.activeSelf);
                system.SetSelectedGameObject(first != null ? first.Primary.gameObject : _back != null ? _back.gameObject : null);
            }
            Follow(true);
            Trace.Log("mod page: rows built again; the selection stays on " + selectedKey);
        }

        // The description row is as tall as the longest registered description needs at the
        // row's width, so that none runs into the next row or out of the panel (at every
        // aspect ratio: the panel's units do not change with the screen's shape). Measured at the
        // width the column gives the row, not at the text's size before the first layout (a
        // new row is 100 units wide until then, which made the line 70 units tall, not 30).
        private static void FitDescription()
        {
            if (_description == null) return;
            var layout = _description.transform.parent.GetComponent<LayoutElement>();
            if (layout == null) return;
            var tallest = Mathf.Max(10f, _description.fontSize * 1.4f);
            foreach (var entry in ModSettings.Entries) tallest = Mathf.Max(tallest, DescriptionHeight(entry.Description));
            layout.minHeight = layout.preferredHeight = Mathf.Ceil(tallest);
        }

        /// <summary>The width the description row gives its text (canvas units).</summary>
        public static float DescriptionWidth
        {
            get
            {
                if (_description == null) return 0f;
                var layout = _description.transform.parent.GetComponent<LayoutElement>();
                if (layout != null && layout.preferredWidth > 1f) return layout.preferredWidth;
                return _description.rectTransform.rect.width;
            }
        }

        /// <summary>The height a description takes in the description row (canvas units).</summary>
        public static float DescriptionHeight(string description)
        {
            if (_description == null) return 0f;
            var settings = _description.GetGenerationSettings(new Vector2(DescriptionWidth, 0f));
            settings.scaleFactor = 1f;
            return _description.cachedTextGeneratorForLayout.GetPreferredHeight(Display(description), settings);
        }

        /// <summary>The description row's height (canvas units).</summary>
        public static float DescriptionRowHeight
        {
            get
            {
                var layout = _description != null ? _description.transform.parent.GetComponent<LayoutElement>() : null;
                return layout != null ? layout.preferredHeight : 0f;
            }
        }

        private static Row CreateToggleRow(ModSettings.Entry entry)
        {
            var copy = UnityEngine.Object.Instantiate(_toggleTemplate, _rows, false);
            copy.name = RowPrefix + entry.Key;
            var row = new Row { Entry = entry, GameObject = copy, Toggle = copy.GetComponent<Toggle>() };
            FindTexts(row);
            var key = entry.Key;
            row.Toggle.onValueChanged = new Toggle.ToggleEvent();
            row.Toggle.onValueChanged.AddListener(on => Changed(key, on ? 1 : 0));
            // The whole row takes the tap (in the game's row only the label and the box do, and a
            // tap between them is lost): an invisible graphic over the row.
            if (copy.GetComponent<Graphic>() == null)
            {
                var hit = copy.AddComponent<Image>();
                hit.color = new Color(0f, 0f, 0f, 0f);
            }
            copy.SetActive(true);
            return row;
        }

        private static Row CreateChoiceRow(ModSettings.Entry entry)
        {
            var copy = UnityEngine.Object.Instantiate(_choiceTemplate, _rows, false);
            copy.name = RowPrefix + entry.Key;
            var row = new Row { Entry = entry, GameObject = copy };
            var buttons = copy.GetComponentsInChildren<Button>(true);
            foreach (var button in buttons)
            {
                var arrow = button.GetComponent<HorizontalArrowKey>();
                var left = arrow != null ? arrow.direction == HorizontalArrowKey.Direction.Left : button.transform.GetSiblingIndex() == 0;
                if (left) row.Left = button;
                else row.Right = button;
            }
            if (row.Left == null || row.Right == null) throw new InvalidOperationException("the choice row has no arrows");
            row.Left.name = RowPrefix + entry.Key + "_Left";
            row.Right.name = RowPrefix + entry.Key + "_Right";
            FindTexts(row);
            var key = entry.Key;
            row.Left.onClick = new Button.ButtonClickedEvent();
            row.Left.onClick.AddListener(() => Step(key, -1));
            row.Right.onClick = new Button.ButtonClickedEvent();
            row.Right.onClick.AddListener(() => Step(key, +1));
            copy.SetActive(true);
            return row;
        }

        // A text entry: a copy of the ZOOM row whose arrows and value make room for a copy of the
        // network panel's address field (the field the join code and the server address are
        // typed into), so typing works as it does there: a PC or phone keyboard, a phone's
        // on-screen keyboard (Unity's InputField opens it), the browser's keys. The field takes
        // the text when editing ends (Enter, the keyboard's done key, a tap elsewhere); Escape or
        // a phone's back key ends it too and keeps what was typed, as the address field does.
        private static Row CreateFieldRow(ModSettings.Entry entry)
        {
            var row = CreateChoiceRow(entry);
            var key = entry.Key;
            var area = row.Left.transform.parent as RectTransform;
            row.Left.gameObject.SetActive(false);
            row.Right.gameObject.SetActive(false);
            if (row.Value != null) row.Value.gameObject.SetActive(false);
            var source = _menu != null ? _menu.rootNetConnectUI_ConnectIP : null;
            if (source == null || area == null)
            {
                // No field to copy (a menu without the network panel): the value as text.
                if (row.Value != null) row.Value.gameObject.SetActive(true);
                Trace.Once("mod.page.field." + key, "mod page: no address field to copy; " + key + " is shown, not editable");
                return row;
            }
            var holder = new GameObject("K2C holder");
            holder.SetActive(false);
            holder.transform.SetParent(area, false);
            var copy = UnityEngine.Object.Instantiate(source.gameObject, holder.transform, false);
            // Only Unity's own UI behaviours stay (the field, its texts, layout); no game scripts.
            var behaviours = copy.GetComponentsInChildren<MonoBehaviour>(true);
            for (var n = behaviours.Length - 1; n >= 0; n--)
            {
                var space = behaviours[n] != null ? behaviours[n].GetType().Namespace ?? "" : "";
                if (behaviours[n] != null && space != "UnityEngine.UI" && space != "TMPro") UnityEngine.Object.DestroyImmediate(behaviours[n]);
            }
            foreach (var animator in copy.GetComponentsInChildren<Animator>(true)) UnityEngine.Object.DestroyImmediate(animator);
            copy.transform.SetParent(area, false);
            UnityEngine.Object.Destroy(holder);
            copy.name = RowPrefix + key + "_Field";
            var layout = copy.GetComponent<LayoutElement>() ?? copy.AddComponent<LayoutElement>();
            layout.ignoreLayout = true;
            var rect = (RectTransform)copy.transform;
            rect.anchorMin = Vector2.zero;
            rect.anchorMax = Vector2.one;
            rect.pivot = new Vector2(0.5f, 0.5f);
            rect.offsetMin = rect.offsetMax = Vector2.zero;
            rect.localScale = Vector3.one;
            var field = copy.GetComponent<InputField>();
            if (field == null)
            {
                UnityEngine.Object.Destroy(copy);
                if (row.Value != null) row.Value.gameObject.SetActive(true);
                return row;
            }
            field.onSubmit = new InputField.SubmitEvent();
            field.onEndEdit = new InputField.EndEditEvent();
            field.onValueChanged = new InputField.OnChangeEvent();
            field.contentType = InputField.ContentType.Standard;
            field.lineType = InputField.LineType.SingleLine;
            field.characterValidation = InputField.CharacterValidation.None;
            field.inputType = InputField.InputType.Standard;
            field.keyboardType = TouchScreenKeyboardType.Default;
            field.characterLimit = entry.MaxLength;
            field.readOnly = false;
            field.interactable = true;
            // Moving onto the row with the arrow keys or a pad selects it; Enter or the pad's
            // submit button starts typing (selecting alone would take the arrow keys away).
            field.shouldActivateOnSelect = false;
            if (field.textComponent != null)
            {
                field.textComponent.alignment = TextAnchor.MiddleCenter;
                field.textComponent.supportRichText = false;
            }
            if (field.placeholder is Text hint)
            {
                hint.text = Display(entry.Hint);
                hint.alignment = TextAnchor.MiddleCenter;
                hint.horizontalOverflow = HorizontalWrapMode.Wrap;
                hint.verticalOverflow = VerticalWrapMode.Truncate;
                hint.resizeTextForBestFit = false;
            }
            K2C.Mod.Ui.Fields.InsetText(field);
            field.SetTextWithoutNotify(ModSettings.GetText(key));
            field.onValueChanged.AddListener(value =>
            {
                if (field.isFocused) _typed = value;
            });
            field.onEndEdit.AddListener(_ => FieldDone(key, field));
            row.Field = field;
            copy.SetActive(true);
            return row;
        }

        // What was typed last while a field had the keys (Escape makes Unity's field put back the
        // text it had before; the page keeps the typing, as the network panel does).
        private static string _typed = "";
        private static bool _fieldEditing;

        private static void FieldDone(string key, InputField field)
        {
            if (field == null) return;
            var typed = field.wasCanceled ? _typed : field.text;
            _fieldEditing = false;
            if (typed == ModSettings.GetText(key))
            {
                if (field.text != typed) field.SetTextWithoutNotify(typed);
                return;
            }
            var stored = ModSettings.SetText(key, typed);
            field.SetTextWithoutNotify(stored);
            _row = Rows.Find(row => row.Entry.Key == key);
            Trace.Log("mod page: " + key + " typed (" + (field.wasCanceled ? "Escape, typing kept" : "done") + ")");
        }

        /// <summary>
        /// Types <paramref name="text"/> into a text entry's field and ends the editing as Enter
        /// does (automation). False when the page is not open or the entry has no field.
        /// </summary>
        public static bool TypeInto(string key, string text)
        {
            if (!IsOpen) return false;
            var row = Rows.Find(r => r.Entry.Key == key);
            if (row == null || row.Field == null || !row.GameObject.activeInHierarchy) return false;
            _row = row;
            if (EventSystem.current != null) EventSystem.current.SetSelectedGameObject(row.Field.gameObject);
            Follow(false);
            row.Field.text = text ?? "";
            _typed = row.Field.text;
            row.Field.onEndEdit.Invoke(row.Field.text);
            return true;
        }

        // While a field has the keys the menu takes no "back": Escape (a phone's back key) there
        // ends the typing and does not also close the page. Given back a frame after the field
        // lost the keys, so the Escape that ended it is spent (as the network panel's field does).
        private static bool _holdingBack;
        private static bool _backWasOn;
        private static int _backReleaseFrame;

        private static void HoldBack(Menu menu)
        {
            InputField focused = null;
            foreach (var row in Rows)
                if (row.Field != null && row.Field.isFocused) focused = row.Field;
            if (focused != null)
            {
                if (!_holdingBack)
                {
                    _holdingBack = true;
                    _backWasOn = menu._interactable;
                    _typed = focused.text;
                }
                _fieldEditing = true;
                menu._interactable = false;
                _backReleaseFrame = Time.frameCount + 1;
                return;
            }
            if (!_holdingBack || Time.frameCount <= _backReleaseFrame) return;
            _holdingBack = false;
            if (_backWasOn && Menu.IsMenuShown) menu._interactable = true;
        }

        /// <summary>Whether a text field of the page is being typed into.</summary>
        public static bool Editing => _fieldEditing;

        // The row's label is its first text; the value is the text named "Current".
        private static void FindTexts(Row row)
        {
            foreach (var text in row.GameObject.GetComponentsInChildren<Text>(true))
            {
                if (row.Label == null) row.Label = text;
                else if (text.name == "Current") row.Value = text;
            }
            if (row.Label != null)
            {
                row.LabelColour = row.Label.color;
                row.Label.horizontalOverflow = HorizontalWrapMode.Overflow;
                row.Label.text = Display(row.Entry.Label);
                // A tap or click on the label selects the row and shows its description
                // (LabelTap); on a toggle row a tap on the label of the row already selected
                // flips it, as the box always does.
                row.Label.raycastTarget = true;
                var tap = row.Label.gameObject.GetComponent<LabelTap>() ?? row.Label.gameObject.AddComponent<LabelTap>();
                tap.Key = row.Entry.Key;
            }
            if (row.Value != null) row.Value.horizontalOverflow = HorizontalWrapMode.Overflow;
        }

        /// <summary>
        /// Takes the presses on a row's label. Unity hands a press to the first handler among the
        /// hit object's parents, so this one, on the label, comes before the row's toggle: a
        /// press there selects the row, so the description shows. A tap (touch) on the label of
        /// a toggle row selects it first (on a phone a description could be read only by
        /// changing the value) and flips it once the row is the one shown (label tinted, its
        /// description below; a touch leaves the event system with no selection, so the row
        /// pressed last counts); a mouse click flips it at once, as before. The box and the rest
        /// of the row flip it as before.
        /// </summary>
        internal sealed class LabelTap : MonoBehaviour, IPointerDownHandler, IPointerClickHandler
        {
            public string Key;
            private bool _wasSelected;

            public void OnPointerDown(PointerEventData eventData)
            {
                var row = Rows.Find(r => r.Entry.Key == Key);
                _wasSelected = row != null && Selected() == row;
            }

            public void OnPointerClick(PointerEventData eventData)
            {
                if (eventData != null && eventData.button != PointerEventData.InputButton.Left) return;
                // Unity numbers touches from 0; the mouse's buttons are negative.
                var touch = eventData != null && eventData.pointerId >= 0;
                LabelPressed(Key, !touch || _wasSelected);
            }
        }

        private static void LabelPressed(string key, bool flip)
        {
            if (!IsOpen) return;
            var row = Rows.Find(r => r.Entry.Key == key);
            if (row == null || !row.GameObject.activeInHierarchy) return;
            _row = row;
            if (EventSystem.current != null && row.Primary != null) EventSystem.current.SetSelectedGameObject(row.Primary.gameObject);
            if (flip && row.Toggle != null && row.Toggle.IsInteractable()) row.Toggle.isOn = !row.Toggle.isOn; // as a press on the row
            Follow(false);
            ShowDescription();
        }

        // The menu's font is drawn in capitals.
        private static string Display(string text) => (text ?? "").ToUpperInvariant();

        // The page's BACK and first row join the menu's list of "what to select when nothing is",
        // ahead of the options panel that stays open underneath.
        private static void AddToMenuSelection(Menu menu)
        {
            if (menu.canvasGroups == null || menu.canvasGroupsButtons == null || _back == null) return;
            if (menu.canvasGroups.Length != menu.canvasGroupsButtons.Length) return;
            var groups = new List<CanvasGroup> { _overlay };
            groups.AddRange(menu.canvasGroups);
            var buttons = new List<Button> { _back };
            buttons.AddRange(menu.canvasGroupsButtons);
            menu.canvasGroups = groups.ToArray();
            menu.canvasGroupsButtons = buttons.ToArray();
        }

        // ---- values ------------------------------------------------------------------------------

        private static void Changed(string key, int value)
        {
            if (!IsOpen) return;
            PlayPress();
            _row = Rows.Find(row => row.Entry.Key == key);
            var entry = ModSettings.Find(key);
            // A live toggle: ask its owner for the opposite of its value now, then show what it
            // says (a refused change shows the old value again).
            if (entry != null && entry.Kind == ModSettings.EntryKind.LiveToggle) ModSettings.SetBool(key, !ModSettings.GetBool(key));
            else ModSettings.SetInt(key, value);
            Refresh();
        }

        private static void Step(string key, int direction)
        {
            if (!IsOpen) return;
            var entry = ModSettings.Find(key);
            if (entry == null) return;
            var count = entry.Options.Length;
            PlayPress();
            _row = Rows.Find(row => row.Entry.Key == key);
            ModSettings.SetInt(key, ((ModSettings.GetInt(key) + direction) % count + count) % count);
            Refresh();
        }

        private static void PlayPress()
        {
            try
            {
                if (_menu != null && _menu.buttonPressSound != null) _menu.buttonPressSound.Play();
            }
            catch (Exception)
            {
                // a sound is not worth an error
            }
        }

        /// <summary>Shows the stored values, hides rows whose entry hides itself, and the description.</summary>
        private static void Refresh()
        {
            var signature = "";
            foreach (var row in Rows)
            {
                var visible = row.Entry.Visible;
                signature += visible ? "1" : "0";
                if (row.GameObject.activeSelf != visible) row.GameObject.SetActive(visible);
                var current = ModSettings.Find(row.Entry.Key);
                if (current == null) continue;
                if (row.Toggle != null)
                {
                    var on = ModSettings.GetBool(current.Key);
                    if (row.Toggle.isOn != on) row.Toggle.SetIsOnWithoutNotify(on);
                    if (row.Value != null) SetText(row.Value, on ? "ON" : "OFF");
                }
                else if (current.Kind == ModSettings.EntryKind.Text)
                {
                    var stored = ModSettings.GetText(current.Key);
                    if (row.Field != null)
                    {
                        if (!row.Field.isFocused && row.Field.text != stored) row.Field.SetTextWithoutNotify(stored);
                    }
                    else if (row.Value != null) SetText(row.Value, stored.Length > 0 ? stored : Display(current.Hint));
                }
                else if (row.Value != null) SetText(row.Value, FitValue(row.Value, Display(current.ValueText)));
            }
            if (signature != _visibleSignature)
            {
                _visibleSignature = signature;
                Wire();
                Follow(true);
                // A row that hid itself while selected hands the selection to the first visible row.
                var system = EventSystem.current;
                var current = system != null ? system.currentSelectedGameObject : null;
                if (current != null && !current.activeInHierarchy && _overlay != null && current.transform.IsChildOf(_overlay.transform))
                {
                    var first = Rows.Find(row => row.GameObject.activeSelf);
                    system.SetSelectedGameObject(first != null ? first.Primary.gameObject : _back != null ? _back.gameObject : null);
                    Follow(true);
                }
            }
            _seenRefresh = ModSettings.RefreshCount;
            _nextRefresh = Time.unscaledTime + RefreshInterval;
            ShowDescription();
        }

        private static void ShowDescription()
        {
            if (_description == null) return;
            var selected = Selected();
            SetText(_description, selected != null ? Display(selected.Entry.Description) : "");
            // The selected row's label in the warm colour of the game's buttons, as well as the
            // control's own highlight (faint on the copied toggle boxes).
            foreach (var row in Rows)
            {
                if (row.Label == null) continue;
                var colour = row == selected ? (Color)Highlight : row.LabelColour;
                if (row.Label.color != colour) row.Label.color = colour;
            }
        }

        /// <summary>The page's row (lit, described), after <see cref="Track"/>; null while BACK is selected or before any.</summary>
        private static Row Selected()
        {
            Track();
            return _row;
        }

        // Follows the event system: its selection on a row's control makes that row the page's
        // row, on BACK no row; nothing selected (after a touch or a mouse move) or a marker keeps
        // the row. A row that hid itself hands over to the first visible row.
        private static void Track()
        {
            var system = EventSystem.current;
            var current = system != null ? system.currentSelectedGameObject : null;
            if (current != null && _overlay != null && current.transform.IsChildOf(_overlay.transform))
            {
                Row found = null;
                foreach (var row in Rows)
                    if (row.GameObject != null && row.GameObject.activeSelf && current.transform.IsChildOf(row.GameObject.transform))
                    {
                        found = row;
                        break;
                    }
                if (found != null) _row = found;
                else if (_back != null && current == _back.gameObject) _row = null;
            }
            if (_row != null && (_row.GameObject == null || !_row.GameObject.activeSelf))
                _row = Rows.Find(row => row.GameObject != null && row.GameObject.activeSelf);
        }

        /// <summary>The page's row (lit, its description shown): its key, "BACK" while BACK is selected, or "".</summary>
        public static string RowKey
        {
            get
            {
                var row = Selected();
                if (row != null) return row.Entry.Key;
                var current = EventSystem.current != null ? EventSystem.current.currentSelectedGameObject : null;
                return _back != null && current == _back.gameObject ? "BACK" : "";
            }
        }

        // Explicit up/down navigation through the visible rows and BACK, as the options panel has.
        private static void Wire()
        {
            var visible = Rows.FindAll(row => row.GameObject.activeSelf);
            for (var n = 0; n < visible.Count; n++)
            {
                Selectable up = n > 0 ? visible[n - 1].Primary : _back;
                Selectable down = n < visible.Count - 1 ? visible[n + 1].Primary : _back;
                var row = visible[n];
                if (row.Toggle != null) SetNav(row.Toggle, up, down, null, null);
                else if (row.Field != null) SetNav(row.Field, up, down, null, null);
                else
                {
                    SetNav(row.Left, up, down, null, row.Right);
                    SetNav(row.Right, up, down, row.Left, null);
                }
            }
            if (_back != null)
                SetNav(_back, visible.Count > 0 ? visible[visible.Count - 1].Primary : null,
                       visible.Count > 0 ? visible[0].Primary : null, null, null);
        }

        private static void SetNav(Selectable selectable, Selectable up, Selectable down, Selectable left, Selectable right)
        {
            if (selectable == null) return;
            var nav = new Navigation
            {
                mode = Navigation.Mode.Explicit, selectOnUp = up, selectOnDown = down, selectOnLeft = left, selectOnRight = right,
            };
            selectable.navigation = nav;
        }

        // A choice's value as it fits the box between the arrows, measured as the text measures
        // itself (its font and size at the canvas's scale, which differs a unit or so between
        // screens): "GAME DEFAULT" needed 61 units of 60 at 1280x720 (TextFit.FitValue).
        private static string FitValue(Text box, string value)
        {
            var width = box.rectTransform.rect.width;
            if (width < 1f || string.IsNullOrEmpty(value)) return value ?? "";
            var settings = box.GetGenerationSettings(Vector2.zero);
            settings.horizontalOverflow = HorizontalWrapMode.Overflow;
            settings.verticalOverflow = VerticalWrapMode.Overflow;
            var perUnit = box.pixelsPerUnit > 0f ? box.pixelsPerUnit : 1f;
            var generator = _measure ?? (_measure = new TextGenerator());
            return K2C.Mod.Ui.TextFit.FitValue(value, width + 0.5f, line => generator.GetPreferredWidth(line, settings) / perUnit);
        }

        private static TextGenerator _measure;

        private static void SetText(Text text, string value)
        {
            if (text != null && text.text != value) text.text = value;
        }

        // ---- opening and closing ---------------------------------------------------------------

        /// <summary>What the MOD button does: opens the page one menu level above the options panel.</summary>
        public static void Open()
        {
            if (!Ready || _open) return;
            var menu = _menu;
            var options = menu.optionsPanel;
            if (options == null || !options.gameObject.activeInHierarchy) return;
            PlayPress();
            _depth = ++menu.targetDepth.value;
            _open = true;
            _closing = false;
            _fade = 0f;
            _opens++;
            options.interactable = false;
            _overlay.gameObject.SetActive(true);
            _overlay.alpha = 0f;
            _overlay.interactable = false;
            _revision = -1;
            _first = 0;
            _followedKey = "";
            _row = null; // the first row, once the page has faded in and selects it
            Rebuild();
            Trace.Log("mod page: opened (menu depth " + _depth + ", " + _capacity + " rows shown at once)");
        }

        /// <summary>Closes the page the way BACK does (one menu level down).</summary>
        public static void Back()
        {
            if (_open && !_closing && _menu != null) _menu.HideOne();
        }

        private static void Run(Menu menu)
        {
            var options = menu.optionsPanel;
            var dt = Time.unscaledDeltaTime;
            if (!_closing && (menu.targetDepth.value < _depth || !Menu.IsMenuShown || options == null || !options.gameObject.activeInHierarchy))
            {
                _closing = true;
                _overlay.interactable = false;
                Trace.Log("mod page: closing (menu depth " + menu.targetDepth.value + ")");
            }
            if (_closing)
            {
                _fade = Mathf.Max(0f, _fade - dt / FadeTime);
                _overlay.alpha = _fade;
                if (_fade > 0f) return;
                _overlay.gameObject.SetActive(false);
                _open = _closing = false;
                if (options != null && options.gameObject.activeInHierarchy && menu.targetDepth.value == _depth - 1)
                {
                    options.interactable = true;
                    if (_button != null && EventSystem.current != null) EventSystem.current.SetSelectedGameObject(_button.gameObject);
                }
                return;
            }
            HoldBack(menu);
            if (_fade < 1f)
            {
                _fade = Mathf.Min(1f, _fade + dt / FadeTime);
                _overlay.alpha = _fade;
                if (_fade < 1f) return;
                _overlay.interactable = true;
                var first = Rows.Find(row => row.GameObject.activeSelf);
                if (EventSystem.current != null)
                    EventSystem.current.SetSelectedGameObject(first != null ? first.Primary.gameObject : _back != null ? _back.gameObject : null);
            }
            KeepSelectionOnPage(options);
            // Values and visibility: at once after ModSettings.Refresh, otherwise a few times a
            // second (an owner whose live value changes without telling still shows the truth).
            if (_seenRefresh != ModSettings.RefreshCount || Time.unscaledTime >= _nextRefresh) Refresh();
            else ShowDescription();
            Follow(false);
        }

        // The game's menus never leave the selection on a panel another one covers: the panel on
        // top takes it, and with nothing selected the first stick or d-pad input selects the open
        // panel's own button (Menu.Update, canvasGroupsButtons). The options panel stays under
        // this page (not interactable), so a selection that lands there (a pad step after a
        // touch cleared the selection) is given to the page's own button, BACK, with no row lit.
        private static void KeepSelectionOnPage(CanvasGroup options)
        {
            var system = EventSystem.current;
            var current = system != null ? system.currentSelectedGameObject : null;
            if (current == null || _back == null || options == null) return;
            if (current.transform.IsChildOf(_overlay.transform) || !current.transform.IsChildOf(options.transform)) return;
            Trace.Log("mod page: the selection went to '" + NameOf(current.transform) + "' of the panel under the page; BACK takes it");
            system.SetSelectedGameObject(_back.gameObject);
            Follow(false);
        }

        private static string NameOf(Transform transform)
        {
            var parts = new List<string>();
            for (var at = transform; at != null && parts.Count < 3; at = at.parent) parts.Insert(0, at.name);
            return string.Join("/", parts.ToArray());
        }

        // ---- what tests read and do --------------------------------------------------------------

        public sealed class RowState
        {
            public string key;
            public string kind;
            public string label;
            public string value;
            public bool visible;
            /// <summary>In the window (drawn, taking taps); false for a row scrolled out of sight or hidden.</summary>
            public bool shown;
            public bool toggle_on;
        }

        public static string KindName(ModSettings.EntryKind kind) =>
            kind == ModSettings.EntryKind.Toggle ? "toggle" : kind == ModSettings.EntryKind.LiveToggle ? "live_toggle" :
            kind == ModSettings.EntryKind.Text ? "text" : "choice";

        public static List<RowState> RowStates()
        {
            var states = new List<RowState>();
            foreach (var row in Rows)
                states.Add(new RowState
                {
                    key = row.Entry.Key, kind = KindName(row.Entry.Kind), label = row.Label != null ? row.Label.text : "",
                    value = row.Field != null ? row.Field.text : row.Value != null ? row.Value.text : "",
                    visible = row.GameObject.activeSelf, shown = row.GameObject.activeSelf && row.Shown,
                    toggle_on = row.Toggle != null && row.Toggle.isOn,
                });
            return states;
        }

        /// <summary>
        /// Presses the row's control as a tap or a pad submit does: a toggle flips, a choice steps
        /// (direction -1 presses its left arrow). False when the row is not usable now.
        /// </summary>
        public static bool Press(string key, int direction)
        {
            if (!IsOpen) return false;
            var row = Rows.Find(r => r.Entry.Key == key);
            if (row == null || !row.GameObject.activeInHierarchy) return false;
            // A tap also selects the row, so the description line shows its text; a row outside
            // the window is selected first, as a pad reaches it, and the window follows.
            _row = row;
            if (EventSystem.current != null && row.Primary != null) EventSystem.current.SetSelectedGameObject(row.Primary.gameObject);
            Follow(false);
            if (row.Toggle != null)
            {
                if (!row.Toggle.IsInteractable()) return false;
                row.Toggle.isOn = !row.Toggle.isOn; // fires the toggle's onValueChanged, as a click does
                return true;
            }
            if (row.Field != null || row.Left == null) return false; // a text entry: TypeInto
            var button = direction < 0 ? row.Left : row.Right;
            if (!button.IsInteractable()) return false;
            button.onClick.Invoke();
            return true;
        }

        /// <summary>The first visible row shown (an index into the visible rows).</summary>
        public static int First => _first;

        /// <summary>How many rows the panel shows at once.</summary>
        public static int Capacity => _capacity;

        /// <summary>The game's TUTORIALS row's height: every row's (canvas units).</summary>
        public static float GameRowHeight => _rowHeight;

        /// <summary>The size of the game's row labels (the TUTORIALS row's): every label's.</summary>
        public static int GameLabelSize
        {
            get
            {
                var label = _textTemplate != null ? _textTemplate.GetComponent<Text>() : null;
                return label != null ? label.fontSize : 0;
            }
        }

        public static bool MoreAbove => _moreAbove != null && _moreAbove.gameObject.activeInHierarchy;

        public static bool MoreBelow => _moreBelow != null && _moreBelow.gameObject.activeInHierarchy;

        /// <summary>What the event system has selected: a row's key, "BACK", another object's name, or "" (after a touch).</summary>
        public static string FocusKey
        {
            get
            {
                var current = EventSystem.current != null ? EventSystem.current.currentSelectedGameObject : null;
                if (current == null) return "";
                if (_back != null && current == _back.gameObject) return "BACK";
                foreach (var row in Rows)
                    if (row.GameObject != null && current.transform.IsChildOf(row.GameObject.transform)) return row.Entry.Key;
                return current.name;
            }
        }

        /// <summary>
        /// Moves the selection as a pad's stick or an arrow key does: the move event goes to the
        /// selected control, whose own handlers (Unity's and the game's NavigationOverflow) pick
        /// the next one. False when the page is not open or nothing of it is selected.
        /// </summary>
        public static bool Move(MoveDirection direction)
        {
            if (!IsOpen || EventSystem.current == null) return false;
            var current = EventSystem.current.currentSelectedGameObject;
            if (current == null || !current.activeInHierarchy)
            {
                // Nothing selected (after a touch or a mouse move): the game's menu answers the
                // first stick or d-pad input by selecting the open panel's own button
                // (Menu.Update with canvasGroupsButtons), which for this page is BACK. The step
                // itself goes no further, as on the device.
                if (_back == null) return false;
                EventSystem.current.SetSelectedGameObject(_back.gameObject);
                Follow(false);
                ShowDescription();
                return true;
            }
            if (!current.transform.IsChildOf(_overlay.transform)) return false;
            var vector = direction == MoveDirection.Up ? Vector2.up : direction == MoveDirection.Down ? Vector2.down :
                         direction == MoveDirection.Left ? Vector2.left : Vector2.right;
            var data = new AxisEventData(EventSystem.current) { moveDir = direction, moveVector = vector };
            ExecuteEvents.Execute(current, data, ExecuteEvents.moveHandler);
            Follow(false);
            ShowDescription();
            return true;
        }

        /// <summary>
        /// A finger's tap on part of the page, through the handlers Unity's input module calls
        /// for a touch: the game's menu rule that the pointer moving for the first time since the
        /// menu opened clears the selection (Menu.Update), then enter, down, up, click on the
        /// target, and exit as the finger lifts (the row's MenuButtonEventHandler then clears the
        /// selection too: Menu.OnPointerExit). <paramref name="part"/>: "control" (the toggle,
        /// a choice's right arrow, the text field), "left" (a choice's left arrow), "label",
        /// "above" or "below" (the markers; no key). An error in words, or null.
        /// </summary>
        public static string Tap(string key, string part)
        {
            if (!IsOpen || EventSystem.current == null) return "the page is not open";
            GameObject target;
            if (part == "above" || part == "below")
            {
                var marker = part == "above" ? _moreAbove : _moreBelow;
                if (marker == null || !marker.gameObject.activeInHierarchy) return "no marker " + part + " is shown";
                target = marker.gameObject;
            }
            else
            {
                var row = Rows.Find(r => r.Entry.Key == key);
                if (row == null || !row.GameObject.activeInHierarchy) return "no row " + key;
                if (!row.Shown) return "the row " + key + " is scrolled out of sight: a finger cannot reach it";
                var control = part == "label" ? (row.Label != null ? row.Label.gameObject : null) :
                              part == "left" ? (row.Left != null ? row.Left.gameObject : null) :
                              row.Primary != null ? row.Primary.gameObject : null;
                if (control == null) return "the row " + key + " has no " + part;
                target = control;
            }
            var selectable = target.GetComponent<Selectable>();
            if (selectable != null && !K2C.Mod.Android.TouchBridge.Reachable(selectable)) return target.name + " takes no taps now";
            var system = EventSystem.current;
            var data = new PointerEventData(system)
            {
                pointerId = 0, button = PointerEventData.InputButton.Left, clickCount = 1, clickTime = Time.unscaledTime,
                position = ScreenCentre(target), eligibleForClick = true,
            };
            data.pressPosition = data.position;
            // The finger moves the pointer: the game's menu clears the selection the first time
            // that happens after it opened (Menu.Update), on the frame the finger lands.
            if (_menu != null && !_menu._mouseMoved)
            {
                system.SetSelectedGameObject(null);
                _menu._mouseMoved = true;
            }
            var chain = new List<GameObject>();
            for (var at = target.transform; at != null; at = at.parent) chain.Add(at.gameObject);
            data.pointerEnter = target;
            foreach (var gameObject in chain)
            {
                data.hovered.Add(gameObject);
                ExecuteEvents.Execute(gameObject, data, ExecuteEvents.pointerEnterHandler);
            }
            var pressed = ExecuteEvents.ExecuteHierarchy(target, data, ExecuteEvents.pointerDownHandler) ??
                          ExecuteEvents.GetEventHandler<IPointerClickHandler>(target);
            data.pointerPress = pressed;
            data.rawPointerPress = target;
            if (pressed != null) ExecuteEvents.Execute(pressed, data, ExecuteEvents.pointerUpHandler);
            if (pressed != null && pressed == ExecuteEvents.GetEventHandler<IPointerClickHandler>(target))
                ExecuteEvents.Execute(pressed, data, ExecuteEvents.pointerClickHandler);
            foreach (var gameObject in chain) ExecuteEvents.Execute(gameObject, data, ExecuteEvents.pointerExitHandler);
            Follow(false);
            ShowDescription();
            return null;
        }

        private static Vector2 ScreenCentre(GameObject target)
        {
            var rect = target.transform as RectTransform;
            if (rect == null) return Vector2.zero;
            var canvas = rect.GetComponentInParent<Canvas>();
            var root = canvas != null ? canvas.rootCanvas : null;
            var camera = root != null && root.renderMode != RenderMode.ScreenSpaceOverlay ? root.worldCamera : null;
            return RectTransformUtility.WorldToScreenPoint(camera, rect.TransformPoint(rect.rect.center));
        }

        /// <summary>
        /// Taps the marker above (direction -1) or below: its own click, as a finger does. False
        /// when the page is not open or the marker is not shown (nothing hidden that way).
        /// </summary>
        public static bool TapMarker(int direction)
        {
            var marker = direction < 0 ? _moreAbove : _moreBelow;
            if (!IsOpen || marker == null || !marker.gameObject.activeInHierarchy || !marker.IsInteractable()) return false;
            marker.onClick.Invoke();
            return true;
        }

        /// <summary>A shown row of the fit check, with where it is drawn (panel units).</summary>
        public sealed class FitRow
        {
            public string key;
            public bool visible;
            public bool shown;
            public bool wired;
            /// <summary>The touch report would list the row's control (K2C.Mod.Android.TouchBridge.Reachable).</summary>
            public bool tappable;
            public float[] rect;
            public float height;
            public int label_size;
        }

        /// <summary>
        /// The page as laid out now, in the panel's units (origin at the panel's centre): what
        /// <see cref="PageLayout.Problems"/> checks, and the rows for the report.
        /// </summary>
        public static PageLayout.PageFit Fit(List<FitRow> report)
        {
            var page = new PageLayout.PageFit();
            if (_panel == null || _rows == null) return page;
            if (_rows is RectTransform column && column.gameObject.activeInHierarchy) LayoutRebuilder.ForceRebuildLayoutImmediate(column);
            var outer = _panel.rect;
            page.Inside = new Box(outer.xMin + PageLayout.PanelInset, outer.yMin + PageLayout.PanelInset,
                                  outer.width - 2f * PageLayout.PanelInset, outer.height - 2f * PageLayout.PanelInset);
            var canvas = _panel.GetComponentInParent<Canvas>();
            var root = canvas != null ? canvas.rootCanvas : null;
            if (root != null)
            {
                page.Screen = BoxIn((RectTransform)root.transform, _panel);
                page.HasScreen = true;
            }
            var visible = VisibleRows();
            foreach (var row in Rows)
            {
                var index = visible.IndexOf(row);
                var fit = new PageLayout.RowFit
                {
                    Key = row.Entry.Key, Visible = index >= 0, Shown = index >= 0 && row.Shown,
                    Rect = BoxIn((RectTransform)row.GameObject.transform, _panel), Wired = index >= 0 && IsWired(visible, index),
                };
                page.Rows.Add(fit);
                report?.Add(new FitRow
                {
                    key = fit.Key, visible = fit.Visible, shown = fit.Shown, wired = fit.Wired,
                    tappable = row.Primary != null && row.Primary.isActiveAndEnabled && K2C.Mod.Android.TouchBridge.Reachable(row.Primary),
                    rect = new[] { fit.Rect.X, fit.Rect.Y, fit.Rect.W, fit.Rect.H }, height = ((RectTransform)row.GameObject.transform).rect.height,
                    label_size = row.Label != null ? row.Label.fontSize : 0,
                });
            }
            if (_description != null)
            {
                page.Description = BoxIn((RectTransform)_description.transform.parent, _panel);
                page.HasDescription = true;
                foreach (var entry in ModSettings.Entries)
                {
                    if (!entry.Visible) continue;
                    var need = DescriptionHeight(entry.Description);
                    if (need <= page.DescriptionNeed) continue;
                    page.DescriptionNeed = need;
                    page.DescriptionNeedKey = entry.Key;
                }
            }
            if (_version != null)
            {
                page.Version = BoxIn((RectTransform)_version.transform.parent, _panel);
                page.HasVersion = true;
            }
            page.DescriptionBottomAligned = _description != null && _description.alignment == TextAnchor.LowerCenter;
            page.UpMarker = MarkerWorks(_moreAbove, page.Inside);
            page.DownMarker = MarkerWorks(_moreBelow, page.Inside);
            return page;
        }

        // Up from the row below it and down from the row above it (BACK at the ends) lead to it,
        // and the game's NavigationOverflow would stop there (active, interactable).
        private static bool IsWired(List<Row> visible, int index)
        {
            var row = visible[index];
            var target = row.Primary;
            if (target == null || !target.gameObject.activeInHierarchy || !target.interactable) return false;
            Selectable above = index > 0 ? visible[index - 1].Primary : _back;
            Selectable below = index < visible.Count - 1 ? visible[index + 1].Primary : _back;
            return above != null && below != null && above.navigation.selectOnDown == target && below.navigation.selectOnUp == target;
        }

        // A marker a finger can use: shown, inside the panel, its art and hit area taking taps.
        private static bool MarkerWorks(Button marker, Box inside)
        {
            if (marker == null || !marker.gameObject.activeInHierarchy || !marker.IsInteractable()) return false;
            var image = marker.targetGraphic;
            if (image == null || !image.raycastTarget) return false;
            var box = BoxIn((RectTransform)marker.transform, _panel);
            var grown = new Box(inside.X - PageLayout.Tolerance, inside.Y - PageLayout.Tolerance, inside.W + 2f * PageLayout.Tolerance, inside.H + 2f * PageLayout.Tolerance);
            return grown.Contains(box);
        }

        /// <summary>The marker's place (panel units) for reports, or null while it is not shown.</summary>
        public static float[] MarkerRect(int direction)
        {
            var marker = direction < 0 ? _moreAbove : _moreBelow;
            if (marker == null || _panel == null || !marker.gameObject.activeInHierarchy) return null;
            var box = BoxIn((RectTransform)marker.transform, _panel);
            return new[] { box.X, box.Y, box.W, box.H };
        }

        public static string[] Dump()
        {
            var lines = new List<string>();
            if (!SingletonMonoBehaviour<Menu>.InstExists)
            {
                lines.Add("no menu");
                return lines.ToArray();
            }
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            lines.Add("menu shown=" + Menu.IsMenuShown + " depth=" + menu.targetDepth.value + " page open=" + _open + " closing=" + _closing +
                      " held depth=" + _depth + " ready=" + Ready + " screen=" + Screen.width + "x" + Screen.height +
                      " selected=" + (EventSystem.current != null && EventSystem.current.currentSelectedGameObject != null
                          ? EventSystem.current.currentSelectedGameObject.name : "none"));
            if (menu.optionsPanel != null)
                lines.Add("options active=" + menu.optionsPanel.gameObject.activeInHierarchy + " alpha=" + menu.optionsPanel.alpha +
                          " interactable=" + menu.optionsPanel.interactable);
            lines.Add("version line=" + VersionText);
            lines.Add("window first=" + _first + " capacity=" + _capacity + " more above=" + MoreAbove + " more below=" + MoreBelow);
            UiDump.Walk(_overlay != null ? _overlay.transform : null, "", lines, 0);
            if (_button != null) UiDump.Walk(_button.transform.parent, "", lines, 0);
            return lines.ToArray();
        }

        /// <summary>The options overlay's subtree, as the game builds it (diagnostics).</summary>
        public static string[] DumpOptions()
        {
            var lines = new List<string>();
            if (SingletonMonoBehaviour<Menu>.InstExists && SingletonMonoBehaviour<Menu>.Inst.optionsPanel != null)
                UiDump.Walk(SingletonMonoBehaviour<Menu>.Inst.optionsPanel.transform, "", lines, 0);
            return lines.ToArray();
        }
    }
}
