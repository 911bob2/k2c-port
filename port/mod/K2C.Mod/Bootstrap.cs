// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using K2C.Mod.Automation;
using K2C.Mod.Hooks;
using UnityEngine;
using UnityEngine.CrashReportHandler;

namespace K2C.Mod
{
    /// <summary>
    /// The mod's one persistent object. Patched game code calls <see cref="Launch"/> early in the
    /// boot (see PlatformHooks.Managers_DisableAnalytics); from then on this object runs work
    /// queued for the main thread and, only when the automation gate is present, the
    /// automation channel.
    /// </summary>
    public sealed class Bootstrap : MonoBehaviour
    {
        private static Bootstrap _instance;
        private Controller _automation;

        /// <summary>Result of the access probe (see AccessProbe), for logs and the boot event.</summary>
        public static string AccessReport { get; private set; }

        public static void Launch()
        {
            if (_instance != null) return;
            var gameObject = new GameObject("K2C");
            gameObject.hideFlags = HideFlags.HideInHierarchy;
            DontDestroyOnLoad(gameObject);
            _instance = gameObject.AddComponent<Bootstrap>();
        }

        private void Awake()
        {
            Trace.Log("bootstrap: mod " + ModEnv.ModVersion + ", game " + ModEnv.GameVersion + ", Unity " +
                      Application.unityVersion + ", platform " + Application.platform);
            Trace.Log("versions: build " + ModEnv.GamePatch + ", co-op protocol " + Net.Session.NetVersion +
                      (ModEnv.ProtocolVersionBaked is int baked && baked != Net.Session.ModNetVersion
                          ? " (the build says " + baked + ": it was made with another k2c/version.py)"
                          : ""));
            if (Isolation.Active)
                Trace.Log("isolation: data folder " + Isolation.DataDir + " (saves and preferences stay there)");

            // Unity Cloud Diagnostics uploads every logged exception ("Uploading Crash Report").
            CrashReportHandler.enableCaptureExceptions = false;
            CrashReportHandler.logBufferSize = 0;

            // Offline: SeasonalEventManager reports "no connection" instead of logging in.
            SeasonalEventManager.FakeNoConnection = true;
            DlcHooks.Install();

            AccessReport = AccessProbe.Run();
            Trace.Log("access to private game members: " + AccessReport);

            // Test instances (rig data folder set, or K2C_MUTE=1) never make a sound.
            _mute = Isolation.Active || ModEnv.Get(ModEnv.MuteVariable, null) == "1";
            if (_mute) Mute();

            var gate = ModEnv.Get(ModEnv.AutomationVariable, ModEnv.AutomationProperty);
            if (gate != null) _automation = Controller.TryCreate(gate);
            if (_automation != null)
            {
                Testing.GameCommands.Install();
                Rtc.RtcCommands.Install();     // test aid: the direct path's library (docs/port/automation.md)
                Net.NetPathCommands.Install(); // test aid: the session's links and direct paths
                OfflineMenuHooks.Install();
            }
            Settings.SettingsRuntime.Install();
            Net.DirectSetting.Register();       // "Connect directly", before the cheats entry
            Hud.NetOverlay.Register();          // "Network info" (docs/port/network-overlay.md), next to it
            Net.PlayerNameSetting.Register();   // "Name" (docs/port/player-names.md); not first: opening the page must not focus a field
            Net.UpdateCheck.Register();         // "Check for patches" (the patch notice at the title)
            Cheats.CheatSetting.Register();     // after the page's own entries: last on the Mod page
        }

        private bool _mute;
        private float _nextMute;

        private static void Mute()
        {
            AudioListener.volume = 0f;
            AudioListener.pause = true;
            Trace.Once("audio.mute", "audio muted (AudioListener.volume = 0, paused; output " +
                       AudioSettings.GetConfiguration().speakerMode + ", " + AudioSettings.outputSampleRate + " Hz)");
        }

        private void Update()
        {
            MainThread.Drain();
            Net.Session.Tick();
            _automation?.Tick();
            // The game may touch the listener when scenes change; keep it silent.
            if (_mute && Time.realtimeSinceStartup >= _nextMute)
            {
                _nextMute = Time.realtimeSinceStartup + 0.5f;
                if (AudioListener.volume != 0f || !AudioListener.pause) Mute();
            }
        }

        private void OnApplicationQuit()
        {
            Isolation.FlushPrefs();
            Net.Session.Shutdown();
            _automation?.Stop();
            _automation = null;
        }
    }
}
