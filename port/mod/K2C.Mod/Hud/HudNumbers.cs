// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Globalization;
using K2C.Mod.Settings;
using Coatsink.Common;
using UnityEngine;
using UnityEngine.UI;

namespace K2C.Mod.Hud
{
    /// <summary>
    /// The coin count and the steed's stamina as numbers next to each local monarch's coin pouch.
    /// Display only: values are read from the player's wallet and steed, nothing is written. Both
    /// are off by default; while both are off nothing is created and the per-frame cost is two
    /// field reads.
    ///
    /// The numbers are drawn in the game's menu font ("Game") or in Unity's built-in font
    /// ("Clear"), in the game's light grey with a one-pixel shadow down and right, as the game's
    /// own story text has. The menu font has no '%': with it the sign is a hand-made pixel
    /// pattern (<see cref="PercentGlyph"/>) beside the digits. They follow the pouch: shown while
    /// it is, faded with it, placed next to it inside the player's own view (HudLayout).
    /// </summary>
    public static class HudNumbers
    {
        public const string CoinsKey = "hud.coins";
        public const string StaminaKey = "hud.stamina";
        public const string SizeKey = "hud.size";
        public const string FontKey = "hud.font";

        /// <summary>The size options: the text is drawn at this many times the game's pixel size (smaller where it would not fit).</summary>
        public static readonly string[] SizeOptions = { "Small", "Medium", "Large" };
        private static readonly int[] SizeMultipliers = { 1, 2, 3 };
        private const int DefaultSize = 0; // Small: the size of the game's own texts

        /// <summary>The font options: the game's menu font, or Unity's built-in font drawn at screen resolution.</summary>
        public static readonly string[] FontOptions = { "Game", "Clear" };
        public const int GameFont = 0, ClearFont = 1;

        /// <summary>The game's menu text colour (measured on its menu texts: 233, 233, 233).</summary>
        public static readonly Color32 TextColour = new Color32(233, 233, 233, 255);

        private static bool _coins;
        private static bool _stamina;
        private static int _size = DefaultSize;
        private static int _fontChoice = GameFont;
        private static float _pixel = 1f; // screen pixels per game (interface) pixel
        private static float _scale = 1f; // screen pixels per text pixel (canvas units; HudLayout.Scale)

        private static GameObject _root;
        private static Canvas _canvas;
        private static readonly Label[] Labels = new Label[2];
        private static readonly string[] Shown = { "", "" };
        private static readonly Rect[] PouchRects = new Rect[2];
        private static readonly Rect[] ViewRects = new Rect[2];
        private static readonly HudSide[] Sides = new HudSide[2];
        private static readonly float[] Alphas = new float[2];
        private static Font _menuFont;
        private static int _menuFontSize;
        private static Font _clearFont;
        private static string _clearSource = "";
        private static float _nextScale;
        private static InterfaceCamera _interfaceCamera;
        private static Texture2D _percent;

        // Metrics of the font in use (canvas units): line height, the digits' bottom and top in a
        // line, and the size of one pixel of the '%' pattern.
        private static Font _font;
        private static int _fontSize;
        private static float _lineHeight = 10f;
        private static float _digitBottom = 2f;
        private static float _glyphPixel = 1f;

        public static void Register()
        {
            ModSettings.RegisterToggle(CoinsKey, "Show coin count",
                "Coins (and gems, if any) as numbers next to the coin pouch while it shows.", false, on => _coins = on);
            ModSettings.RegisterToggle(StaminaKey, "Show stamina",
                "Stamina of the steed in percent, next to the coin pouch. FED: it runs for free. TIRED: it cannot run.", false,
                on => _stamina = on);
            ModSettings.RegisterChoice(SizeKey, "Number size",
                "How large the numbers are: 1, 2 or 3 times a game pixel, smaller where they would not fit.", SizeOptions,
                DefaultSize, index => { _size = index; ApplyScale(); }, () => _coins || _stamina);
            ModSettings.RegisterChoice(FontKey, "Number font",
                "Game: the font of the menus. Clear: a plain font, as sharp as the screen allows.", FontOptions,
                GameFont, index => { _fontChoice = index; Rebuild(); }, () => _coins || _stamina);
            _coins = ModSettings.GetBool(CoinsKey);
            _stamina = ModSettings.GetBool(StaminaKey);
            _size = ModSettings.GetInt(SizeKey);
            _fontChoice = ModSettings.GetInt(FontKey);
        }

