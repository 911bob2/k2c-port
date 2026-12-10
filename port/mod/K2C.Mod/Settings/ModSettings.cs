// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using UnityEngine;

namespace K2C.Mod.Settings
{
    /// <summary>
    /// The mod's player settings: a registry of entries (toggles and choices) that the "Mod" page
    /// of the options menu shows, and a store that keeps their values with the player's
    /// preferences (the same store the relay choice uses: PlayerPrefs, or the instance folder's
    /// preference file on the desktop rig; see <see cref="Isolation"/>).
    ///
    /// Any part of the mod registers its entries once, typically from its install code; the page
    /// renders whatever is registered, in registration order, so a new entry needs no change to
    /// the page. Values are read with <see cref="GetBool"/> and <see cref="GetInt"/> at any time,
    /// also for keys registered later. Main thread only.
    /// </summary>
    public static class ModSettings
    {
        /// <summary>Prefix of the preference keys the values are stored under.</summary>
        public const string PreferencePrefix = "K2C.Mod.";

        public enum EntryKind
        {
            Toggle,
            Choice,
            /// <summary>An on/off entry whose value lives with its owner (<see cref="RegisterLiveToggle"/>); nothing is stored.</summary>
            LiveToggle,
            /// <summary>A short text the player types (<see cref="RegisterText"/>), stored as a string.</summary>
            Text,
        }

        /// <summary>One registered entry, as the page and the automation commands see it.</summary>
        public sealed class Entry
        {
            public string Key { get; internal set; }
            public string Label { get; internal set; }
            public string Description { get; internal set; }
            public EntryKind Kind { get; internal set; }

            /// <summary>The choice's options; for a toggle "Off" and "On".</summary>
            public string[] Options { get; internal set; }

            /// <summary>The default value: an option index, or 0/1 for a toggle.</summary>
            public int Default { get; internal set; }

            internal Action<bool> OnToggle;
            internal Action<int> OnChoice;
            internal Func<bool> VisibleWhen;
            internal Func<bool> LiveGet;
            internal Action<bool> LiveSet;
            internal Func<string, string> TextClean;
            internal Action<string> OnText;

            /// <summary>A text entry: the most characters the field takes while typing.</summary>
            public int MaxLength { get; internal set; }

            /// <summary>A text entry: what the empty field shows, dimmed.</summary>
            public string Hint { get; internal set; }

            /// <summary>A toggle row on the page: a stored toggle or a live one.</summary>
            public bool IsToggle => Kind == EntryKind.Toggle || Kind == EntryKind.LiveToggle;

            /// <summary>The live value (false, logged once, when the owner's <c>get</c> throws).</summary>
            internal bool ReadLive()
            {
                try
                {
                    return LiveGet != null && LiveGet();
                }
                catch (Exception error)
                {
                    Trace.Once("settings.get." + Key, "mod settings: get() of '" + Key + "' failed: " + error.Message);
                    return false;
                }
            }

            /// <summary>Asks the owner to change the live value; it may refuse (logged once when <c>set</c> throws).</summary>
            internal void WriteLive(bool value)
            {
                try
                {
                    LiveSet?.Invoke(value);
                }
                catch (Exception error)
                {
                    Trace.Once("settings.set." + Key, "mod settings: set() of '" + Key + "' failed: " + error.Message);
                }
            }

            /// <summary>False when the entry hides itself (its <c>visible</c> callback says so, or throws).</summary>
            public bool Visible
            {
                get
                {
                    if (VisibleWhen == null) return true;
                    try
                    {
                        return VisibleWhen();
                    }
                    catch (Exception error)
                    {
                        Trace.Once("settings.visible." + Key, "mod settings: visible() of '" + Key + "' failed: " + error.Message);
                        return false;
                    }
                }
            }

            /// <summary>The stored value: an option index, or 0/1 for a toggle.</summary>
            public int Value => GetInt(Key);

