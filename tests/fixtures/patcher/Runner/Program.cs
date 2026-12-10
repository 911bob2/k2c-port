// SPDX-License-Identifier: AGPL-3.0-or-later
// Loads FixtureGame.dll (and FixtureMod.dll if present) from a directory and prints what the
// fixture methods return, one "key=value" per line, so a test can compare before and after patching.
using System.Reflection;
using System.Runtime.Loader;

var dir = Path.GetFullPath(args[0]);
AssemblyLoadContext.Default.Resolving += (context, name) =>
{
    var candidate = Path.Combine(dir, name.Name + ".dll");
    return File.Exists(candidate) ? context.LoadFromAssemblyPath(candidate) : null;
};

var game = AssemblyLoadContext.Default.LoadFromAssemblyPath(Path.Combine(dir, "FixtureGame.dll"));
var serviceType = game.GetType("Fixture.Service", throwOnError: true)!;
var service = Activator.CreateInstance(serviceType)!;

object? Call(string name, params object[] arguments)
{
    var types = arguments.Select(a => a.GetType()).ToArray();
    var method = serviceType.GetMethod(name, BindingFlags.Public | BindingFlags.Instance | BindingFlags.Static, null, types, null)
                 ?? throw new MissingMethodException(name);
    return method.Invoke(method.IsStatic ? null : service, arguments);
}

Call("Start");
Console.WriteLine($"calls={serviceType.GetField("Calls")!.GetValue(null)}");
Console.WriteLine($"compute3={Call("Compute", 3)}");
Console.WriteLine($"compute7={Call("Compute", 7)}");
Console.WriteLine($"name={Call("Name")}");
Console.WriteLine($"describe1={Call("Describe", "p")}");
Console.WriteLine($"describe2={Call("Describe", "p", 4)}");
Console.WriteLine($"datapath={Call("DataPath")}");
Console.WriteLine($"labels={Call("Labels")}");
Console.WriteLine($"marks={Call("Marks")}");

var persisted = serviceType.GetField("persisted", BindingFlags.NonPublic | BindingFlags.Instance)!;
Console.WriteLine($"persisted_notserialized={persisted.IsNotSerialized}");
Console.WriteLine($"persisted_has_serializefield={persisted.GetCustomAttributesData().Any(a => a.AttributeType.FullName == "UnityEngine.SerializeField")}");
Console.WriteLine($"secret_is_private={serviceType.GetField("secret", BindingFlags.NonPublic | BindingFlags.Instance)!.IsPrivate}");
