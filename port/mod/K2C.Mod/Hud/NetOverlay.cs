// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using Coatsink.Common;
using K2C.Mod.Net;
using K2C.Mod.Settings;
using UnityEngine;
using UnityEngine.UI;
using AutomationExtensions = K2C.Mod.Automation.Extensions;

namespace K2C.Mod.Hud
{
    /// <summary>
    /// The network overlay (docs/port/network-overlay.md): the Mod page's "Network info" choice.
    /// Compact is one line in the top right corner ("P2P 23 MS" with a path mark); Detailed adds
    /// the role, the peers with their names, a one-minute round-trip graph per peer coloured by
    /// path, the rates and the connection in words. Drawn as the coin and stamina numbers are: a
    /// screen canvas of its own under the menus that takes no input, the game's menu font, and no
    /// image assets (the mark and the graphs are small textures made here). Display only: it
    /// reads the session's counters (Net/SessionPeers.cs) and never an address.
    /// </summary>
    internal static class NetOverlay
    {
        public const string Key = "net.overlay";
        public const string Label = "Network info";
        public static readonly string[] Options = { "Off", "Compact", "Detailed" };

        // At most 125 letters, only letters the menu font has (tests/unit/test_ui_rules.py).
        public const string Description =
            "Ping and path (direct or server) while online. Detailed adds each player, a one minute graph and traffic. No addresses.";

        private static readonly Color32 DirectColour = new Color32(130, 220, 120, 255);
        private static readonly Color32 RelayColour = new Color32(240, 160, 90, 255);
        private static readonly Color32 UnknownColour = new Color32(150, 150, 150, 255);
        private static readonly Color Backdrop = new Color(0f, 0f, 0f, 0.5f);

        // The path marks, 5 x 5 (top row first): a straight line between two dots for direct, a
        // line bent through a middle dot for the relay.
        private static readonly string[] DirectMark = { ".....", "#...#", "#####", "#...#", "....." };
        private static readonly string[] RelayMark = { ".....", "#...#", ".#.#.", "..#..", "....." };

        private static OverlayLevel _level = OverlayLevel.Off;
        private static bool _registered;

        private static GameObject _root;
        private static Canvas _canvas;
        private static RectTransform _panel;
        private static RawImage _backdrop;
        private static RawImage _mark;
        private static Texture2D _directMark, _relayMark;
        private static readonly List<Text> Lines = new List<Text>();
        private static readonly List<RawImage> Graphs = new List<RawImage>();
        private static readonly List<Texture2D> GraphTextures = new List<Texture2D>();
        private static readonly List<Text> GraphTops = new List<Text>();
        private static Color32[] _graphPixels;
        private static Font _font;
        private static int _fontSize;
        private static float _lineHeight = 10f;
        private static float _nextUpdate;
        private static bool _dirty = true;
        private static InterfaceCamera _interfaceCamera;

        // What is shown (automation).
        private static bool _shown;
        private static string _compact = "";
        private static bool _compactDirect;
        private static string[] _lines = new string[0];
        private static Rect _screenRect;
        private static float _scale = 1f;
        private static int _peers;
        private static string _hiddenWhy = "off";

        public static OverlayLevel Level => _level;

        internal static void Register()
        {
            if (_registered) return;
            _registered = true;
            try
            {
                ModSettings.RegisterChoice(Key, Label, Description, Options, 0, value => SetLevel(value));
                SetLevel(ModSettings.GetInt(Key));
                Session.PathChanged += (peer, direct) => _dirty = true;
                AutomationExtensions.Register("mod_netinfo", Command);
            }
            catch (Exception error)
            {
                Debug.LogWarning("[K2C] network overlay: its Mod page entry could not be registered: " + error);
            }
        }

        private static void SetLevel(int value)
        {
            var level = (OverlayLevel)Mathf.Clamp(value, 0, 2);
            if (level == _level) return;
            _level = level;
            _dirty = true;
            Trace.Log("net overlay: " + level.ToString().ToLowerInvariant());
            if (level == OverlayLevel.Off) Clear();
            else if (_root != null) Rebuild();
        }

        // ---- per frame (LateUpdate, after the game moved the pouch) --------------------------------

