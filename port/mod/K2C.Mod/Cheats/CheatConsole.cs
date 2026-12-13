// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Text;
using Coatsink.Common;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.UI;

namespace K2C.Mod.Cheats
{
    /// <summary>
    /// The cheat console (docs/port/debug-console.md): a "CHEATS" button in the pause menu, shown while cheats
    /// are allowed, opens a panel with a text field, a run and a close button and the answers.
    /// Everything is a copy of the menu's own pieces (its continue button, the network panel's
    /// address field, the message box's text), stripped of the game's scripts, like the network
    /// panel's status line (Net/Ui/NetPanel.cs). The field is the game's own kind of input field,
    /// so a PC keyboard types into it and a phone opens its on-screen keyboard; Enter (or the
    /// keyboard's done key) runs the line. A "CHEATED" label above the menu's version line shows
    /// the campaign's mark. Main thread only.
    /// </summary>
    public static class CheatConsole
    {
        private const int MaxLines = 40;
        /// <summary>The pause menu button's label (the feature's name, shown to players).</summary>
        public const string ButtonLabel = "DEBUG CONSOLE";
        private const int ShownLines = 14;

        private static Menu _menu;
        private static bool _setupFailed;
        private static Button _openButton;
        private static Text _markLabel;
        private static GameObject _panel;
        private static InputField _field;
        private static Text _output;
        private static Button _runButton;
        private static Button _closeButton;
        private static readonly List<string> _lines = new List<string>();
        private static string _shownHeader;
        private static int _shownVersion = -1;
        private static int _version;

        /// <summary>Answers the console has shown so far, and the last of them.</summary>
        public static int ResultCount { get; private set; }
        public static CheatResult LastResult { get; private set; }

        public static bool Ready => _menu != null && _panel != null && SingletonMonoBehaviour<Menu>.InstExists &&
                                    ReferenceEquals(SingletonMonoBehaviour<Menu>.Inst, _menu);
        public static bool IsOpen => Ready && _panel.activeSelf;
        /// <summary>This side may use the console now: cheats are allowed and it is not a watcher (only the monarchs cheat).</summary>
        public static bool CanUse => CheatPolicy.HostAllows && !CheatPolicy.IsWatcher;
        /// <summary>The menu's own "back" handling is held off (the console is open).</summary>
        public static bool HoldingMenu => _holding;
        /// <summary>The pause menu's "CHEATS" button is shown (cheats allowed, menu on its main page).</summary>
        public static bool ButtonVisible => Ready && _openButton != null && _openButton.gameObject.activeInHierarchy;
        public static bool MarkLabelVisible => Ready && _markLabel != null && _markLabel.gameObject.activeInHierarchy;
        public static string FieldText => _field != null ? _field.text : "";
        public static IReadOnlyList<string> Lines => _lines;

        // ---- per frame -----------------------------------------------------------------------------

        internal static void Tick()
        {
            if (!SingletonMonoBehaviour<Menu>.InstExists)
            {
                _menu = null;
                _holding = false;
                HoldGameInput(false, false);
                return;
            }
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            if (!ReferenceEquals(menu, _menu))
            {
                HoldGameInput(false, false);
                if (Time.realtimeSinceStartup < _retryAt) return;
                if (!TrySetup(menu)) return;
            }
            if (!_subscribed)
            {
                _subscribed = true;
                CheatPolicy.StateChanged += () =>
                {
                    if (Ready) ShowState();
                };
            }
            ShowState();
            if (_panel.activeSelf)
            {
                if (!Menu.IsMenuShown) Close();
                else
                {
                    // Escape closes the console and leaves the menu as it was (the menu's own
                    // "back" is held off while the console is open, see HoldMenu).
                    if (EscapePressed()) Close();
                    else
                    {
                        Refresh();
                        RefocusIfAsked();
                    }
                }
            }
            HoldMenu(_panel.activeSelf);
            HoldGameInput(_panel.activeSelf, _panel.activeSelf && _field != null && _field.isFocused);
        }

        // ---- the game's own input while the console is open ------------------------------------------
        //
        // The pause menu's main page does not stop the game's check for a second player
        // (InactiveInputDetector: any key of player 2's keyboard map, e.g. E, H, I, K, V, opens the
        // game's "enter split screen mode?" prompt behind the console, which then took the keys).
        // The game's own sub-panels (options, the network panel with its address field) suppress
        // that check while they are shown; the console does the same while it is open, and only
        // when nobody else suppresses it (it gives back only what it took). While the field has
        // the keys, the keyboard maps of both players are switched off as well, so letters typed
        // there are not also the monarchs' buttons; they are switched on again (only those this
        // switched off) when the field loses the keys or the console closes. The field itself
        // reads its keys from Unity's own events, not from the maps.
        private static bool _suppressing;
        private static readonly List<Rewired.ControllerMap> _heldMaps = new List<Rewired.ControllerMap>();

        /// <summary>The console holds the game's second-player check off now (automation).</summary>
        public static bool HoldingJoinCheck => _suppressing;

        /// <summary>How many keyboard maps the console has switched off now (automation).</summary>
        public static int HeldKeyboardMaps => _heldMaps.Count;