        /// <summary>The size option in effect (index into <see cref="SizeOptions"/>).</summary>
        public static int SizeIndex => Mathf.Clamp(_size, 0, SizeMultipliers.Length - 1);

        /// <summary>Text pixels per game pixel for the size in effect, before the cap.</summary>
        public static int Multiplier => SizeMultipliers[SizeIndex];

        /// <summary>The font option in effect (index into <see cref="FontOptions"/>).</summary>
        public static int FontIndex => Mathf.Clamp(_fontChoice, 0, FontOptions.Length - 1);

        /// <summary>Screen pixels per game pixel (the interface's pixel size, which follows the zoom).</summary>
        public static float GamePixel => _pixel;

        /// <summary>Screen pixels per text pixel in effect (the size option, capped to fit the view).</summary>
        public static float TextScale => _scale;

        public static int FontSize => _fontSize;

        /// <summary>The font in use and, for "Clear", where it came from.</summary>
        public static string FontName => _font != null ? _font.name : "";
        public static string ClearSource => _clearSource;

        /// <summary>What a label shows for the player slot (0, 1), "" when it shows nothing.</summary>
        public static string ShownText(int slot) => slot >= 0 && slot < 2 ? Shown[slot] : "";

        /// <summary>The label's opacity (the pouch's), 0 when it is not drawn.</summary>
        public static float Alpha(int slot) => slot >= 0 && slot < 2 ? Alphas[slot] : 0f;

        /// <summary>The player's view the label is kept in (screen pixels) and the side of the pouch it went to.</summary>
        public static Rect ViewRect(int slot) => slot >= 0 && slot < 2 ? ViewRects[slot] : Rect.zero;
        public static string SideName(int slot) => slot >= 0 && slot < 2 ? Sides[slot].ToString().ToLowerInvariant() : "";

        /// <summary>
        /// The label's rectangle and the pouch's rectangle in screen pixels (origin bottom left),
        /// and the label's size in canvas units (text pixels); false when not drawn.
        /// </summary>
        public static bool LabelOnScreen(int slot, out Rect text, out Rect pouch, out Vector2 units)
        {
            text = pouch = Rect.zero;
            units = Vector2.zero;
            var label = slot >= 0 && slot < 2 ? Labels[slot] : null;
            if (label == null || label.Root == null || !label.Root.activeInHierarchy || _canvas == null || !_canvas.enabled) return false;
            var corners = new Vector3[4];
            label.Rect.GetWorldCorners(corners); // a screen overlay canvas: world = screen pixels
            text = Rect.MinMaxRect(corners[0].x, corners[0].y, corners[2].x, corners[2].y);
            pouch = PouchRects[slot];
            units = label.Rect.sizeDelta;
            return true;
        }

        /// <summary>The pieces of a label (texts and '%' signs) with their rectangles in screen pixels (automation).</summary>
        public static List<string> Pieces(int slot)
        {
            var lines = new List<string>();
            var label = slot >= 0 && slot < 2 ? Labels[slot] : null;
            if (label == null || label.Root == null) return lines;
            var corners = new Vector3[4];
            foreach (Transform child in label.Root.transform)
            {
                if (!child.gameObject.activeSelf) continue;
                ((RectTransform)child).GetWorldCorners(corners);
                var text = child.GetComponent<Text>();
                var shadow = child.GetComponent<Shadow>();
                lines.Add((text != null ? "text \"" + text.text + "\"" : "glyph %") + " rect=[" + corners[0].x.ToString("0", CultureInfo.InvariantCulture) + "," +
                          corners[0].y.ToString("0", CultureInfo.InvariantCulture) + "," + (corners[2].x - corners[0].x).ToString("0", CultureInfo.InvariantCulture) + "," +
                          (corners[2].y - corners[0].y).ToString("0", CultureInfo.InvariantCulture) + "]" +
                          (shadow != null ? " shadow=" + (shadow.effectDistance.x * _scale).ToString("0.##", CultureInfo.InvariantCulture) + "px" : ""));
            }
            return lines;
        }