        internal static void Tick()
        {
            if (_level == OverlayLevel.Off)
            {
                if (_root != null) Clear();
                _shown = false;
                _hiddenWhy = "off";
                return;
            }
            var why = HiddenBecause();
            if (why != null)
            {
                if (_canvas != null) _canvas.enabled = false;
                _shown = false;
                _hiddenWhy = why;
                return;
            }
            if (!EnsureCanvas()) return;
            _hiddenWhy = "";
            var now = Time.unscaledTime;
            if (!_dirty && now < _nextUpdate && _canvas.enabled) return;
            _dirty = false;
            // Compact at 2 Hz; Detailed at 1 Hz, as the sampler takes its samples (and at once on a path change).
            _nextUpdate = now + (_level == OverlayLevel.Compact ? 0.5f : 1f);
            _canvas.enabled = true;
            Draw(Session.OverlaySnapshot());
            _shown = true;
        }

        // Only during a session, in play, and not while the menu covers the game (the network
        // panel in the menu already names the path).
        private static string HiddenBecause()
        {
            if (!Session.Busy) return "no session";
            var managers = SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst : null;
            var game = managers != null ? managers.game : null;
            if (game == null || !game.InPlayableState) return "not in play";
            if (HudNumbers.MenuOnScreen()) return "menu";
            return null;
        }

        private static void Clear()
        {
            if (_root != null) UnityEngine.Object.Destroy(_root);
            _root = null;
            _canvas = null;
            _panel = null;
            _backdrop = _mark = null;
            Lines.Clear();
            Graphs.Clear();
            GraphTops.Clear();
            foreach (var texture in GraphTextures)
                if (texture != null) UnityEngine.Object.Destroy(texture);
            GraphTextures.Clear();
            _shown = false;
            _compact = "";
            _lines = new string[0];
        }

        // A new level: the pieces are made again.
        private static void Rebuild()
        {
            Clear();
            _dirty = true;
        }

        // ---- the canvas ----------------------------------------------------------------------------

        private static bool EnsureCanvas()
        {
            if (_root != null) return true;
            _font = HudNumbers.MenuFont(out _fontSize);
            if (_font == null) return false;
            _root = new GameObject("K2C network info", typeof(RectTransform));
            UnityEngine.Object.DontDestroyOnLoad(_root);
            _canvas = _root.AddComponent<Canvas>();
            _canvas.renderMode = RenderMode.ScreenSpaceOverlay;
            _canvas.sortingOrder = -99; // under the game's menus, over the numbers' layer
            _canvas.pixelPerfect = true;
            // No raycaster: the overlay never takes a touch or a click.
            var group = _root.AddComponent<CanvasGroup>();
            group.interactable = false;
            group.blocksRaycasts = false;
            var panel = new GameObject("panel", typeof(RectTransform));
            panel.transform.SetParent(_root.transform, false);
            _panel = (RectTransform)panel.transform;
            _panel.anchorMin = _panel.anchorMax = Vector2.zero;
            _panel.pivot = new Vector2(1f, 1f);
            _backdrop = Image(_panel, "backdrop", Texture2D.whiteTexture);
            _backdrop.color = Backdrop;
            _mark = Image(_panel, "mark", null);
            Measure();
            return true;
        }

        private static RawImage Image(Transform parent, string name, Texture texture)
        {
            var piece = new GameObject(name, typeof(RectTransform));
            piece.transform.SetParent(parent, false);
            var rect = (RectTransform)piece.transform;
            rect.anchorMin = rect.anchorMax = new Vector2(0f, 1f);
            rect.pivot = new Vector2(0f, 1f);
            var image = piece.AddComponent<RawImage>();
            image.texture = texture;
            image.raycastTarget = false;
            return image;
        }

        private static Text Line(int index)
        {
            while (Lines.Count <= index) Lines.Add(MakeText("line " + Lines.Count));
            return Lines[index];
        }

