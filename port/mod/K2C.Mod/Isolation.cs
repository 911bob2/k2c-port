// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.IO;
using UnityEngine;

namespace K2C.Mod
{
    /// <summary>
    /// Keeps a desktop test instance away from the real game's saves and settings.
    ///
    /// The plan redirects every call to <c>Application.persistentDataPath</c> and to
    /// <c>PlayerPrefs</c> in the game's assemblies to the methods below. Without
    /// <c>K2C_DATA_DIR</c> (a normal run, and always on Android) they pass straight through to
    /// Unity. With it, the data path is that folder and preferences live in a JSON file there
    /// instead of the registry.
    /// </summary>
    public static class Isolation
    {
        private static bool _resolved;
        private static string _dataDir;

        public static string DataDir
        {
            get
            {
                if (_resolved) return _dataDir;
                _resolved = true;
                // Android and the browser: no test-rig data folder (a browser profile is the isolation there).
                if (Application.platform == RuntimePlatform.Android || Application.platform == RuntimePlatform.WebGLPlayer)
                    return _dataDir = null;
                var value = ModEnv.Get(ModEnv.DataDirVariable, null);
                if (value == null) return _dataDir = null;
                var full = Path.GetFullPath(value);
                Directory.CreateDirectory(full);
                return _dataDir = full;
            }
        }

        public static bool Active => DataDir != null;

        // ---- Application.persistentDataPath ------------------------------------------------

        public static string PersistentDataPath()
        {
            // After the page's freeze-saves, everything the game writes there goes to a scratch
            // folder that is never stored (Browser.WebSaves).
            if (Browser.WebSaves.Frozen) return Browser.WebSaves.ScratchFolder;
            return DataDir ?? Application.persistentDataPath;
        }

        // ---- PlayerPrefs -------------------------------------------------------------------

        private static Dictionary<string, PrefEntryData> _prefs;
        private static bool _dirty;

        private static string PrefsPath => Path.Combine(DataDir, "prefs.json");

        private static Dictionary<string, PrefEntryData> Prefs
        {
            get
            {
                if (_prefs != null) return _prefs;
                _prefs = new Dictionary<string, PrefEntryData>(StringComparer.Ordinal);
                try
                {
                    if (File.Exists(PrefsPath))
                    {
                        var file = JsonUtility.FromJson<PrefsFileData>(File.ReadAllText(PrefsPath));
                        var count = file?.keys == null || file.kinds == null || file.ints == null
                                    || file.floats == null || file.strings == null
                            ? 0
                            : Math.Min(Math.Min(file.keys.Length, file.kinds.Length),
                                Math.Min(Math.Min(file.ints.Length, file.floats.Length), file.strings.Length));
                        for (var n = 0; n < count; n++)
                        {
                            if (file.keys[n] == null) continue;
                            _prefs[file.keys[n]] = new PrefEntryData
                            {
                                key = file.keys[n], kind = file.kinds[n], i = file.ints[n], f = file.floats[n], s = file.strings[n],
                            };
                        }
                    }
                }
                catch (Exception error)
                {
                    Debug.LogWarning("[K2C] could not read " + PrefsPath + ": " + error.Message);
                }
                return _prefs;
            }
        }

        private static void Put(string key, int kind, int i, float f, string s)
        {
            Prefs[key ?? ""] = new PrefEntryData { key = key ?? "", kind = kind, i = i, f = f, s = s };
            _dirty = true;
        }

        private static bool TryGet(string key, int kind, out PrefEntryData entry) =>
            Prefs.TryGetValue(key ?? "", out entry) && entry.kind == kind;

        /// <summary>Writes the preference file if anything changed. Called on Save and on quit.</summary>
        public static void FlushPrefs()
        {
            if (!Active || _prefs == null || !_dirty) return;
            try
            {
                var entries = new List<PrefEntryData>(_prefs.Values);
                var file = new PrefsFileData
                {
                    keys = new string[entries.Count], kinds = new int[entries.Count], ints = new int[entries.Count],
                    floats = new float[entries.Count], strings = new string[entries.Count],
                };
                for (var n = 0; n < entries.Count; n++)
                {
                    file.keys[n] = entries[n].key;
                    file.kinds[n] = entries[n].kind;
                    file.ints[n] = entries[n].i;
                    file.floats[n] = entries[n].f;
                    file.strings[n] = entries[n].s ?? "";
                }
                var temp = PrefsPath + ".tmp";
                File.WriteAllText(temp, JsonUtility.ToJson(file, true));
                if (File.Exists(PrefsPath)) File.Delete(PrefsPath);
                File.Move(temp, PrefsPath);
                _dirty = false;
            }
            catch (Exception error)
            {
                Debug.LogWarning("[K2C] could not write " + PrefsPath + ": " + error.Message);
            }
        }

        public static void Prefs_SetInt(string key, int value)
        {
            if (!Active) { PlayerPrefs.SetInt(key, value); return; }
            Put(key, 0, value, 0f, null);
        }

        public static int Prefs_GetIntDefault(string key, int defaultValue)
        {
            if (!Active) return PlayerPrefs.GetInt(key, defaultValue);
            return TryGet(key, 0, out var entry) ? entry.i : defaultValue;
        }

        public static int Prefs_GetInt(string key) => Prefs_GetIntDefault(key, 0);

        public static void Prefs_SetFloat(string key, float value)
        {
            if (!Active) { PlayerPrefs.SetFloat(key, value); return; }
            Put(key, 1, 0, value, null);
        }

        public static float Prefs_GetFloatDefault(string key, float defaultValue)
        {
            if (!Active) return PlayerPrefs.GetFloat(key, defaultValue);
            return TryGet(key, 1, out var entry) ? entry.f : defaultValue;
        }

        public static float Prefs_GetFloat(string key) => Prefs_GetFloatDefault(key, 0f);

        public static void Prefs_SetString(string key, string value)
        {
            if (!Active) { PlayerPrefs.SetString(key, value); return; }
            Put(key, 2, 0, 0f, value ?? "");
        }

        public static string Prefs_GetStringDefault(string key, string defaultValue)
        {
            if (!Active) return PlayerPrefs.GetString(key, defaultValue);
            return TryGet(key, 2, out var entry) ? entry.s : defaultValue;
        }

        public static string Prefs_GetString(string key) => Prefs_GetStringDefault(key, "");

        public static bool Prefs_HasKey(string key)
        {
            if (!Active) return PlayerPrefs.HasKey(key);
            return Prefs.ContainsKey(key ?? "");
        }

        public static void Prefs_DeleteKey(string key)
        {
            if (!Active) { PlayerPrefs.DeleteKey(key); return; }
            if (Prefs.Remove(key ?? "")) _dirty = true;
        }

        public static void Prefs_DeleteAll()
        {
            if (!Active) { PlayerPrefs.DeleteAll(); return; }
            Prefs.Clear();
            _dirty = true;
        }

        public static void Prefs_Save()
        {
            if (!Active) { PlayerPrefs.Save(); return; }
            FlushPrefs();
        }
    }

    /// <summary>One stored preference, in memory.</summary>
    public sealed class PrefEntryData
    {
        public string key;
        public int kind; // 0 int, 1 float, 2 string
        public int i;
        public float f;
        public string s;
    }

    /// <summary>
    /// The preference file: parallel arrays of primitives. JsonUtility silently skips lists of
    /// classes declared in this (non-scripting) assembly, but handles primitive arrays.
    /// </summary>
    [Serializable]
    public sealed class PrefsFileData
    {
        public string[] keys;
        public int[] kinds;
        public int[] ints;
        public float[] floats;
        public string[] strings;
    }
}