        internal static void Tick()
        {
            if (!_coins && !_stamina)
            {
                if (_root != null) Clear();
                return;
            }
            var managers = SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst : null;
            var game = managers != null ? managers.game : null;
            var kingdom = managers != null ? managers.kingdom : null;
            var showing = game != null && kingdom != null && game.InPlayableState && !MenuOnScreen();
            if (!showing)
            {
                if (_canvas != null) _canvas.enabled = false;
                Shown[0] = Shown[1] = "";
                Alphas[0] = Alphas[1] = 0f;
                return;
            }
            if (!EnsureCanvas()) return;
            _canvas.enabled = true;
            if (Time.unscaledTime >= _nextScale)
            {
                // The interface target follows the zoom and the screen size.
                _nextScale = Time.unscaledTime + 0.25f;
                ApplyScale();
            }
            Show(0, kingdom.playerOne);
            Show(1, kingdom.playerTwo);
        }

        /// <summary>
        /// The game's menu covers the game. Not only Menu.IsMenuShown: the game's own co-op
        /// question (Menu._ShowCoopPrompt) raises the menu's depth and leaves it raised after
        /// "start", though the menu itself is gone, so the flag stays on during split-screen play
        /// until the menu is next opened and closed. The menu's own object is what is on screen.
        /// </summary>
        internal static bool MenuOnScreen()
        {
            if (!Menu.IsMenuShown) return false;
            var menu = SingletonMonoBehaviour<Menu>.InstExists ? SingletonMonoBehaviour<Menu>.Inst : null;
            return menu == null || menu.gameObject.activeInHierarchy || menu.MapState != MapTimelineMenu.State.Closed;
        }

        private static void Clear()
        {
            UnityEngine.Object.Destroy(_root);
            _root = null;
            _canvas = null;
            Labels[0] = Labels[1] = null;
            Shown[0] = Shown[1] = "";
            Alphas[0] = Alphas[1] = 0f;
        }

        // A new font: the labels are made again on the next frame.
        private static void Rebuild()
        {
            if (_root == null) return;
            for (var slot = 0; slot < 2; slot++)
            {
                if (Labels[slot] != null && Labels[slot].Root != null) UnityEngine.Object.Destroy(Labels[slot].Root);
                Labels[slot] = null;
            }
            _font = null;
        }

        // ---- one player ------------------------------------------------------------------------

        private static void Show(int slot, Player player)
        {
            var text = Describe(player);
            var bag = text.Length > 0 ? player.GetCurrencyBag() : null;
            var alpha = bag != null && bag.gameObject.activeInHierarchy ? BagAlpha(bag) : 0f;
            var label = Labels[slot];
            if (label == null) return;
            if (alpha <= 0.004f) text = "";
            if (text.Length > 0 && label.Built != text) Build(label, text);
            if (text.Length > 0 && !Place(slot, bag, label)) text = "";
            Shown[slot] = text;
            Alphas[slot] = text.Length > 0 ? alpha : 0f;
            if (label.Root.activeSelf != text.Length > 0) label.Root.SetActive(text.Length > 0);
            if (text.Length > 0 && Mathf.Abs(label.Group.alpha - alpha) > 0.001f) label.Group.alpha = alpha;
        }

        // How much of the pouch shows: the game fades its three sprites in and out.
        private static float BagAlpha(CurrencyBag bag)
        {
            var alpha = 0f;
            foreach (var sprite in new[] { bag._closed, bag._front, bag._back })
                if (sprite != null && sprite.enabled && sprite.gameObject.activeInHierarchy) alpha = Mathf.Max(alpha, sprite.color.a);
            return Mathf.Clamp01(alpha);
        }