        private static void HoldGameInput(bool open, bool typing)
        {
            try
            {
                var detector = InactiveInputDetector.Inst;
                if (open)
                {
                    if (!_suppressing && detector != null && !detector.currentlySuppressed)
                    {
                        detector.Suppress();
                        _suppressing = true;
                    }
                }
                else if (_suppressing)
                {
                    _suppressing = false;
                    if (detector != null) detector.EndSuppress();
                }
            }
            catch (Exception error)
            {
                Trace.Once("cheats.console.detector", "cheat console: second-player check not held (" + error.Message + ")");
            }
            try
            {
                if (typing && Rewired.ReInput.isReady)
                {
                    // Every frame: the game may switch maps on again (control scheme changes).
                    for (var id = 0; id < 2; id++)
                    {
                        var maps = Rewired.ReInput.players.GetPlayer(id)?.controllers.maps.GetMaps(Rewired.ControllerType.Keyboard, 0);
                        if (maps == null) continue;
                        foreach (var map in maps)
                        {
                            if (map == null || !map.enabled) continue;
                            map.enabled = false;
                            if (!_heldMaps.Contains(map)) _heldMaps.Add(map);
                        }
                    }
                }
                else if (_heldMaps.Count > 0)
                {
                    foreach (var map in _heldMaps)
                        if (map != null) map.enabled = true;
                    _heldMaps.Clear();
                }
            }
            catch (Exception error)
            {
                _heldMaps.Clear();
                Trace.Once("cheats.console.maps", "cheat console: keyboard maps not held (" + error.Message + ")");
            }
        }

        private static bool EscapePressed()
        {
            try
            {
                return Input.GetKeyDown(KeyCode.Escape);
            }
            catch (Exception)
            {
                return false;
            }
        }

        // While the console is open the menu takes no "back" (its own Update and OnCancel hide the
        // menu on the cancel action, Escape on a keyboard, even while a text field has the
        // keys). Its private flag, not its "interactable" property: that one also locks the
        // menu's canvas. Given back one frame after the console closes, so the Escape that
        // closed it does not also close the menu; and only if the menu had it before.
        private static void HoldMenu(bool hold)
        {
            if (_menu == null) return;
            if (hold)
            {
                if (!_holding)
                {
                    _holding = true;
                    _menuWasInteractable = _menu._interactable;
                }
                _menu._interactable = false;
                _releaseFrame = Time.frameCount + 1;
                return;
            }
            if (!_holding || Time.frameCount < _releaseFrame) return;
            _holding = false;
            if (_menuWasInteractable) _menu._interactable = true;
        }

        private static bool _holding;
        private static bool _menuWasInteractable;
        private static int _releaseFrame;

        private static float _retryAt;
        private static bool _subscribed;

        // The button while cheats may be used here, the label while the campaign is marked. When
        // they go off, an open console closes and a selection on the button moves to "continue".
        private static void ShowState()
        {
            var usable = CanUse;
            if (!usable && _panel != null && _panel.activeSelf) Close();
            if (_openButton != null && _openButton.gameObject.activeSelf != usable)
            {
                var events = EventSystem.current;
                var wasSelected = events != null && events.currentSelectedGameObject == _openButton.gameObject;
                _openButton.gameObject.SetActive(usable);
                if (!usable && wasSelected && _menu != null && _menu.continueButton != null && _menu.continueButton.gameObject.activeInHierarchy)
                    events.SetSelectedGameObject(_menu.continueButton.gameObject);
            }
            if (_openButton != null)
            {
                ShiftColumn(_openButton.gameObject.activeSelf);
                LinkButton(_openButton.gameObject.activeSelf);
            }
            if (_markLabel != null)
            {
                var show = CheatPolicy.CampaignMarked && Menu.IsMenuShown;
                if (_markLabel.gameObject.activeSelf != show)
                {
                    // Where the layout put the version line now (it may have moved since the copy).
                    if (show && _menu != null && _menu.revisionNumber != null) PlaceMark(_markLabel, (RectTransform)_menu.revisionNumber.transform);
                    _markLabel.gameObject.SetActive(show);
                }
            }
        }

        private static bool TrySetup(Menu menu)
        {
            _menu = null;
            _holding = false;
            if (menu.continueButton == null || menu.rootNetConnectUI_ConnectIP == null || menu.genericDialogText == null)
                return false; // not initialised yet
            try
            {
                if (_panel != null) UnityEngine.Object.Destroy(_panel);
                if (_openButton != null) UnityEngine.Object.Destroy(_openButton.gameObject);
                if (_markLabel != null) UnityEngine.Object.Destroy(_markLabel.gameObject);
                _panel = null;
                _openButton = null;
                _markLabel = null;
                _openButton = CreateOpenButton(menu);
                _markLabel = CreateMarkLabel(menu);
                CreatePanel(menu);
                _menu = menu;
                _setupFailed = false;
                Trace.Log("cheat console: set up in the pause menu");
                return true;
            }
            catch (Exception error)
            {
                Trace.Once("cheats.console.setup." + error.Message, "cheat console: setup failed (tried again every few seconds): " + error);
                _setupFailed = true;
                _retryAt = Time.realtimeSinceStartup + 3f;
                return false;
            }
        }

        // ---- building from the menu's pieces ---------------------------------------------------------

        // A copy of a menu object without the game's scripts: only Unity's UI components stay (the
        // copy is made under an inactive holder, so none of the game's scripts ever start).
        private static GameObject CopyClean(GameObject template, Transform parent, string name)
        {
            var holder = new GameObject("K2C holder");
            holder.SetActive(false);
            holder.transform.SetParent(parent, false);
            var copy = UnityEngine.Object.Instantiate(template, holder.transform, false);
            var behaviours = copy.GetComponentsInChildren<MonoBehaviour>(true);
            for (var i = behaviours.Length - 1; i >= 0; i--)
                if (behaviours[i] != null && !IsUnityUi(behaviours[i])) UnityEngine.Object.DestroyImmediate(behaviours[i]);
            foreach (var animator in copy.GetComponentsInChildren<Animator>(true)) UnityEngine.Object.DestroyImmediate(animator);
            copy.transform.SetParent(parent, false);
            UnityEngine.Object.Destroy(holder);
            copy.name = name;
            copy.SetActive(true);
            return copy;
        }