            /// <summary>What the page shows for the current value.</summary>
            public string ValueText
            {
                get
                {
                    if (Kind == EntryKind.Text) return GetText(Key);
                    var index = Value;
                    return Options != null && index >= 0 && index < Options.Length ? Options[index] : index.ToString();
                }
            }
        }

        private static readonly string[] ToggleOptions = { "Off", "On" };
        private static readonly List<Entry> Ordered = new List<Entry>();
        private static readonly Dictionary<string, Entry> ByKey = new Dictionary<string, Entry>(StringComparer.Ordinal);

        /// <summary>Raised after an entry was registered or replaced, or a value was set (with the key).</summary>
        public static event Action<string> Changed;

        /// <summary>Bumped on every registration, so a page can tell that its rows are out of date.</summary>
        public static int Revision { get; private set; }

        /// <summary>The registered entries, in registration order (a copy).</summary>
        public static List<Entry> Entries => new List<Entry>(Ordered);

        public static Entry Find(string key) => key != null && ByKey.TryGetValue(key, out var entry) ? entry : null;

        // ---- registration ----------------------------------------------------------------------

        /// <summary>
        /// Registers an on/off entry. <paramref name="onChanged"/> runs whenever the value is set
        /// (from the page, an automation command or <see cref="SetBool"/>); it is not called at
        /// registration, so the caller applies the stored value itself if it needs to.
        /// <paramref name="visible"/> may hide the entry (asked each time the page refreshes).
        /// Registering a key again replaces the entry in place.
        /// </summary>
        public static void RegisterToggle(string key, string label, string description, bool defaultValue,
                                          Action<bool> onChanged = null, Func<bool> visible = null)
        {
            Add(new Entry
            {
                Key = CheckKey(key), Label = label ?? key, Description = description ?? "", Kind = EntryKind.Toggle,
                Options = ToggleOptions, Default = defaultValue ? 1 : 0, OnToggle = onChanged, VisibleWhen = visible,
            });
        }

        /// <summary>
        /// Registers an entry with a fixed list of options; its value is the index of the chosen
        /// option. <paramref name="onChanged"/> and <paramref name="visible"/> as for
        /// <see cref="RegisterToggle"/>. A stored index outside the options reads as the default.
        /// </summary>
        public static void RegisterChoice(string key, string label, string description, string[] options, int defaultIndex,
                                          Action<int> onChanged = null, Func<bool> visible = null)
        {
            if (options == null || options.Length == 0) throw new ArgumentException("a choice needs at least one option", nameof(options));
            Add(new Entry
            {
                Key = CheckKey(key), Label = label ?? key, Description = description ?? "", Kind = EntryKind.Choice,
                Options = (string[])options.Clone(), Default = Mathf.Clamp(defaultIndex, 0, options.Length - 1),
                OnChoice = onChanged, VisibleWhen = visible,
            });
        }

        /// <summary>
        /// Registers an on/off entry whose value lives with its owner, for example a switch that
        /// belongs to the running campaign and may refuse a change. Nothing is stored: the page
        /// shows <paramref name="get"/>(); a tap calls <paramref name="set"/>(!get()) and then shows
        /// get() again, so a refused change shows the old value. <see cref="GetBool"/> and
        /// <see cref="GetInt"/> return get(), <see cref="SetBool"/> calls set(value),
        /// <see cref="Reset"/> calls set(false). Exceptions from get and set are caught and logged
        /// once. The owner calls <see cref="Refresh"/> when the value or the visibility changed
        /// by itself (an open page also re-reads both a few times a second).
        /// </summary>
        public static void RegisterLiveToggle(string key, string label, string description, Func<bool> get, Action<bool> set,
                                              Func<bool> visible = null)
        {
            if (get == null || set == null) throw new ArgumentException("a live toggle needs get and set");
            Add(new Entry
            {
                Key = CheckKey(key), Label = label ?? key, Description = description ?? "", Kind = EntryKind.LiveToggle,
                Options = ToggleOptions, Default = 0, LiveGet = get, LiveSet = set, VisibleWhen = visible,
            });
        }

