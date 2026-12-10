// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using PlayFab;
using PlayFab.ClientModels;
using PlayFab.Internal;
using UnityEngine;

namespace K2C.Mod.Hooks
{
    /// <summary>
    /// Keeps the port offline: no PlayFab login, analytics or seasonal-event polling, and no
    /// in-app purchase store. Two layers: the game's own entry points are short-circuited, and
    /// PlayFab's HTTP transport is replaced by one that fails every request locally, so a call
    /// path the first layer misses still never leaves the machine.
    /// </summary>
    public static class OnlineHooks
    {
        internal static PlayFabError OfflineError(string endpoint) => new PlayFabError
        {
            ApiEndpoint = endpoint,
            HttpCode = 0,
            HttpStatus = "offline",
            Error = PlayFabErrorCode.ConnectionError,
            ErrorMessage = "K2C Port does not use online services.",
        };

        // PlayfabManager.SendPlayfabRequest(request, failed): the game's wrapper around most
        // PlayFab calls. Never run the request; report a connection error on the next frame.
        public static void SendPlayfabRequest(Action request, Action<PlayFabError> failedCallback)
        {
            Trace.Once("playfab.request", "PlayFab request refused (offline)");
            if (failedCallback != null) MainThread.Post(() => failedCallback(OfflineError(null)));
        }

        // PlayFab.PluginManager.CreatePlayFabTransportPlugin: the only factory of PlayFab's HTTP
        // transports. Every PlayFab API call goes through the transport it returns.
        public static ITransportPlugin CreatePlayFabTransportPlugin(object self)
        {
            Trace.Once("playfab.transport", "PlayFab transport replaced by the offline transport");
            return new OfflineTransport();
        }

        public static bool PlayfabAnalytics_Setup(object self)
        {
            Trace.Once("analytics.setup", "PlayfabAnalytics.Setup skipped (no analytics)");
            return true;
        }

        public static bool PlayfabAnalytics_SendEvent(object self, string eventName, Dictionary<string, object> body)
        {
            Trace.Once("analytics.event." + eventName, "analytics event dropped: " + eventName);
            return true;
        }

        public static bool PlayfabAnalytics_SetPlayerStatistic(object self, List<StatisticUpdate> statistics)
        {
            Trace.Once("analytics.statistic", "analytics statistic dropped");
            return true;
        }

        // SeasonalEventManager.OnEnable starts a coroutine that logs in to PlayFab every 5 s.
        public static bool SeasonalEventManager_OnEnable(object self)
        {
            Trace.Once("seasonal.poll", "seasonal-event polling not started");
            return true;
        }

        // InAppPurchaseManager.OnEnable/Start: Unity IAP on Android and iOS (desktop already
        // disables the component itself). Disable it everywhere.
        public static bool InAppPurchaseManager_OnEnable(object self)
        {
            Trace.Once("iap.enable", "InAppPurchaseManager disabled (no store)");
            if (self is Behaviour behaviour) behaviour.enabled = false;
            return true;
        }

        public static bool InAppPurchaseManager_Start(object self) => true;
    }

    /// <summary>A PlayFab transport that answers every request with a local connection error.</summary>
    public sealed class OfflineTransport : ITransportPlugin
    {
        public bool IsInitialized { get; private set; }

        public void Initialize() => IsInitialized = true;

        public void Update() { }

        public void OnDestroy() { }

        public void SimpleGetCall(string fullUrl, Action<byte[]> successCallback, Action<string> errorCallback) =>
            Refuse(fullUrl, errorCallback);

        public void SimplePutCall(string fullUrl, byte[] payload, Action<byte[]> successCallback, Action<string> errorCallback) =>
            Refuse(fullUrl, errorCallback);

        public void SimplePostCall(string fullUrl, byte[] payload, Action<byte[]> successCallback, Action<string> errorCallback) =>
            Refuse(fullUrl, errorCallback);

        private static void Refuse(string url, Action<string> errorCallback)
        {
            Trace.Once("playfab.simple", "PlayFab HTTP call refused (offline)");
            if (errorCallback != null) MainThread.Post(() => errorCallback("offline"));
        }

        public void MakeApiCall(object reqContainer)
        {
            var request = reqContainer as CallRequestContainer;
            Trace.Once("playfab.api." + (request?.ApiEndpoint ?? "?"), "PlayFab API call refused (offline): " + (request?.ApiEndpoint ?? "?"));
            if (request?.ErrorCallback == null) return;
            var error = OnlineHooks.OfflineError(request.ApiEndpoint);
            error.CustomData = request.CustomData;
            request.Error = error;
            MainThread.Post(() => request.ErrorCallback(error));
        }

        public int GetPendingMessages() => 0;
    }
}