        private static bool IsUnityUi(MonoBehaviour behaviour)
        {
            var space = behaviour.GetType().Namespace ?? "";
            return space == "UnityEngine.UI" || space == "TMPro";
        }

        private static Button MakeButton(GameObject copy, string label, UnityEngine.Events.UnityAction onClick)
        {
            var button = copy.GetComponent<Button>();
            if (button == null)
            {
                // The template's button was one of the game's own kind: a plain one in its place.
                button = copy.AddComponent<Button>();
                button.targetGraphic = copy.GetComponentInChildren<Graphic>(true);
            }
            button.onClick = new Button.ButtonClickedEvent(); // no listeners of the template
            button.onClick.AddListener(onClick);
            button.interactable = true;
            if (button.transition == Selectable.Transition.Animation)
            {
                // The template's looks came from its animator (removed with the game's scripts); its
                // unused colour block tints "normal" to half brightness, so the copy looked disabled
                // next to its neighbours. Normal is full brightness; selected is a warm tint.
                button.transition = Selectable.Transition.ColorTint;
                var colors = ColorBlock.defaultColorBlock;
                colors.highlightedColor = colors.selectedColor = new Color(1f, 0.85f, 0.6f, 1f);
                colors.pressedColor = new Color(0.8f, 0.7f, 0.5f, 1f);
                button.colors = colors;
            }
            var navigation = button.navigation;
            navigation.mode = Navigation.Mode.Automatic;
            button.navigation = navigation;
            SetLabel(copy, label);
            return button;
        }

        private static void SetLabel(GameObject root, string label)
        {
            var text = root.GetComponentInChildren<Text>(true);
            if (text != null)
            {
                text.text = label;
                return;
            }
            var tmp = root.GetComponentInChildren<TMPro.TMP_Text>(true);
            if (tmp != null) tmp.text = label;
        }

        // A copy of the continue button at the end of the main page's buttons.
        private static Button CreateOpenButton(Menu menu)
        {
            var template = menu.continueButton.gameObject;
            var parent = template.transform.parent;
            var copy = CopyClean(template, parent, "K2C Cheats Button");
            var button = MakeButton(copy, ButtonLabel, Open);
            _column = null;
            if (parent.GetComponent<LayoutGroup>() == null)
            {
                // Buttons placed by hand: under the lowest one, one step further down.
                RectTransform lowest = null, above = null;
                foreach (Transform sibling in parent)
                {
                    if (sibling == copy.transform || !(sibling is RectTransform rect) || sibling.GetComponent<Selectable>() == null) continue;
                    if (lowest == null || rect.anchoredPosition.y < lowest.anchoredPosition.y)
                    {
                        above = lowest;
                        lowest = rect;
                    }
                    else if (above == null || rect.anchoredPosition.y < above.anchoredPosition.y) above = rect;
                }
                var mine = (RectTransform)copy.transform;
                if (lowest != null)
                {
                    var step = above != null ? above.anchoredPosition.y - lowest.anchoredPosition.y : lowest.rect.height * 1.2f;
                    if (step <= 1f) step = lowest.rect.height * 1.2f;
                    mine.anchorMin = lowest.anchorMin;
                    mine.anchorMax = lowest.anchorMax;
                    mine.pivot = lowest.pivot;
                    mine.sizeDelta = lowest.sizeDelta;
                    mine.anchoredPosition = lowest.anchoredPosition - new Vector2(0f, step);
                }
            }
            else
            {
                copy.transform.SetAsLastSibling();
                _column = parent.GetComponent<LayoutGroup>();
                _columnPivot = ((RectTransform)parent).pivot;
                _columnShifted = false;
            }
            copy.SetActive(false); // shown while cheats are allowed
            return button;
        }

        // The main page's buttons are a vertical layout group sized to them (ContentSizeFitter)
        // and placed by its pivot, which is in its middle (phone and PC): one more button grows
        // the column half a slot up and half a slot down, onto the difficulty line at the bottom.
        // While the button shows, the pivot is lowered so that the column's lower edge stays where
        // the game has it: pivot = game pivot x (height without the button) / (height with it).
        // The column then grows a whole slot upwards: DEBUG CONSOLE sits where the game puts its
        // last button, and each game button one slot higher. The pivot, not the position: some
        // of the game's menu code moves the column while the menu opens, and the pivot keeps its
        // effect whatever position it is given. Not the group's padding either: whole units only,
        // and a slot is 23.5 units here. Back to the game's pivot when the button hides. The
        // game's buttons have explicit gamepad links, which positions do not change; the new
        // button's are automatic (under SAVE + QUIT).
        private static LayoutGroup _column;
        private static Vector2 _columnPivot;
        private static bool _columnShifted;
        private static float _columnHeight;
        private static float _slot; // column units, for the dump

