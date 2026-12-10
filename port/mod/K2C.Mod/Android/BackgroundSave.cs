// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Diagnostics;
using System.IO;
using Coatsink.Common;
using UnityEngine;

namespace K2C.Mod.Android
{
    /// <summary>
    /// Writes the game's save, completely and on the spot, when the app leaves the foreground.
    /// Android may kill a background app at any time without another callback, and the game's
    /// own save runs over several frames on worker tasks (Game.TriggerSave →
    /// IslandSaveData.SerializeObjects → GlobalSaveData.SaveAsync → Filer), which a frozen process
    /// never finishes. This does the same steps synchronously on the main thread: the world into
    /// the save data (the game's own SerializeObjects), the save data to JSON and gzip (the
    /// game's own serialiser and compressor), the file written beside the real one, flushed to
    /// the storage device, then moved over it in one rename. A save interrupted at any point
    /// leaves the previous file whole.
    ///
    /// It writes only where the game itself would save: a campaign in its Playing state (or the
    /// pause menu opened from it), on the machine that owns the world (single player or host),
    /// with <c>Game.CanSave</c> true. CanSave is false while the game's own save is under way
    /// (it clears SavingEnabled until its file is written), so the two never write at once, and
    /// in the places the game protects (a boat about to sail, a cave, the serpent level, the
    /// Greed queen).
    ///
    /// The browser port uses it too, when the page is hidden or left and for the page's "save"
    /// command (Browser.WebSaves), followed by a sync of the data folder to IndexedDB.
    /// </summary>
    public static class BackgroundSave
    {
        /// <summary>What the last attempt did: "written", "unchanged", "skipped" or "failed".</summary>
        public static string LastResult { get; private set; } = "";
        public static string LastReason { get; private set; } = "";
        public static string LastPath { get; private set; } = "";
        public static int LastBytes { get; private set; }
        public static double LastMilliseconds { get; private set; }
        public static int LastDay { get; private set; } = -1;
        public static float LastClock { get; private set; } = float.NaN;
        public static float LastPlayerX { get; private set; } = float.NaN;
        public static int Attempts { get; private set; }

        /// <summary>
        /// Saves now if the game allows it. <paramref name="lastPlayState"/> is the game state
        /// before the pause menu opened ("Playing" when the menu was opened during play).
        /// </summary>
        public static string TrySave(string why, string lastPlayState)
        {
            Attempts++;
            var reason = Refusal(lastPlayState);
            if (reason != null) return Finish("skipped", reason, why);
            var clock = Stopwatch.StartNew();
            try
            {
                var save = GlobalSaveData.loaded;
                IslandSaveData.SerializeObjects();
                save.prefs.PrepareBeforeSave();
                var json = JsonUtility.ToJson(save, false);
                var hash = json.GetHashCode();
                RecordPosition();
                var path = Path.Combine(Filer.folder, GlobalSaveData.filename);
                LastPath = path;
                if (hash == save._lastSaveHash && File.Exists(path))
                {
                    LastMilliseconds = clock.Elapsed.TotalMilliseconds;
                    return Finish("unchanged", "the save on disk already holds this state", why);
                }
                var data = Util.CompressData(json);
                WriteWhole(path, data);
                save._lastSaveHash = hash;
                LastBytes = data.Length;
                LastMilliseconds = clock.Elapsed.TotalMilliseconds;
                return Finish("written", data.Length + " bytes in " + LastMilliseconds.ToString("0") + " ms", why);
            }
            catch (Exception error)
            {
                LastMilliseconds = clock.Elapsed.TotalMilliseconds;
                return Finish("failed", error.GetType().Name + ": " + error.Message, why);
            }
        }

        /// <summary>The refusal while the game's own save is being written.</summary>
        public const string GameSaveUnderWay = "the game's own save is under way";

