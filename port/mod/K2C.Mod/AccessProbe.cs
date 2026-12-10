// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Runtime.CompilerServices;

namespace K2C.Mod
{
    /// <summary>
    /// Answers, on the runtime actually in use, whether mod code compiled against the publicized
    /// reference assemblies may touch members the shipped game keeps private. Each probe lives in
    /// its own non-inlined method because a runtime that enforces access fails when it compiles
    /// the calling method, not when the member is reached.
    /// </summary>
    public static class AccessProbe
    {
        public static string Run()
        {
            return "private_static_field=" + Try(ReadPrivateStaticField) +
                   " private_instance_method=" + Try(CallPrivateMethod) +
                   " protected_static_field=" + Try(ReadProtectedStaticField);
        }

        private static string Try(Func<string> probe)
        {
            try
            {
                return "ok(" + probe() + ")";
            }
            catch (Exception error)
            {
                return error.GetType().Name;
            }
        }

        // DlcService._dlcProvider is private static.
        [MethodImpl(MethodImplOptions.NoInlining)]
        private static string ReadPrivateStaticField() => DlcService._dlcProvider == null ? "null" : "set";

        // PlayfabAnalytics.TryLoginAnonymously is a private instance method. The probe only needs
        // the JIT to accept the call; it is never reached with a real instance.
        [MethodImpl(MethodImplOptions.NoInlining)]
        private static string CallPrivateMethod()
        {
            PlayfabAnalytics instance = null;
            if (instance != null) instance.TryLoginAnonymously();
            return "compiled";
        }

        // SteamManager.s_EverInitialized is protected static.
        [MethodImpl(MethodImplOptions.NoInlining)]
        private static string ReadProtectedStaticField() => SteamManager.s_EverInitialized ? "true" : "false";
    }
}