        // The lines shown for a local monarch; "" for no player, a remote one, or nothing to show.
        internal static string Describe(Player player)
        {
            if (player == null || !player.isActiveAndEnabled || !player.hasLocalAuthority) return "";
            var lines = "";
            if (_coins)
            {
                lines = Coins(player.coins, player.gems);
            }
            if (_stamina)
            {
                var steed = player.steed;
                if (steed != null)
                {
                    var line = Stamina(steed.Stamina, steed.IsTired, steed.WellFedTimer > 0f);
                    lines = lines.Length > 0 ? lines + "\n" + line : line;
                }
            }
            return lines;
        }

        // The menu font is drawn in capitals. With gems both numbers are named, so that "36 4"
        // cannot be read as one count.
        internal static string Coins(int coins, int gems) =>
            gems > 0 ? coins.ToString(CultureInfo.InvariantCulture) + " COINS  " + gems.ToString(CultureInfo.InvariantCulture) + " GEMS"
                     : coins.ToString(CultureInfo.InvariantCulture);

        /// <summary>Stamina as the game keeps it (0..1) in whole percent, rounded down so that 100 means full.</summary>
        internal static int StaminaPercent(float stamina) => Mathf.Clamp(Mathf.FloorToInt(stamina * 100f + 0.0001f), 0, 100);

        // "FED": the steed has eaten and runs without using stamina; "TIRED": it cannot run for a while.
        internal static string Stamina(float stamina, bool tired, bool fed) =>
            StaminaPercent(stamina).ToString(CultureInfo.InvariantCulture) + "%" + (tired ? " TIRED" : fed ? " FED" : "");

        // ---- placement ---------------------------------------------------------------------------

        // Next to the pouch, inside the player's own view (HudLayout.Place).
        private static bool Place(int slot, CurrencyBag bag, Label label)
        {
            var cameraHolder = bag.CachedInterfaceCam;
            var camera = cameraHolder != null ? cameraHolder.InterfaceCam : null;
            if (camera == null || _canvas == null) return false;
            var bounds = BagBounds(bag);
            var min = camera.WorldToViewportPoint(bounds.min);
            var max = camera.WorldToViewportPoint(bounds.max);
            var pouch = Rect.MinMaxRect(Mathf.Min(min.x, max.x) * Screen.width, Mathf.Min(min.y, max.y) * Screen.height,
                                        Mathf.Max(min.x, max.x) * Screen.width, Mathf.Max(min.y, max.y) * Screen.height);
            PouchRects[slot] = pouch;
            var view = PlayerView(pouch);
            ViewRects[slot] = new Rect(view.X, view.Y, view.W, view.H);
            var size = label.Units * _scale;
            var placed = HudLayout.Place(new Box(pouch.x, pouch.y, pouch.width, pouch.height), size.x, size.y, view, _scale, out var side);
            Sides[slot] = side;
            label.Rect.sizeDelta = label.Units;
            label.Rect.anchoredPosition = new Vector2(placed.X, placed.Y) / _scale;
            return true;
        }

        // The whole screen, or in split screen the half of the pouch's player.
        private static Box PlayerView(Rect pouch)
        {
            var screen = new Box(0f, 0f, Screen.width, Screen.height);
            var marshaller = SingletonMonoBehaviour<CameraMarshaller>.InstExists ? SingletonMonoBehaviour<CameraMarshaller>.Inst : null;
            var split = marshaller != null && marshaller.camerasCurrentlySplit;
            var horizontal = !split || marshaller.IsSplitOrientationHorizontal();
            return HudLayout.View(screen, split, horizontal, new Box(pouch.x, pouch.y, pouch.width, pouch.height));
        }

        /// <summary>The placement rule for a text of <paramref name="size"/> pixels, the whole screen being the view (automation).</summary>
        public static Rect Layout(Rect pouch, Vector2 size, Vector2 screen, float gap, Rect? view = null)
        {
            var area = view ?? new Rect(0f, 0f, screen.x, screen.y);
            var placed = HudLayout.Place(new Box(pouch.x, pouch.y, pouch.width, pouch.height), size.x, size.y,
                                         new Box(area.x, area.y, area.width, area.height), gap, out _);
            return new Rect(placed.X, placed.Y, placed.W, placed.H);
        }