        /// <summary>
        /// Waits up to <paramref name="milliseconds"/> for the game's own save to finish; true when
        /// it has. After its main-thread start (Game.TriggerSave → IslandSaveData.SerializeObjects)
        /// the game's save runs on worker threads (GlobalSaveData.SaveAsync → Filer.SaveAsync),
        /// which go on while the main thread waits here; its callback sets Game.SavingEnabled again.
        /// </summary>
        public static bool WaitForGameSave(int milliseconds)
        {
            var clock = Stopwatch.StartNew();
            while (!System.Threading.Volatile.Read(ref global::Game.SavingEnabled) && clock.ElapsedMilliseconds < milliseconds)
                System.Threading.Thread.Sleep(10);
            var done = System.Threading.Volatile.Read(ref global::Game.SavingEnabled);
            Trace.Log("save on pause: the game's own save " + (done ? "finished" : "was still under way") +
                      " after " + clock.ElapsedMilliseconds + " ms of waiting");
            return done;
        }

        /// <summary>Why the game would not save now, or null when it would.</summary>
        public static string Refusal(string lastPlayState)
        {
            if (Browser.WebSaves.Frozen) return "saves frozen by the page (freeze-saves)";
            if (!SingletonMonoBehaviour<Managers>.InstExists) return "no game";
            var managers = SingletonMonoBehaviour<Managers>.Inst;
            var game = managers.game;
            if (game == null || managers.kingdom == null) return "no game";
            if (GlobalSaveData.loaded == null || CampaignSaveData.current == null) return "no campaign loaded";
            var state = game.state;
            var playing = state == global::Game.State.Playing ||
                          (state == global::Game.State.Menu && lastPlayState == "Playing");
            if (!playing) return "game state " + state + (state == global::Game.State.Menu ? " (menu opened from " + lastPlayState + ")" : "");
            if (!NetworkBigBoss.HasWorldAuth) return "a network client: the host keeps the world";
            if (!global::Game.SavingEnabled) return GameSaveUnderWay;
            if (!game.CanSave) return "the game does not allow saving here (Game.CanSave)";
            if (IslandSaveData.isSavingGame || IslandSaveData.poppingObjectsToScene) return "the island is being saved or loaded";
            return null;
        }

        // Write beside the file, flush to the device, then replace it in one rename: the old save
        // stays whole until the new one is complete.
        private static void WriteWhole(string path, byte[] data)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            var temp = path + "-k2c-pause";
            using (var stream = new FileStream(temp, FileMode.Create, FileAccess.Write, FileShare.None))
            {
                stream.Write(data, 0, data.Length);
                stream.Flush(true);
            }
            if (!File.Exists(path))
            {
                File.Move(temp, path);
                return;
            }
            if (Application.platform == RuntimePlatform.WebGLPlayer)
            {
                // The browser's file system is in memory (IndexedDB gets a copy at the next sync):
                // the game's own way, without File.Replace, whose support there is unknown.
                File.Copy(temp, path, true);
                File.Delete(temp);
                return;
            }
            try
            {
                File.Replace(temp, path, null);
            }
            catch (Exception error) when (error is PlatformNotSupportedException || error is NotImplementedException)
            {
                // The game's own way (copy, then delete the temporary file).
                File.Copy(temp, path, true);
                File.Delete(temp);
            }
        }

        private static void RecordPosition()
        {
            LastDay = -1;
            LastClock = float.NaN;
            LastPlayerX = float.NaN;
            try
            {
                var managers = SingletonMonoBehaviour<Managers>.Inst;
                var player = managers.kingdom != null ? managers.kingdom.playerOne : null;
                if (player != null) LastPlayerX = player.transform.position.x;
                LastDay = Automation.GameView.Day;
                LastClock = Automation.GameView.Clock;
            }
            catch (Exception)
            {
                // evidence only
            }
        }

        private static string Finish(string result, string reason, string why)
        {
            LastResult = result;
            LastReason = reason;
            Trace.Log("save on " + why + ": " + result + " (" + reason + ")" +
                      (result == "written" || result == "unchanged"
                          ? ", day " + LastDay + " clock " + LastClock.ToString("0.00") + ", monarch x=" + LastPlayerX.ToString("0.00") + ", " + LastPath
                          : ""));
            return result;
        }
    }
}
