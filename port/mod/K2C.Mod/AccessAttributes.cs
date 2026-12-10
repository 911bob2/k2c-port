// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The mod is compiled against publicized reference copies of these assemblies. At run time the
// shipped copies keep their private members private; see docs/port/patches.md ("Access to private
// members") for what each runtime does with the attribute below.
#if !K2C_NO_IGNORES_ACCESS
[assembly: System.Runtime.CompilerServices.IgnoresAccessChecksTo("Assembly-CSharp")]
[assembly: System.Runtime.CompilerServices.IgnoresAccessChecksTo("Assembly-CSharp-firstpass")]
[assembly: System.Runtime.CompilerServices.IgnoresAccessChecksTo("Haglet-Assembly-CSharp-02")]
[assembly: System.Runtime.CompilerServices.IgnoresAccessChecksTo("PlayFab")]
[assembly: System.Runtime.CompilerServices.IgnoresAccessChecksTo("Rewired_Core")]

namespace System.Runtime.CompilerServices
{
    /// <summary>Tells a runtime that honours it that this assembly may use non-public members of the named assembly.</summary>
    [AttributeUsage(AttributeTargets.Assembly, AllowMultiple = true)]
    internal sealed class IgnoresAccessChecksToAttribute : Attribute
    {
        public IgnoresAccessChecksToAttribute(string assemblyName) => AssemblyName = assemblyName;

        public string AssemblyName { get; }
    }
}
#endif