        private static Text MakeText(string name)
        {
            {
                var piece = new GameObject(name, typeof(RectTransform));
                piece.transform.SetParent(_panel, false);
                var rect = (RectTransform)piece.transform;
                rect.anchorMin = rect.anchorMax = new Vector2(0f, 1f);
                rect.pivot = new Vector2(0f, 1f);
                var text = piece.AddComponent<Text>();
                text.font = _font;
                text.fontSize = _fontSize;
                text.color = HudNumbers.TextColour;
                text.alignment = TextAnchor.UpperLeft;
                text.horizontalOverflow = HorizontalWrapMode.Overflow;
                text.verticalOverflow = VerticalWrapMode.Overflow;
                text.raycastTarget = false;
                text.supportRichText = false; // a name is shown as typed, never as markup
                var shadow = piece.AddComponent<Shadow>();
                shadow.effectColor = Color.black;
                shadow.effectDistance = new Vector2(1f, -1f);
                return text;
            }
        }

        private static RawImage Graph(int index, out Texture2D texture, out Text top)
        {
            while (Graphs.Count <= index)
            {
                var made = new Texture2D(NetOverlayText.GraphWidth, NetOverlayText.GraphHeight, TextureFormat.RGBA32, false)
                {
                    name = "K2C network graph",
                    filterMode = FilterMode.Point,
                    wrapMode = TextureWrapMode.Clamp,
                    hideFlags = HideFlags.DontSave,
                };
                GraphTextures.Add(made);
                Graphs.Add(Image(_panel, "graph " + Graphs.Count, made));
                GraphTops.Add(MakeText("graph top " + GraphTops.Count)); // the scale, beside the graph
            }
            texture = GraphTextures[index];
            top = GraphTops[index];
            return Graphs[index];
        }

        private static void Measure()
        {
            try
            {
                var text = Line(0);
                var generator = new TextGenerator();
                var settings = text.GetGenerationSettings(new Vector2(400f, 100f));
                settings.scaleFactor = 1f;
                _lineHeight = Mathf.Max(4f, Mathf.Ceil(generator.GetPreferredHeight("0", settings)));
            }
            catch (Exception error)
            {
                Trace.Once("netinfo.measure", "net overlay: font metrics not measured (" + error.Message + ")");
            }
        }

        private static float Width(Text text, string line)
        {
            var generator = new TextGenerator();
            var settings = text.GetGenerationSettings(new Vector2(4000f, 100f));
            settings.scaleFactor = 1f;
            return Mathf.Ceil(generator.GetPreferredWidth(line, settings));
        }

        // ---- drawing -------------------------------------------------------------------------------

        private static void Draw(OverlaySnapshot snapshot)
        {
            _peers = snapshot.Peers.Count;
            _compact = NetOverlayText.Compact(snapshot);
            _compactDirect = NetOverlayText.CompactDirect(snapshot);
            float width, height;
            var used = 0;
            var graphs = 0;
            const float pad = 2f;
            if (_level == OverlayLevel.Compact)
            {
                _lines = new[] { _compact };
                _backdrop.enabled = false;
                // The mark: 5 x 5 texels drawn at a texel per text pixel, before the words.
                var markSize = Mathf.Max(5f, Mathf.Round(_lineHeight * 0.6f / 5f) * 5f);
                _mark.enabled = true;
                _mark.texture = MarkTexture(_compactDirect);
                _mark.color = Color.white;
                var markRect = _mark.rectTransform;
                markRect.sizeDelta = new Vector2(markSize, markSize);
                markRect.anchoredPosition = new Vector2(0f, -Mathf.Floor((_lineHeight - markSize) * 0.5f));
                var text = Line(0);
                text.enabled = true;
                text.text = _compact;
                var textWidth = Width(text, _compact);
                text.rectTransform.sizeDelta = new Vector2(textWidth, _lineHeight);
                text.rectTransform.anchoredPosition = new Vector2(markSize + 3f, 0f);
                used = 1;
                width = markSize + 3f + textWidth;
                height = _lineHeight;
            }
            else
            {
                _mark.enabled = false;
                var lines = NetOverlayText.Detailed(snapshot);
                var shown = new List<string>();
                var y = -pad;
                width = 0f;
                foreach (var line in lines)
                {
                    if (line.IsGraph)
                    {
                        var peer = snapshot.Peers[line.Graph];
                        var image = Graph(graphs, out var texture, out var topText);
                        DrawGraph(texture, peer, out var top);
                        image.enabled = true;
                        image.rectTransform.sizeDelta = new Vector2(NetOverlayText.GraphWidth, NetOverlayText.GraphHeight);
                        image.rectTransform.anchoredPosition = new Vector2(pad + 8f, y);
                        var label = "TOP " + top + " MS";
                        topText.enabled = true;
                        topText.text = label;
                        var labelWidth = Width(topText, label);
                        topText.rectTransform.sizeDelta = new Vector2(labelWidth, _lineHeight);
                        topText.rectTransform.anchoredPosition = new Vector2(pad + 8f + NetOverlayText.GraphWidth + 3f, y);
                        width = Mathf.Max(width, 8f + NetOverlayText.GraphWidth + 3f + labelWidth);
                        shown.Add("[graph " + top + " MS]");
                        y -= NetOverlayText.GraphHeight + 1f;
                        graphs++;
                        continue;
                    }
                    var text = Line(used++);
                    text.enabled = true;
                    text.text = line.Text;
                    var lineWidth = Width(text, line.Text);
                    text.rectTransform.sizeDelta = new Vector2(lineWidth, _lineHeight);
                    text.rectTransform.anchoredPosition = new Vector2(pad, y);
                    width = Mathf.Max(width, lineWidth);
                    shown.Add(line.Text);
                    y -= _lineHeight;
                }
                _lines = shown.ToArray();
                width += pad * 2f;
                height = -y + pad;
                _backdrop.enabled = true;
                _backdrop.rectTransform.sizeDelta = new Vector2(width, height);
                _backdrop.rectTransform.anchoredPosition = Vector2.zero;
            }
            // What is not used this time is hidden.
            for (var i = used; i < Lines.Count; i++) Lines[i].enabled = false;
            for (var i = graphs; i < Graphs.Count; i++)
            {
                Graphs[i].enabled = false;
                GraphTops[i].enabled = false;
            }
            Place(width, height);
        }

