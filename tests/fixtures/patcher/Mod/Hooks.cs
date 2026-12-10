// SPDX-License-Identifier: AGPL-3.0-or-later
using System;

[assembly: System.Runtime.CompilerServices.IgnoresAccessChecksTo("FixtureGame")]

namespace System.Runtime.CompilerServices
{
    /// <summary>Tells the runtime this assembly may use non-public members of the named assembly.</summary>
    [AttributeUsage(AttributeTargets.Assembly, AllowMultiple = true)]
    internal sealed class IgnoresAccessChecksToAttribute : Attribute
    {
        public IgnoresAccessChecksToAttribute(string assemblyName) => AssemblyName = assemblyName;
        public string AssemblyName { get; }
    }
}

namespace Fixture.Mod
{
    public static class Hooks
    {
        // prefix on a void method: count the call and skip the original.
        public static bool Start(Fixture.Service self)
        {
            Fixture.Service.Calls += 1;
            return true;
        }

        // prefix on a value-returning method: override one input, let the rest through.
        // Reads a private field and calls a private method through the publicized reference.
        public static bool Compute(Fixture.Service self, int x, out int result)
        {
            result = 0;
            if (x != 7) return false;
            result = 700 + self.secret + self.Secret();
            return true;
        }

        public static string Name(Fixture.Service self) => "replaced";

        // prefix on one overload only; the instance is taken as object.
        public static bool DescribeCount(object self, string prefix, int count, out string result)
        {
            result = prefix + "#" + count;
            return true;
        }

        public static string Root() => "mod-root";

        // redirect_call restricted to one overload of the target with "params".
        public static string LabelCount(string text, int count) => "H:" + text + count;

        // redirect_call restricted to the call sites inside one type with "within".
        public static string MarkWithin() => "mod-mark";
    }
}