        private static Bounds BagBounds(CurrencyBag bag)
        {
            Bounds? bounds = null;
            foreach (var sprite in new[] { bag._closed, bag._front, bag._back })
            {
                if (sprite == null || sprite.sprite == null) continue;
                if (bounds == null) bounds = sprite.bounds;
                else
                {
                    var b = bounds.Value;
                    b.Encapsulate(sprite.bounds);
                    bounds = b;
                }
            }
            return bounds ?? new Bounds(bag.transform.position, Vector3.one);
        }

        // ---- the labels ------------------------------------------------------------------------

        // One label: a holder (its alpha follows the pouch) with a text per run of letters and, in
        // the game's font, a pattern image for each '%'.
        private sealed class Label
        {
            public GameObject Root;
            public RectTransform Rect;
            public CanvasGroup Group;
            public readonly List<Text> Texts = new List<Text>();
            public readonly List<RawImage> Glyphs = new List<RawImage>();
            public string Built;
            public Vector2 Units;
        }

        private static Label CreateLabel(int slot)
        {
            var gameObject = new GameObject("K2C HUD P" + (slot + 1), typeof(RectTransform), typeof(CanvasGroup));
            gameObject.transform.SetParent(_root.transform, false);
            var rect = (RectTransform)gameObject.transform;
            rect.anchorMin = rect.anchorMax = Vector2.zero; // positions in screen pixels / scale
            rect.pivot = Vector2.zero;
            var group = gameObject.GetComponent<CanvasGroup>();
            group.interactable = false;
            group.blocksRaycasts = false;
            gameObject.SetActive(false);
            return new Label { Root = gameObject, Rect = rect, Group = group };
        }

        // Lays the label's lines out, centred on each other, in whole canvas units.
        private static void Build(Label label, string value)
        {
            label.Built = value;
            foreach (var text in label.Texts) text.gameObject.SetActive(false);
            foreach (var glyph in label.Glyphs) glyph.gameObject.SetActive(false);
            var usedTexts = 0;
            var usedGlyphs = 0;
            var lines = value.Split('\n');
            var pieces = new List<KeyValuePair<RectTransform, int>>(); // piece, line
            var widths = new float[lines.Length];
            var glyphs = _font == _menuFont;
            for (var line = 0; line < lines.Length; line++)
            {
                var x = 0f;
                var parts = glyphs ? lines[line].Split('%') : new[] { lines[line] };
                for (var n = 0; n < parts.Length; n++)
                {
                    if (parts[n].Length > 0)
                    {
                        var text = TextPiece(label, usedTexts++);
                        text.text = parts[n];
                        var width = Mathf.Ceil(text.preferredWidth);
                        text.rectTransform.sizeDelta = new Vector2(width, _lineHeight);
                        text.rectTransform.anchoredPosition = new Vector2(x, 0f);
                        pieces.Add(new KeyValuePair<RectTransform, int>(text.rectTransform, line));
                        x += width;
                    }
                    if (n < parts.Length - 1)
                    {
                        var glyph = GlyphPiece(label, usedGlyphs++);
                        var side = _glyphPixel * PercentGlyph.Width;
                        glyph.rectTransform.sizeDelta = new Vector2(side, _glyphPixel * PercentGlyph.Height);
                        glyph.rectTransform.anchoredPosition = new Vector2(x, _digitBottom);
                        pieces.Add(new KeyValuePair<RectTransform, int>(glyph.rectTransform, line));
                        x += _glyphPixel * PercentGlyph.Advance;
                    }
                }
                widths[line] = x;
            }
            var widest = 0f;
            foreach (var width in widths) widest = Mathf.Max(widest, width);
            label.Units = new Vector2(widest, _lineHeight * lines.Length);
            foreach (var piece in pieces)
            {
                var offset = Mathf.Floor((widest - widths[piece.Value]) * 0.5f);
                var y = (lines.Length - 1 - piece.Value) * _lineHeight;
                piece.Key.anchoredPosition += new Vector2(offset, y);
                piece.Key.gameObject.SetActive(true);
            }
            label.Rect.sizeDelta = label.Units;
        }

