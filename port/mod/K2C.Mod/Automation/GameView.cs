// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.IO;
using Coatsink.Common;
using UnityEngine;

namespace K2C.Mod.Automation
{
    /// <summary>Read-only questions about the running game, each safe to ask in any state.</summary>
    public static class GameView
    {
        public static string ProgramState
        {
            get
            {
                try
                {
                    return ProgramDirector.state.ToString();
                }
                catch (Exception)
                {
                    return "NotStarted";
                }
            }
        }

        /// <summary>The main-scene managers, or null while no level is loaded.</summary>
        public static Managers Managers => SingletonMonoBehaviour<Managers>.InstExists ? SingletonMonoBehaviour<Managers>.Inst : null;

        public static Game Game
        {
            get
            {
                var managers = Managers;
                return managers != null ? managers.game : null;
            }
        }

        public static string GameState
        {
            get
            {
                try
                {
                    var game = Game;
                    return game != null && ProgramDirector.IsMainSceneActive() ? game.state.ToString() : "None";
                }
                catch (Exception)
                {
                    return "None";
                }
            }
        }

        /// <summary>True once the director runs the game loop and the game accepts play.</summary>
        public static bool GameRunning
        {
            get
            {
                try
                {
                    var game = Game;
                    return game != null && ProgramDirector.IsMainSceneActive() &&
                           ProgramDirector.state == ProgramDirector.State.RunningGame && game.InPlayableState;
                }
                catch (Exception)
                {
                    return false;
                }
            }
        }

        /// <summary>True while the game is in its Playing state: the clock runs and saves are taken.</summary>
        public static bool Playing
        {
            get
            {
                try
                {
                    var game = Game;
                    return GameRunning && game.state == Game.State.Playing;
                }
                catch (Exception)
                {
                    return false;
                }
            }
        }

        public static Director Director
        {
            get
            {
                var managers = Managers;
                return managers != null && ProgramDirector.IsMainSceneActive() ? managers.director : null;
            }
        }

        public static int Day
        {
            get
            {
                try
                {
                    var director = Director;
                    return director != null && CampaignSaveData.current != null ? director.TotalDaysInReign : -1;
                }
                catch (Exception)
                {
                    return -1;
                }
            }
        }

        public static bool Night
        {
            get
            {
                try
                {
                    var director = Director;
                    return director != null && director.IsNight;
                }
                catch (Exception)
                {
                    return false;
                }
            }
        }

        public static float Clock
        {
            get
            {
                try
                {
                    var director = Director;
                    return director != null ? director.currentTime : -1f;
                }
                catch (Exception)
                {
                    return -1f;
                }
            }
        }

        public static int Land
        {
            get
            {
                try
                {
                    return CampaignSaveData.current != null ? CampaignSaveData.current.CurrentLand : -1;
                }
                catch (Exception)
                {
                    return -1;
                }
            }
        }

        public static int Biome
        {
            get
            {
                try
                {
                    return CampaignSaveData.current != null ? CampaignSaveData.current.BiomeIndex : -1;
                }
                catch (Exception)
                {
                    return -1;
                }
            }
        }

        public static int Coins
        {
            get
            {
                try
                {
                    var managers = Managers;
                    var player = managers != null && managers.kingdom != null ? managers.kingdom.playerOne : null;
                    return player != null ? player.coins : -1;
                }
                catch (Exception)
                {
                    return -1;
                }
            }
        }

        /// <summary>Where the game keeps its global save file (see Filer and GlobalSaveData).</summary>
        public static string GlobalSavePath => Path.Combine(Isolation.PersistentDataPath(), "Release", "global-v35");
    }
}