        private static void ShiftColumn(bool shift)
        {
            if (_column == null) return;
            var rect = (RectTransform)_column.transform;
            if (!shift)
            {
                if (!_columnShifted) return;
                _columnShifted = false;
                rect.pivot = _columnPivot;
                Trace.Log("cheat console: menu column back in place");
                return;
            }
            // Measured on the laid-out column only (a hidden menu lays out no children).
            if (!_column.gameObject.activeInHierarchy) return;
            var height = rect.rect.height;
            if (_columnShifted && Mathf.Abs(height - _columnHeight) < 0.01f) return;
            var fitter = _column.GetComponent<ContentSizeFitter>();
            if (fitter == null || fitter.verticalFit == ContentSizeFitter.FitMode.Unconstrained)
            {
                Trace.Once("cheats.console.column", "cheat console: the menu column is not sized to its buttons; left where the game has it");
                return;
            }
            var spacing = _column is HorizontalOrVerticalLayoutGroup line ? line.spacing : 0f;
            var slot = LayoutUtility.GetPreferredHeight((RectTransform)_openButton.transform) + spacing;
            if (height <= slot) return;
            rect.pivot = new Vector2(_columnPivot.x, _columnPivot.y * (height - slot) / height);
            _columnShifted = true;
            _columnHeight = height;
            _slot = slot;
            Trace.Log("cheat console: menu column one slot up (" + slot.ToString("0.#") + " of " + height.ToString("0.#") +
                      "), pivot " + _columnPivot.y.ToString("0.###") + " -> " + rect.pivot.y.ToString("0.###"));
        }

        // A gamepad or the arrow keys move through the main page by the buttons' explicit links
        // (the game's NavigationOverflow follows them past hidden buttons), and the last shown
        // game button's "down" leads past the new button, which so could be tapped or clicked but
        // not reached. While the button shows it is linked in under that game button: the game
        // button's "down" leads to it, its "up" leads back, and its "down" is where the game
        // button's led (the first shown target along the game's chain). The game sets its links
        // again at times, so this is looked at each time the state is shown; the game's own link
        // is put back when the button hides.
        private static Selectable _linkedAbove;
        private static Selectable _linkedDown; // the game's own "down" of that button

        private static void LinkButton(bool shown)
        {
            if (_openButton == null) return;
            var above = shown ? GameButtonAbove() : null;
            if (_linkedAbove != null && _linkedAbove != above)
            {
                var back = _linkedAbove.navigation;
                if (back.selectOnDown == _openButton)
                {
                    back.selectOnDown = _linkedDown;
                    _linkedAbove.navigation = back;
                }
                _linkedAbove = null;
                _linkedDown = null;
            }
            if (above == null) return;
            var link = above.navigation;
            if (link.mode != Navigation.Mode.Explicit) return; // automatic links find the button by its place
            if (link.selectOnDown != _openButton)
            {
                _linkedAbove = above;
                _linkedDown = link.selectOnDown;
                link.selectOnDown = _openButton;
                above.navigation = link;
            }
            var down = FirstShown(_linkedDown, above);
            var mine = _openButton.navigation;
            if (mine.mode == Navigation.Mode.Explicit && mine.selectOnUp == above && mine.selectOnDown == down &&
                mine.selectOnLeft == link.selectOnLeft && mine.selectOnRight == link.selectOnRight) return;
            mine.mode = Navigation.Mode.Explicit;
            mine.selectOnUp = above;
            mine.selectOnDown = down;
            mine.selectOnLeft = link.selectOnLeft;
            mine.selectOnRight = link.selectOnRight;
            _openButton.navigation = mine;
        }

        // The shown game button just above the new one in the column.
        private static Selectable GameButtonAbove()
        {
            var parent = _openButton.transform.parent;
            if (parent == null) return null;
            for (var index = _openButton.transform.GetSiblingIndex() - 1; index >= 0; index--)
            {
                var sibling = parent.GetChild(index);
                if (!sibling.gameObject.activeInHierarchy) continue;
                var selectable = sibling.GetComponent<Selectable>();
                if (selectable != null && selectable.interactable) return selectable;
            }
            return null;
        }

        // The first shown, usable target along a chain of "down" links (as the game's own
        // navigation walks it); none when the chain ends or comes back to where it started.
        private static Selectable FirstShown(Selectable start, Selectable origin)
        {
            var target = start;
            for (var steps = 0; target != null && steps < 32; steps++)
            {
                if (target == origin || target == _openButton) return null;
                if (target.gameObject.activeInHierarchy && target.interactable) return target;
                target = target.navigation.selectOnDown;
            }
            return null;
        }

        // "CHEATED", in the menu's small type, just above its version line.
        private static Text CreateMarkLabel(Menu menu)
        {
            var template = menu.revisionNumber != null ? menu.revisionNumber.gameObject : null;
            if (template == null) return null;
            var copy = CopyClean(template, template.transform.parent, "K2C Cheated Mark");
            var text = copy.GetComponent<Text>() ?? copy.GetComponentInChildren<Text>(true);
            if (text == null)
            {
                UnityEngine.Object.Destroy(copy);
                return null;
            }
            text.text = "CHEATED";
            text.raycastTarget = false;
            text.horizontalOverflow = HorizontalWrapMode.Overflow;
            // The version line is laid out by a layout group: as one more child the copy would be
            // squeezed into the line (clipping it and the version texts); outside the layout it
            // goes above the line (PlaceMark, each time it is shown).
            var element = copy.GetComponent<LayoutElement>() ?? copy.AddComponent<LayoutElement>();
            element.ignoreLayout = true;
            PlaceMark(text, (RectTransform)template.transform);
            copy.SetActive(false);
            return text;
        }