        private static Text TextPiece(Label label, int index)
        {
            if (index < label.Texts.Count) return label.Texts[index];
            var gameObject = new GameObject("text", typeof(RectTransform));
            gameObject.transform.SetParent(label.Root.transform, false);
            var rect = (RectTransform)gameObject.transform;
            rect.anchorMin = rect.anchorMax = rect.pivot = Vector2.zero;
            var text = gameObject.AddComponent<Text>();
            text.font = _font;
            text.fontSize = _fontSize;
            text.color = TextColour;
            text.raycastTarget = false;
            text.supportRichText = false;
            text.horizontalOverflow = HorizontalWrapMode.Overflow;
            text.verticalOverflow = VerticalWrapMode.Overflow;
            text.alignment = TextAnchor.MiddleLeft;
            AddShadow(gameObject);
            label.Texts.Add(text);
            return text;
        }

        private static RawImage GlyphPiece(Label label, int index)
        {
            if (index < label.Glyphs.Count) return label.Glyphs[index];
            var gameObject = new GameObject("percent", typeof(RectTransform));
            gameObject.transform.SetParent(label.Root.transform, false);
            var rect = (RectTransform)gameObject.transform;
            rect.anchorMin = rect.anchorMax = rect.pivot = Vector2.zero;
            var image = gameObject.AddComponent<RawImage>();
            image.texture = PercentTexture();
            image.color = TextColour;
            image.raycastTarget = false;
            AddShadow(gameObject);
            label.Glyphs.Add(image);
            return image;
        }

        // One game pixel down and right, black and opaque (one text pixel when the text is drawn
        // smaller than the game's pixel); set again with the scale.
        private static void AddShadow(GameObject gameObject)
        {
            var shadow = gameObject.AddComponent<Shadow>();
            shadow.effectColor = Color.black;
            shadow.useGraphicAlpha = true;
            shadow.effectDistance = ShadowDistance();
        }

        private static Vector2 ShadowDistance()
        {
            var units = HudLayout.ShadowPixels(_pixel, _scale) / Mathf.Max(1f, _scale);
            return new Vector2(units, -units);
        }

        private static Texture2D PercentTexture()
        {
            if (_percent != null) return _percent;
            _percent = new Texture2D(PercentGlyph.Width, PercentGlyph.Height, TextureFormat.RGBA32, false)
            {
                name = "K2C percent",
                filterMode = FilterMode.Point,
                wrapMode = TextureWrapMode.Clamp,
                hideFlags = HideFlags.DontSave,
            };
            var alpha = PercentGlyph.Alpha();
            var pixels = new Color32[alpha.Length];
            for (var n = 0; n < alpha.Length; n++) pixels[n] = new Color32(255, 255, 255, alpha[n]);
            _percent.SetPixels32(pixels);
            _percent.Apply(false, false);
            return _percent;
        }

        // ---- the canvas ------------------------------------------------------------------------

        // A screen overlay canvas below the game's menus. Its scale follows the game's pixel size:
        // one interface pixel is (screen height / interface target height) screen pixels.
        private static bool EnsureCanvas()
        {
            if (_root == null)
            {
                if (!FindMenuFont()) return false;
                _root = new GameObject("K2C HUD", typeof(RectTransform));
                UnityEngine.Object.DontDestroyOnLoad(_root);
                _canvas = _root.AddComponent<Canvas>();
                _canvas.renderMode = RenderMode.ScreenSpaceOverlay;
                _canvas.sortingOrder = -100;
                _canvas.pixelPerfect = true;
            }
            if (_font == null || Labels[0] == null)
            {
                ChooseFont();
                for (var slot = 0; slot < 2; slot++)
                {
                    if (Labels[slot] != null && Labels[slot].Root != null) UnityEngine.Object.Destroy(Labels[slot].Root);
                    Labels[slot] = CreateLabel(slot);
                }
                Measure();
                ApplyScale();
                Trace.Log("hud: numbers shown (font " + _font.name + " " + _fontSize + ", line " + _lineHeight + ", scale " + _canvas.scaleFactor + ")");
            }
            return _canvas != null;
        }