        /// <summary>
        /// Bumped by <see cref="Refresh"/> and by every registration or set value; an open page
        /// re-reads values and visibility when it changes.
        /// </summary>
        public static int RefreshCount { get; private set; }

        /// <summary>
        /// Tells an open Mod page that a value or a visibility changed outside the page (a live
        /// toggle's owner calls it from its own change event). <paramref name="key"/> is
        /// informational; the page re-reads every entry.
        /// </summary>
        public static void Refresh(string key = null)
        {
            if (key != null) Raise(key);
            else RefreshCount++;
        }

        /// <summary>
        /// Registers a short text the player types (a row with a text field on the page). The
        /// stored value is what <paramref name="clean"/> makes of the typed text (it decides the
        /// length and the characters; null means "as typed, trimmed"); <paramref name="onChanged"/>
        /// gets that value whenever it is set (from the page, an automation command or
        /// <see cref="SetText"/>). <paramref name="maxLength"/> is how many characters the field
        /// takes while typing; <paramref name="hint"/> shows, dimmed, in the empty field.
        /// </summary>
        public static void RegisterText(string key, string label, string description, int maxLength, string hint,
                                        Func<string, string> clean = null, Action<string> onChanged = null, Func<bool> visible = null)
        {
            Add(new Entry
            {
                Key = CheckKey(key), Label = label ?? key, Description = description ?? "", Kind = EntryKind.Text,
                Options = new string[0], Default = 0, MaxLength = Mathf.Max(1, maxLength), Hint = hint ?? "",
                TextClean = clean, OnText = onChanged, VisibleWhen = visible,
            });
        }

        /// <summary>A text entry's stored value ("" when none is stored).</summary>
        public static string GetText(string key)
        {
            try
            {
                return Isolation.Prefs_GetStringDefault(PreferencePrefix + key, "") ?? "";
            }
            catch (Exception)
            {
                return ""; // preferences not readable yet (very early in start-up)
            }
        }

        /// <summary>
        /// Stores a text entry's value as its clean function makes it (empty: the key is removed)
        /// and calls the entry's onChanged with it. Returns the stored value.
        /// </summary>
        public static string SetText(string key, string value)
        {
            CheckKey(key);
            var entry = Find(key);
            var clean = (value ?? "").Trim();
            if (entry != null && entry.TextClean != null && clean.Length > 0)
            {
                try
                {
                    clean = entry.TextClean(clean) ?? "";
                }
                catch (Exception error)
                {
                    Debug.LogWarning("[K2C] mod settings: clean() of '" + key + "' failed: " + error);
                    clean = "";
                }
            }
            if (clean.Length == 0) Isolation.Prefs_DeleteKey(PreferencePrefix + key);
            else Isolation.Prefs_SetString(PreferencePrefix + key, clean);
            Isolation.Prefs_Save();
            Trace.Log("mod settings: " + key + " = text of " + clean.Length + " characters");
            if (entry != null)
            {
                try
                {
                    entry.OnText?.Invoke(clean);
                }
                catch (Exception error)
                {
                    Debug.LogWarning("[K2C] mod settings: onChanged of '" + key + "' failed: " + error);
                }
            }
            Raise(key);
            return clean;
        }

        private static string CheckKey(string key)
        {
            if (string.IsNullOrEmpty(key)) throw new ArgumentException("a setting needs a key", nameof(key));
            return key;
        }

        private static void Add(Entry entry)
        {
            if (ByKey.TryGetValue(entry.Key, out var old)) Ordered[Ordered.IndexOf(old)] = entry;
            else Ordered.Add(entry);
            ByKey[entry.Key] = entry;
            Revision++;
            Raise(entry.Key);
        }

        // ---- values ----------------------------------------------------------------------------