        private static Texture2D MarkTexture(bool direct)
        {
            if (direct && _directMark != null) return _directMark;
            if (!direct && _relayMark != null) return _relayMark;
            var rows = direct ? DirectMark : RelayMark;
            var colour = direct ? DirectColour : RelayColour;
            var texture = new Texture2D(5, 5, TextureFormat.RGBA32, false)
            {
                name = direct ? "K2C direct mark" : "K2C relay mark",
                filterMode = FilterMode.Point,
                wrapMode = TextureWrapMode.Clamp,
                hideFlags = HideFlags.DontSave,
            };
            var pixels = new Color32[25];
            for (var y = 0; y < 5; y++)
                for (var x = 0; x < 5; x++)
                    pixels[(4 - y) * 5 + x] = rows[y][x] == '#' ? colour : new Color32(0, 0, 0, 0); // texture row 0 is the bottom
            texture.SetPixels32(pixels);
            texture.Apply(false, false);
            if (direct) _directMark = texture;
            else _relayMark = texture;
            return texture;
        }

        private static void DrawGraph(Texture2D texture, OverlayPeer peer, out int top)
        {
            var cells = NetOverlayText.GraphCells(peer.Graph, peer.GraphPath, out top);
            if (_graphPixels == null || _graphPixels.Length != cells.Length) _graphPixels = new Color32[cells.Length];
            var empty = new Color32(255, 255, 255, 28); // a faint ground, so an empty minute still shows its box
            for (var i = 0; i < cells.Length; i++)
            {
                switch (cells[i])
                {
                    case NetOverlayText.CellDirect: _graphPixels[i] = DirectColour; break;
                    case NetOverlayText.CellRelay: _graphPixels[i] = RelayColour; break;
                    case NetOverlayText.CellUnknown: _graphPixels[i] = UnknownColour; break;
                    default: _graphPixels[i] = empty; break;
                }
            }
            texture.SetPixels32(_graphPixels);
            texture.Apply(false, false);
        }

        // ---- placement -----------------------------------------------------------------------------

