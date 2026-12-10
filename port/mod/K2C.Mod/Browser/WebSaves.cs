// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.IO;
using K2C.Mod.Android;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// Saving in a browser. The data folder (Application.persistentDataPath, /idbfs/...) lives in
    /// memory and reaches IndexedDB only through a sync, so every save here is followed by one.
    /// <list type="bullet">
    /// <item><see cref="SaveNow"/>: the Android background save (BackgroundSave, same refusal rules)
    /// and a sync; used when the page is hidden or left and for the page's "save" command.</item>
    /// <item><see cref="Freeze"/>: the page's "freeze-saves" (sent before it replaces the save files
    /// and reloads): from then on nothing the game or the mod writes reaches the data folder.</item>
    /// </list>
    /// docs/port/saves.md, "In a browser".
    /// </summary>
    public static class WebSaves
    {
        /// <summary>Where writes go after <see cref="Freeze"/>: outside /idbfs, never stored.</summary>
        public const string ScratchFolder = "/tmp/k2c-frozen-saves";

        /// <summary>True after the page's freeze-saves, for the rest of the page's life.</summary>
        public static bool Frozen { get; private set; }

        /// <summary>The path the page reads and writes saves under (the real persistentDataPath, also when frozen).</summary>
        public static string DataPath => UnityEngine.Application.persistentDataPath;

        /// <summary>The game's save file in the real data folder.</summary>
        public static string SaveFile
        {
            get
            {
                var name = GlobalSaveData.filename;
                return Path.Combine(DataPath, "Release", string.IsNullOrEmpty(name) ? "global-v35" : name);
            }
        }

        public static bool SaveExists
        {
            get
            {
                try
                {
                    return File.Exists(SaveFile);
                }
                catch (Exception)
                {
                    return false;
                }
            }
        }

        /// <summary>
        /// Saves now if the game allows it (BackgroundSave.TrySave) and starts a sync. Returns the
        /// result word (written, unchanged, skipped, failed, frozen) and the sync ticket.
        /// </summary>
        public static string SaveNow(string why, string lastPlayState, out string reason, out int syncTicket)
        {
            syncTicket = 0;
            if (Frozen)
            {
                reason = "saves frozen by the page (freeze-saves)";
                Trace.Log("[k2c-web] save on " + why + ": frozen (" + reason + ")");
                return "frozen";
            }
            var result = BackgroundSave.TrySave(why, lastPlayState);
            reason = BackgroundSave.LastReason;
            syncTicket = WebPage.SyncRequest();
            return result;
        }

        /// <summary>
        /// Stops every later write to the data folder: the game's file agent is pointed at a
        /// scratch folder (the game keeps believing it saves), persistentDataPath as the game and
        /// the mod see it becomes that folder, and the background save refuses. Nothing is
        /// deleted. Returns what was done, for the "frozen" reply.
        /// </summary>
        public static string Freeze()
        {
            if (Frozen) return "already frozen";
            Frozen = true;
            var agent = "no file agent";
            try
            {
                Directory.CreateDirectory(Path.Combine(ScratchFolder, "Release"));
                if (Filer.agent is Filer.DotNetAgent files)
                {
                    files.folder = Path.Combine(ScratchFolder, "Release");
                    agent = "file agent redirected";
                }
                else if (Filer.agent != null)
                {
                    agent = "agent " + Filer.agent.GetType().Name + " left as is";
                }
            }
            catch (Exception error)
            {
                agent = "agent redirect failed: " + error.GetType().Name + ": " + error.Message;
            }
            Trace.Log("[k2c-web] saves frozen by the page: " + agent + "; writes go to " + ScratchFolder);
            return agent;
        }
    }
}
