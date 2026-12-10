// SPDX-License-Identifier: AGPL-3.0-or-later
using System;

namespace UnityEngine
{
    // Same full name as the engine attribute the patcher looks for.
    [AttributeUsage(AttributeTargets.Field)]
    public sealed class SerializeField : Attribute { }
}

namespace Fixture
{
    public static class Paths
    {
        public static string Root() => "game-root";

        public static string Label(string text) => "L:" + text;

        public static string Label(string text, int count) => "L:" + text + count;

        public static string Mark() => "game-mark";
    }

    // Call sites of Paths.Mark in a type and in a type nested in it ("within" in a redirect_call).
    public static class Writer
    {
        public static string Outer() => Paths.Mark();

        public static class Inner
        {
            public static string Mark() => Paths.Mark();
        }
    }

    public class Service
    {
        public static int Calls;

        private int secret = 41;

        [UnityEngine.SerializeField]
        private int persisted = 5;

        public void Start() => Calls += 100;

        public int Compute(int x) => x * 2;

        public string Name() => "original";

        public string Describe(string prefix) => prefix + ":one";

        public string Describe(string prefix, int count) => prefix + ":" + count;

        public static string DataPath() => Paths.Root() + "/saves";

        public static string Labels() => Paths.Label("a") + "|" + Paths.Label("b", 2);

        // Service's own call stays; the two in Writer (one nested) are redirected.
        public static string Marks() => Paths.Mark() + "|" + Writer.Outer() + "|" + Writer.Inner.Mark();

        private int Secret() => secret;

        public int Persisted() => persisted;
    }
}