        private static void PlaceMark(Text mark, RectTransform source)
        {
            if (mark == null || source == null) return;
            var rect = (RectTransform)mark.transform;
            rect.anchorMin = source.anchorMin;
            rect.anchorMax = source.anchorMax;
            rect.pivot = source.pivot;
            rect.sizeDelta = source.sizeDelta;
            rect.anchoredPosition = source.anchoredPosition + new Vector2(0f, Mathf.Max(source.rect.height, mark.fontSize * 1.3f));
            // As wide as the word needs (the version line's box was a unit too narrow for it).
            var wanted = Mathf.Ceil(mark.preferredWidth) + 2f;
            if (rect.rect.width < wanted) rect.SetSizeWithCurrentAnchors(RectTransform.Axis.Horizontal, wanted);
        }

        // The console: a dark sheet over the whole menu with its own canvas order (it draws above
        // and takes the touches and clicks), the answers in the message box's type, the field and
        // two buttons.
        private static void CreatePanel(Menu menu)
        {
            var rootCanvas = menu.continueButton.GetComponentInParent<Canvas>(true);
            if (rootCanvas == null) throw new InvalidOperationException("the menu has no canvas");
            rootCanvas = rootCanvas.rootCanvas;
            var panel = new GameObject("K2C Cheat Console", typeof(RectTransform), typeof(CanvasRenderer), typeof(Image));
            panel.SetActive(false);
            panel.transform.SetParent(rootCanvas.transform, false);
            Stretch((RectTransform)panel.transform, 0f, 0f, 1f, 1f);
            var sheet = panel.GetComponent<Image>();
            sheet.color = new Color(0f, 0f, 0f, 0.85f);
            sheet.raycastTarget = true;
            var canvas = panel.AddComponent<Canvas>();
            canvas.overrideSorting = true;
            canvas.sortingLayerID = rootCanvas.sortingLayerID;
            canvas.sortingOrder = rootCanvas.sortingOrder + 100;
            panel.AddComponent<GraphicRaycaster>();

            var output = CopyClean(menu.genericDialogText.gameObject, panel.transform, "K2C Console Output");
            _output = output.GetComponent<Text>() ?? output.GetComponentInChildren<Text>(true);
            Stretch((RectTransform)output.transform, 0.06f, 0.34f, 0.94f, 0.94f);
            _output.alignment = TextAnchor.UpperLeft;
            _output.horizontalOverflow = HorizontalWrapMode.Wrap;
            _output.verticalOverflow = VerticalWrapMode.Truncate;
            _output.supportRichText = false;
            _output.raycastTarget = false;
            // One size for good (the message box's): the newest lines that fit are shown
            // (Refresh), instead of shrinking the type as lines arrive.
            _output.resizeTextForBestFit = false;
            _output.text = "";

            var fieldCopy = CopyClean(menu.rootNetConnectUI_ConnectIP.gameObject, panel.transform, "K2C Console Field");
            _field = fieldCopy.GetComponent<InputField>();
            if (_field == null) throw new InvalidOperationException("the address field copy has no input field");
            Stretch((RectTransform)fieldCopy.transform, 0.06f, 0.18f, 0.62f, 0.3f);
            PrepareField(_field);

            _runButton = MakeButton(CopyClean(menu.continueButton.gameObject, panel.transform, "K2C Console Run"), "RUN", RunTyped);
            Stretch((RectTransform)_runButton.transform, 0.64f, 0.18f, 0.78f, 0.3f);
            _closeButton = MakeButton(CopyClean(menu.continueButton.gameObject, panel.transform, "K2C Console Close"), "CLOSE", Close);
            Stretch((RectTransform)_closeButton.transform, 0.8f, 0.18f, 0.94f, 0.3f);
            CentreLabel(_runButton);
            CentreLabel(_closeButton);
            LinkSheet();
            _panel = panel;
            _shownVersion = -1;
        }

        // The continue button's label sits where that button's own art wants it (higher than the
        // middle); on these stretched copies it fills the button and is centred.
        private static void CentreLabel(Button button)
        {
            var label = button.GetComponentInChildren<Text>(true);
            if (label == null || label.transform == button.transform) return;
            var rect = label.rectTransform;
            rect.anchorMin = Vector2.zero;
            rect.anchorMax = Vector2.one;
            rect.pivot = new Vector2(0.5f, 0.5f);
            rect.offsetMin = rect.offsetMax = Vector2.zero;
            rect.anchoredPosition = Vector2.zero;
            rect.localScale = Vector3.one;
            label.alignment = TextAnchor.MiddleCenter;
            label.horizontalOverflow = HorizontalWrapMode.Overflow;
            label.verticalOverflow = VerticalWrapMode.Overflow;
        }

        // A gamepad or the arrow keys stay on the sheet: field, RUN and CLOSE in a row, linked
        // to each other only (the copies kept the links of the controls they were made from,
        // which led to the menu's buttons behind the sheet).
        private static void LinkSheet()
        {
            SetNavigation(_field, null, _runButton);
            SetNavigation(_runButton, _field, _closeButton);
            SetNavigation(_closeButton, _runButton, null);
        }

        private static void SetNavigation(Selectable selectable, Selectable left, Selectable right)
        {
            if (selectable == null) return;
            selectable.navigation = new Navigation
            {
                mode = Navigation.Mode.Explicit, selectOnLeft = left, selectOnRight = right, selectOnUp = null, selectOnDown = null,
            };
        }