        private static void ChooseFont()
        {
            _font = _menuFont;
            _fontSize = _menuFontSize;
            if (FontIndex == ClearFont && FindClearFont())
            {
                _font = _clearFont;
                // A little larger than the menu font: its letters are drawn smooth, not on a grid.
                _fontSize = Mathf.RoundToInt(_menuFontSize * 1.25f);
            }
        }

        // The font's line height and where its digits sit in a line, measured with the
        // generator the labels use (canvas units at scale 1), and the size of a '%' pixel.
        private static void Measure()
        {
            var probe = new GameObject("K2C HUD probe", typeof(RectTransform));
            try
            {
                probe.transform.SetParent(_root.transform, false);
                var rect = (RectTransform)probe.transform;
                rect.pivot = Vector2.zero;
                var text = probe.AddComponent<Text>();
                text.font = _font;
                text.fontSize = _fontSize;
                text.horizontalOverflow = HorizontalWrapMode.Overflow;
                text.verticalOverflow = VerticalWrapMode.Overflow;
                text.alignment = TextAnchor.MiddleLeft;
                var generator = new TextGenerator();
                var settings = text.GetGenerationSettings(new Vector2(200f, 100f));
                settings.scaleFactor = 1f;
                _lineHeight = Mathf.Max(4f, Mathf.Ceil(generator.GetPreferredHeight("0", settings)));
                settings = text.GetGenerationSettings(new Vector2(200f, _lineHeight));
                settings.scaleFactor = 1f;
                settings.pivot = Vector2.zero;
                generator.Populate("0", settings);
                float bottom = float.MaxValue, top = float.MinValue;
                foreach (var vertex in generator.verts)
                {
                    bottom = Mathf.Min(bottom, vertex.position.y);
                    top = Mathf.Max(top, vertex.position.y);
                }
                if (top > bottom)
                {
                    _glyphPixel = Mathf.Max(1f, Mathf.Round((top - bottom) / PercentGlyph.Height));
                    _digitBottom = Mathf.Round(bottom);
                }
                else
                {
                    _glyphPixel = Mathf.Max(1f, Mathf.Round(_fontSize / 8f));
                    _digitBottom = Mathf.Floor((_lineHeight - _glyphPixel * PercentGlyph.Height) * 0.5f);
                }
            }
            catch (Exception error)
            {
                Trace.Once("hud.measure", "hud: font metrics not measured (" + error.Message + "); defaults used");
            }
            finally
            {
                UnityEngine.Object.Destroy(probe);
            }
        }

        private static void ApplyScale()
        {
            if (_canvas == null) return;
            var target = 0;
            try
            {
                if (_interfaceCamera == null) _interfaceCamera = UnityEngine.Object.FindAnyObjectByType<InterfaceCamera>();
                var interfaceCamera = _interfaceCamera;
                if (interfaceCamera != null && interfaceCamera.InterfaceTarget != null) target = interfaceCamera.InterfaceTarget.height;
            }
            catch (Exception)
            {
                target = 0;
            }
            _pixel = target > 0 ? Mathf.Max(1f, Mathf.Round(Screen.height / (float)target)) : Mathf.Max(1f, Mathf.Round(Screen.height / 270f));
            // Whole multiples of a screen pixel, so the pixel font stays crisp, and no taller than
            // a twelfth of the player's view (half the screen in split screen) for two lines.
            var marshaller = SingletonMonoBehaviour<CameraMarshaller>.InstExists ? SingletonMonoBehaviour<CameraMarshaller>.Inst : null;
            var halfHeight = marshaller != null && marshaller.camerasCurrentlySplit && marshaller.IsSplitOrientationHorizontal();
            var viewHeight = halfHeight ? Mathf.Floor(Screen.height * 0.5f) : Screen.height;
            var scale = HudLayout.Scale(_pixel, Multiplier, viewHeight, _lineHeight * 2f);
            if (Math.Abs(scale - _scale) > 0.0001f || Math.Abs(_canvas.scaleFactor - scale) > 0.0001f)
            {
                _scale = scale;
                _canvas.scaleFactor = scale;
            }
            var distance = ShadowDistance();
            foreach (var label in Labels)
            {
                if (label == null || label.Root == null) continue;
                foreach (var shadow in label.Root.GetComponentsInChildren<Shadow>(true))
                    if (shadow.effectDistance != distance) shadow.effectDistance = distance;
            }
        }