        // The top right of the safe area, two game pixels in; Detailed at most a third of the
        // screen wide and half of it high (the text scale is lowered to fit); moved down below
        // the coin pouch and its numbers if it would cover them. The pause corner is top left.
        private static void Place(float width, float height)
        {
            var pixel = GamePixel();
            var safe = Screen.safeArea;
            var scale = pixel;
            if (_level == OverlayLevel.Detailed)
            {
                var fit = Mathf.Min(Screen.width / 3f / Mathf.Max(1f, width), Screen.height / 2f / Mathf.Max(1f, height));
                if (fit < scale) scale = fit >= 1f ? Mathf.Floor(fit) : fit;
            }
            else
            {
                var fit = (safe.width - 4f * pixel) / Mathf.Max(1f, width);
                if (fit < scale) scale = fit >= 1f ? Mathf.Floor(fit) : fit;
            }
            scale = Mathf.Max(0.25f, scale);
            if (Math.Abs(_canvas.scaleFactor - scale) > 0.0001f) _canvas.scaleFactor = scale;
            _scale = scale;
            var right = safe.xMax - 2f * pixel;
            var top = safe.yMax - 2f * pixel;
            var size = new Vector2(width * scale, height * scale);
            var rect = new Rect(right - size.x, top - size.y, size.x, size.y);
            foreach (var obstacle in Obstacles())
            {
                if (!rect.Overlaps(obstacle)) continue;
                var y = obstacle.yMin - 2f * pixel - size.y;
                if (y >= safe.yMin) rect.y = y;
            }
            _panel.sizeDelta = new Vector2(width, height);
            _panel.anchoredPosition = new Vector2(rect.xMax, rect.yMax) / scale;
            _screenRect = rect;
        }

        private static IEnumerable<Rect> Obstacles()
        {
            var list = new List<Rect>();
            var managers = SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst : null;
            var kingdom = managers != null ? managers.kingdom : null;
            if (kingdom != null)
            {
                if (HudNumbers.PouchOnScreen(kingdom.playerOne, out var one)) list.Add(one);
                if (HudNumbers.PouchOnScreen(kingdom.playerTwo, out var two)) list.Add(two);
            }
            for (var slot = 0; slot < 2; slot++)
                if (HudNumbers.LabelOnScreen(slot, out var text, out _, out _)) list.Add(text);
            list.Sort((a, b) => b.yMax.CompareTo(a.yMax)); // the highest first, so that moving down passes each in turn
            return list;
        }

        // Screen pixels per game (interface) pixel, as the numbers use it.
        private static float GamePixel()
        {
            var target = 0;
            try
            {
                if (_interfaceCamera == null) _interfaceCamera = UnityEngine.Object.FindAnyObjectByType<InterfaceCamera>();
                if (_interfaceCamera != null && _interfaceCamera.InterfaceTarget != null) target = _interfaceCamera.InterfaceTarget.height;
            }
            catch (Exception)
            {
                target = 0;
            }
            return target > 0 ? Mathf.Max(1f, Mathf.Round(Screen.height / (float)target)) : Mathf.Max(1f, Mathf.Round(Screen.height / 270f));
        }

        // ---- automation: mod_netinfo ---------------------------------------------------------------

        [Serializable]
        private sealed class Reply
        {
            public string level;
            public bool shown;
            public string hidden_why;
            public string compact;
            public bool compact_direct;
            public string[] lines;
            public float[] rect;
            public float scale;
            public float[] screen;
            public int peers;
            public int scrubbed;
            // Made now from the session, whether or not the overlay is shown.
            public string compact_now;
            public string[] detailed_now;
        }

        private static bool Command(string line, Action<string, string> reply)
        {
            var snapshot = Session.OverlaySnapshot();
            var detailed = NetOverlayText.Detailed(snapshot);
            var now = new List<string>();
            foreach (var l in detailed) now.Add(l.IsGraph ? "[graph]" : l.Text);
            var answer = new Reply
            {
                level = _level.ToString().ToLowerInvariant(), shown = _shown, hidden_why = _hiddenWhy, compact = _shown ? _compact : "",
                compact_direct = _shown && _compactDirect, lines = _shown ? _lines : new string[0],
                rect = _shown ? new[] { _screenRect.x, _screenRect.y, _screenRect.width, _screenRect.height } : new float[0],
                scale = _scale, screen = new float[] { Screen.width, Screen.height }, peers = _peers, scrubbed = NetOverlayText.Scrubbed,
                compact_now = NetOverlayText.Compact(snapshot), detailed_now = now.ToArray(),
            };
            reply(JsonUtility.ToJson(answer), null);
            return true;
        }
    }
}