        private static void PrepareField(InputField field)
        {
            field.onSubmit = new InputField.SubmitEvent();
            field.onEndEdit = new InputField.EndEditEvent();
            field.onValueChanged = new InputField.OnChangeEvent();
            field.contentType = InputField.ContentType.Standard;
            field.lineType = InputField.LineType.SingleLine;
            field.characterValidation = InputField.CharacterValidation.None;
            field.inputType = InputField.InputType.Standard;
            field.keyboardType = TouchScreenKeyboardType.Default;
            field.shouldHideMobileInput = false;
            field.characterLimit = CheatCommand.MaxLineLength;
            field.readOnly = false;
            field.interactable = true;
            field.text = "";
            if (field.placeholder == null && field.textComponent != null)
            {
                var copy = UnityEngine.Object.Instantiate(field.textComponent.gameObject, field.transform, false);
                copy.name = "K2C Hint";
                var hint = copy.GetComponent<Text>();
                hint.raycastTarget = false;
                var colour = hint.color;
                colour.a *= 0.5f;
                hint.color = colour;
                field.placeholder = hint;
            }
            // Text and hint from the left edge: a centred hint put the caret (which starts at the
            // left of the typed text) in its middle.
            if (field.textComponent != null) field.textComponent.alignment = TextAnchor.MiddleLeft;
            if (field.placeholder is Text text)
            {
                text.text = "TYPE A COMMAND, OR HELP";
                text.alignment = TextAnchor.MiddleLeft;
                text.horizontalOverflow = HorizontalWrapMode.Wrap;
                text.verticalOverflow = VerticalWrapMode.Truncate;
            }
            K2C.Mod.Ui.Fields.InsetText(field);
            // Enter on a keyboard, the done key of a phone's keyboard.
            field.onSubmit.AddListener(_ => RunTyped());
        }

        private static void Stretch(RectTransform rect, float minX, float minY, float maxX, float maxY)
        {
            rect.anchorMin = new Vector2(minX, minY);
            rect.anchorMax = new Vector2(maxX, maxY);
            rect.pivot = new Vector2(0.5f, 0.5f);
            rect.offsetMin = rect.offsetMax = Vector2.zero;
            rect.localScale = Vector3.one;
        }

        // ---- using it ------------------------------------------------------------------------------

        /// <summary>Opens the console (the pause menu's "CHEATS" button does this).</summary>
        public static void Open()
        {
            if (!Ready || !CanUse) return;
            if (!_panel.activeSelf)
            {
                _panel.SetActive(true);
                _panel.transform.SetAsLastSibling();
                if (_lines.Count == 0) Append("Type help for the list of commands.");
                Trace.Log("cheat console: opened");
            }
            Refresh();
            Focus();
        }

        public static void Close()
        {
            if (_panel == null || !_panel.activeSelf) return;
            if (_field != null) _field.DeactivateInputField();
            _panel.SetActive(false);
            _refocusFrame = 0;
            HoldGameInput(false, false);
            // The menu gets its "back" again from the next frame on, not in this one: the key that
            // closed the console (Escape, Android's back key) is still down for the menu this frame.
            _releaseFrame = Time.frameCount + 1;
            var events = EventSystem.current;
            if (events != null)
            {
                if (_openButton != null && _openButton.gameObject.activeInHierarchy)
                    events.SetSelectedGameObject(_openButton.gameObject);
                else if (_menu != null && _menu.continueButton != null && _menu.continueButton.gameObject.activeInHierarchy)
                    events.SetSelectedGameObject(_menu.continueButton.gameObject);
            }
            Trace.Log("cheat console: closed");
        }

        /// <summary>Puts the menu's selection on the CHEATS button, as a controller's arrows would (automation).</summary>
        internal static void SelectButton()
        {
            var events = EventSystem.current;
            if (events != null && ButtonVisible) events.SetSelectedGameObject(_openButton.gameObject);
        }

        /// <summary>Types <paramref name="line"/> into the field and presses the run button, as a player does.</summary>
        public static bool TypeAndRun(string line)
        {
            if (!IsOpen || _runButton == null || !_runButton.interactable) return false;
            _field.text = line ?? "";
            _runButton.onClick.Invoke();
            return true;
        }

        private static void Focus()
        {
            if (_field == null) return;
            var events = EventSystem.current;
            if (events != null) events.SetSelectedGameObject(_field.gameObject);
            _field.ActivateInputField();
        }

        private static void RunTyped()
        {
            if (_field == null) return;
            var line = (_field.text ?? "").Trim();
            if (line.Length == 0) return;
            _field.text = "";
            Append("> " + line);
            CheatRunner.Submit(line, result =>
            {
                LastResult = result;
                ResultCount++;
                Append((result.Status == CheatStatus.Refused ? "Refused: " : result.Status == CheatStatus.Failed ? "Not done: " : "") + result.Text);
            });
            // A keyboard keeps typing into the field; a phone's keyboard stays closed until tapped.
            // Asked for the next frame: Enter ends the field's editing right after this runs.
            if (IsOpen && KeepsKeyboardFocus()) _refocusFrame = Time.frameCount + 1;
        }

        private static int _refocusFrame;

        private static void RefocusIfAsked()
        {
            if (_refocusFrame <= 0 || Time.frameCount < _refocusFrame) return;
            _refocusFrame = 0;
            if (IsOpen && _field != null && !_field.isFocused) Focus();
        }

        // Whether the line was run from a keyboard (Enter, on a PC or a phone's or tablet's
        // hardware keyboard), or on a device without an on-screen keyboard (a browser on a PC
        // says it has one): then typing goes on in the field. A phone's on-screen keyboard
        // (its done key, or a tap on RUN) stays closed until the field is tapped again.
        private static bool KeepsKeyboardFocus()
        {
            try
            {
                if (Input.GetKeyDown(KeyCode.Return) || Input.GetKeyDown(KeyCode.KeypadEnter)) return true;
            }
            catch (Exception)
            {
                // no legacy input: decided by the device below
            }
            if (!TouchScreenKeyboard.isSupported) return true;
            return Browser.WebPage.IsWeb && !Browser.WebDevice.Phone;
        }