        // The font of the game's menu texts (a pixel font) and the size the menu uses it at.
        private static bool FindMenuFont()
        {
            if (_menuFont != null) return true;
            if (!SingletonMonoBehaviour<Menu>.InstExists) return false;
            var menu = SingletonMonoBehaviour<Menu>.Inst;
            Text sample = null;
            if (menu.zoom != null) sample = menu.zoom;
            if (sample == null || sample.font == null)
                foreach (var text in menu.GetComponentsInChildren<Text>(true))
                    if (text.font != null) { sample = text; break; }
            if (sample == null || sample.font == null) return false;
            _menuFont = sample.font;
            _menuFontSize = Mathf.Max(8, sample.fontSize);
            return true;
        }

        // Unity's built-in font (part of the player's built-in resources, on Android too); a
        // system font when a player lacks it.
        private static bool FindClearFont()
        {
            if (_clearFont != null) return true;
            try
            {
                _clearFont = Resources.GetBuiltinResource<Font>("LegacyRuntime.ttf");
                if (_clearFont != null) _clearSource = "builtin LegacyRuntime.ttf";
            }
            catch (Exception error)
            {
                Trace.Once("hud.clearfont", "hud: the built-in font is missing (" + error.Message + ")");
            }
            if (_clearFont == null)
            {
                try
                {
                    _clearFont = Font.CreateDynamicFontFromOSFont(new[] { "Roboto", "Noto Sans", "Arial", "DejaVu Sans", "Liberation Sans" }, 16);
                    if (_clearFont != null) _clearSource = "system font " + string.Join("/", _clearFont.fontNames ?? new string[0]);
                }
                catch (Exception error)
                {
                    Trace.Once("hud.osfont", "hud: no system font either (" + error.Message + "); the game's font is used");
                }
            }
            if (_clearFont != null) Trace.Log("hud: clear font from " + _clearSource);
            return _clearFont != null;
        }

        internal static float CanvasScale => _canvas != null ? _canvas.scaleFactor : 0f;

        /// <summary>The game's menu font and the size the menu draws it at (the network overlay draws as the numbers do); null before a menu exists.</summary>
        internal static Font MenuFont(out int size)
        {
            size = FindMenuFont() ? _menuFontSize : 0;
            return size > 0 ? _menuFont : null;
        }

        /// <summary>
        /// The pouch of <paramref name="player"/> in screen pixels (origin bottom left) while it is
        /// shown, whether or not numbers are drawn beside it (the network overlay keeps clear of it).
        /// </summary>
        internal static bool PouchOnScreen(Player player, out Rect pouch)
        {
            pouch = Rect.zero;
            if (player == null || !player.isActiveAndEnabled) return false;
            var bag = player.GetCurrencyBag();
            if (bag == null || !bag.gameObject.activeInHierarchy || BagAlpha(bag) <= 0.004f) return false;
            var cameraHolder = bag.CachedInterfaceCam;
            var camera = cameraHolder != null ? cameraHolder.InterfaceCam : null;
            if (camera == null) return false;
            var bounds = BagBounds(bag);
            var min = camera.WorldToViewportPoint(bounds.min);
            var max = camera.WorldToViewportPoint(bounds.max);
            pouch = Rect.MinMaxRect(Mathf.Min(min.x, max.x) * Screen.width, Mathf.Min(min.y, max.y) * Screen.height,
                                    Mathf.Max(min.x, max.x) * Screen.width, Mathf.Max(min.y, max.y) * Screen.height);
            return true;
        }

        internal static void Rescale() => ApplyScale();
    }
}