        /// <summary>The toggle's value (a choice: index not 0). Unregistered keys read their stored value, else false.</summary>
        public static bool GetBool(string key) => GetInt(key) != 0;

        /// <summary>Stores the value and calls the entry's onChanged (a live toggle: asks its owner through set()).</summary>
        public static void SetBool(string key, bool value) => SetInt(key, value ? 1 : 0);

        /// <summary>The choice's option index (a toggle: 0 or 1). Unregistered keys read their stored value, else 0.</summary>
        public static int GetInt(string key)
        {
            var entry = Find(key);
            if (entry != null && entry.Kind == EntryKind.LiveToggle) return entry.ReadLive() ? 1 : 0;
            if (entry != null && entry.Kind == EntryKind.Text) return GetText(key).Length > 0 ? 1 : 0;
            var fallback = entry != null ? entry.Default : 0;
            int stored;
            try
            {
                stored = Isolation.Prefs_GetIntDefault(PreferencePrefix + key, fallback);
            }
            catch (Exception)
            {
                return fallback; // preferences not readable yet (very early in start-up)
            }
            if (entry == null) return stored;
            if (entry.Kind == EntryKind.Toggle) return stored != 0 ? 1 : 0;
            return stored >= 0 && stored < entry.Options.Length ? stored : fallback;
        }

        /// <summary>Stores the value (a choice's index is clamped to its options) and calls the entry's onChanged.</summary>
        public static void SetInt(string key, int value)
        {
            CheckKey(key);
            var entry = Find(key);
            if (entry != null && entry.Kind == EntryKind.LiveToggle)
            {
                // The owner decides; nothing is stored.
                entry.WriteLive(value != 0);
                Trace.Log("mod settings: " + key + " asked " + (value != 0 ? 1 : 0) + ", now " + (entry.ReadLive() ? 1 : 0) + " (live)");
                Raise(key);
                return;
            }
            if (entry != null && entry.Kind == EntryKind.Text)
            {
                // A number is no text: only 0 means something (no name stored).
                if (value == 0) SetText(key, "");
                return;
            }
            if (entry != null)
                value = entry.Kind == EntryKind.Toggle ? (value != 0 ? 1 : 0) : Mathf.Clamp(value, 0, entry.Options.Length - 1);
            Isolation.Prefs_SetInt(PreferencePrefix + key, value);
            Isolation.Prefs_Save();
            Trace.Log("mod settings: " + key + " = " + value);
            if (entry != null)
            {
                try
                {
                    if (entry.Kind == EntryKind.Toggle) entry.OnToggle?.Invoke(value != 0);
                    else entry.OnChoice?.Invoke(value);
                }
                catch (Exception error)
                {
                    Debug.LogWarning("[K2C] mod settings: onChanged of '" + key + "' failed: " + error);
                }
            }
            Raise(key);
        }

        /// <summary>Removes the stored value, so the key reads its default again (calls onChanged with it).</summary>
        public static void Reset(string key)
        {
            var entry = Find(key);
            if (entry != null && entry.Kind == EntryKind.LiveToggle)
            {
                entry.WriteLive(false);
                Raise(key);
                return;
            }
            if (entry != null && entry.Kind == EntryKind.Text)
            {
                SetText(key, "");
                return;
            }
            Isolation.Prefs_DeleteKey(PreferencePrefix + CheckKey(key));
            Isolation.Prefs_Save();
            if (entry == null) return;
            if (entry.Kind == EntryKind.Toggle) entry.OnToggle?.Invoke(entry.Default != 0);
            else entry.OnChoice?.Invoke(entry.Default);
            Raise(key);
        }

        private static void Raise(string key)
        {
            RefreshCount++;
            try
            {
                Changed?.Invoke(key);
            }
            catch (Exception error)
            {
                Debug.LogWarning("[K2C] mod settings: a Changed listener failed: " + error);
            }
        }
    }
}