        private static void Append(string text)
        {
            foreach (var line in (text ?? "").Split('\n')) _lines.Add(line);
            while (_lines.Count > MaxLines) _lines.RemoveAt(0);
            _version++;
            Refresh();
        }

        private static void Refresh()
        {
            if (_output == null) return;
            var header = Header();
            if (header == _shownHeader && _version == _shownVersion) return;
            _shownHeader = header;
            _shownVersion = _version;
            _output.text = Visible(header);
        }

        // The header, a blank line and the newest lines that fit the box at its one size; older
        // lines go off the top (at most ShownLines in any case).
        private static string Visible(string header)
        {
            var box = _output.rectTransform.rect;
            var settings = _output.GetGenerationSettings(new Vector2(box.width, 0f));
            settings.scaleFactor = 1f;
            settings.verticalOverflow = VerticalWrapMode.Overflow;
            var generator = _output.cachedTextGeneratorForLayout;
            var first = _lines.Count;
            var text = header + "\n";
            for (var i = _lines.Count - 1; i >= Math.Max(0, _lines.Count - ShownLines); i--)
            {
                var builder = new StringBuilder(header).Append('\n');
                for (var n = i; n < _lines.Count; n++) builder.Append('\n').Append(_lines[n]);
                var candidate = builder.ToString();
                if (box.height > 1f && generator.GetPreferredHeight(candidate, settings) > box.height + 0.5f) break;
                first = i;
                text = candidate;
            }
            _shownFrom = first;
            return text;
        }

        private static int _shownFrom;

        /// <summary>How many of the console's lines the box shows now (automation).</summary>
        public static int LinesShown => Math.Max(0, _lines.Count - _shownFrom);

        private static string Header()
        {
            var header = !CheatPolicy.HostAllows ? "DEBUG CONSOLE - OFF" :
                CheatPolicy.FollowsHost ? "DEBUG CONSOLE - ON (SET BY THE HOST)" : "DEBUG CONSOLE";
            if (CheatPolicy.InfiniteMoney) header += " - INFINITE MONEY";
            if (CheatPolicy.Invulnerable) header += " - INVULNERABLE";
            if (CheatPolicy.CampaignMarked) header += "\nTHIS CAMPAIGN IS MARKED AS CHEATED";
            return header;
        }

        // ---- inspection (automation) ---------------------------------------------------------------

        /// <summary>The console's objects: name, shown, position and size on the screen (automation).</summary>
        public static string[] Dump()
        {
            var lines = new List<string>();
            if (!Ready)
            {
                lines.Add("not set up" + (_setupFailed ? " (setup failed)" : ""));
                return lines.ToArray();
            }
            lines.Add("screen: " + Screen.width + "x" + Screen.height);
            Describe("button", _openButton != null ? _openButton.gameObject : null, lines);
            if (_openButton != null)
                foreach (Transform sibling in _openButton.transform.parent)
                    if (sibling != _openButton.transform && sibling.GetComponent<Selectable>() != null)
                        Describe("  sibling " + sibling.name, sibling.gameObject, lines);
            DescribeColumn(lines);
            // What the column must stay clear of: the difficulty line, the version line (the
            // revision number's row) and every other control shown with the main page.
            Describe("difficulty", _menu.difficultyContainer, lines);
            var version = _menu.revisionNumber != null ? _menu.revisionNumber.transform.parent : null;
            Describe("version", version != null && version.GetComponent<LayoutGroup>() != null ? version.gameObject :
                _menu.revisionNumber != null ? _menu.revisionNumber.gameObject : null, lines);
            var root = _openButton != null ? _openButton.GetComponentInParent<Canvas>() : null;
            if (root != null)
                foreach (var other in root.rootCanvas.GetComponentsInChildren<Selectable>(false))
                    if (other.transform.parent != _openButton.transform.parent && !other.transform.IsChildOf(_panel.transform) && other.gameObject.activeInHierarchy)
                        Describe("  other " + other.name, other.gameObject, lines);
            Describe("mark", _markLabel != null ? _markLabel.gameObject : null, lines);
            Describe("panel", _panel, lines);
            Describe("output", _output != null ? _output.gameObject : null, lines);
            if (_output != null)
                lines.Add("output lines: " + _lines.Count + " kept, " + LinesShown + " shown; font " + _output.fontSize +
                          (_output.resizeTextForBestFit ? " bestfit" : " fixed") + "; letters the font lacks in the help: \"" +
                          K2C.Mod.Settings.UiDump.Missing(_output.font, CheatCommand.HelpText) + "\"");
            lines.Add("input: field focused=" + (_field != null && _field.isFocused) + " second-player check held=" + _suppressing +
                      " keyboard maps held=" + _heldMaps.Count + " detector handling=" +
                      (InactiveInputDetector.Inst != null ? InactiveInputDetector.Inst.handlingInactiveInput.ToString() : "none"));
            Describe("field", _field != null ? _field.gameObject : null, lines);
            Describe("run", _runButton != null ? _runButton.gameObject : null, lines);
            Describe("close", _closeButton != null ? _closeButton.gameObject : null, lines);
            return lines.ToArray();
        }

        private static void Describe(string label, GameObject target, List<string> lines)
        {
            if (target == null)
            {
                lines.Add(label + ": none");
                return;
            }
            var line = new StringBuilder(label).Append(": ").Append(target.name).Append(target.activeInHierarchy ? " [shown]" : " [hidden]");
            if (target.transform is RectTransform rect) line.Append(ScreenText(rect));
            var text = target.GetComponentInChildren<Text>(true);
            var fit = new StringBuilder();   // appended after the nav links: readers of the line expect them right after the label fields
            if (text != null)
            {
                line.Append(" text=\"").Append(text.text.Replace("\n", "\\n")).Append('"');
                // Whether the label fits its button: the width it wants against the width it has.
                line.Append(" label_w=").Append(text.preferredWidth.ToString("0")).Append(" box_w=")
                    .Append(text.rectTransform.rect.width.ToString("0")).Append(" font=").Append(text.fontSize)
                    .Append(text.resizeTextForBestFit ? " bestfit" : "").Append(" overflow=").Append(text.horizontalOverflow);
                fit.Append(K2C.Mod.Settings.UiDump.Fit(text));
                // Where the label's middle is against its button's (a label off the middle reads as misplaced).
                if (text.transform != target.transform && target.transform is RectTransform own)
                {
                    var labelMiddle = ((RectTransform)text.transform).TransformPoint(((RectTransform)text.transform).rect.center);
                    var ownMiddle = own.TransformPoint(own.rect.center);
                    fit.Append(" label_offset_y=").Append(own.InverseTransformVector(labelMiddle - ownMiddle).y.ToString("0.#"));
                }
            }
            var selectable = target.GetComponent<Selectable>();
            if (selectable != null)
            {
                // Where a gamepad's or the arrow keys' up and down go from here (the game's
                // buttons have explicit links; NavigationOverflow skips hidden ones at run time).
                var navigation = selectable.navigation;
                line.Append(" nav=").Append(navigation.mode)
                    .Append(" up=").Append(NameOf(selectable.FindSelectableOnUp()))
                    .Append(" down=").Append(NameOf(selectable.FindSelectableOnDown()));
            }
            line.Append(fit);
            var components = new List<string>();
            foreach (var component in target.GetComponents<Component>())
                if (component != null && !(component is Transform)) components.Add(component.GetType().Name);
            line.Append(" [").Append(string.Join(",", components.ToArray())).Append(']');
            lines.Add(line.ToString());
        }

        // " screen=(x0,y0)-(x1,y1)": the rectangle in screen pixels, origin bottom left (the menu's
        // canvas is drawn by a camera that moves with the game's, so world corners are not pixels).
        private static string ScreenText(RectTransform rect)
        {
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
            return " screen=(" + min.x.ToString("0") + "," + min.y.ToString("0") + ")-(" + max.x.ToString("0") + "," + max.y.ToString("0") + ")";
        }

        private static string NameOf(Selectable selectable) => selectable != null ? selectable.name.Replace(' ', '_') : "-";

        // The column's layout: the group, its padding now and the game's own top padding, the
        // slot, and what of the column's ancestors could move or size it.
        private static void DescribeColumn(List<string> lines)
        {
            if (_column == null)
            {
                lines.Add("column: none");
                return;
            }
            var padding = _column.padding;
            var line = new StringBuilder("column: ").Append(_column.name).Append(" group=").Append(_column.GetType().Name)
                .Append(" align=").Append(_column.childAlignment)
                .Append(" pad=(").Append(padding.left).Append(',').Append(padding.right).Append(',').Append(padding.top).Append(',').Append(padding.bottom).Append(')')
                .Append(" slot=").Append(_slot.ToString("0.#"))
                .Append(" shifted=").Append(_columnShifted ? "yes" : "no")
                .Append(" pivot_game=").Append(_columnPivot.y.ToString("0.###"));
            if (_column is HorizontalOrVerticalLayoutGroup group)
                line.Append(" spacing=").Append(group.spacing.ToString("0.#")).Append(" control_h=").Append(group.childControlHeight)
                    .Append(" expand_h=").Append(group.childForceExpandHeight);
            var rect = (RectTransform)_column.transform;
            line.Append(ScreenText(rect));
            line.Append(" fitter=").Append(_column.GetComponent<ContentSizeFitter>() != null)
                .Append(" rect_h=").Append(rect.rect.height.ToString("0.#")).Append(" pivot_y=").Append(rect.pivot.y.ToString("0.###"))
                .Append(" pref_h=").Append(LayoutUtility.GetPreferredHeight(rect).ToString("0.#"))
                .Append(" min_h=").Append(LayoutUtility.GetMinHeight(rect).ToString("0.#"))
                .Append(" scale=").Append(rect.lossyScale.y.ToString("0.###"));
            var children = new List<string>();
            foreach (Transform child in rect)
                if (child.gameObject.activeSelf)
                    children.Add(child.name.Replace(' ', '_') + ":" + LayoutUtility.GetPreferredHeight((RectTransform)child).ToString("0.#") + "/" +
                                 ((RectTransform)child).rect.height.ToString("0.#") + "@" + ((RectTransform)child).anchoredPosition.y.ToString("0.#"));
            line.Append(" children=").Append(string.Join(",", children.ToArray()));
            var ancestors = new List<string>();
            for (var parent = _column.transform.parent; parent != null; parent = parent.parent)
            {
                var marks = (parent.GetComponent<LayoutGroup>() != null ? "+layout" : "") + (parent.GetComponent<ContentSizeFitter>() != null ? "+fitter" : "") +
                            (parent.GetComponent<Animator>() != null ? "+animator" : "");
                ancestors.Add(parent.name.Replace(' ', '_') + marks + (parent is RectTransform placed ? "@" + placed.anchoredPosition.y.ToString("0.#") : ""));
            }
            line.Append(" ancestors=").Append(string.Join("<", ancestors.ToArray()));
            lines.Add(line.ToString());
        }
    }
}
