// SPDX-License-Identifier: AGPL-3.0-or-later
using K2C.Patcher;

// k2c-patcher: rewrites .NET assemblies of the user's own game copy.
//
//   k2c-patcher apply --plan plan.json [--plan more.json]... --in <dir> --out <dir> [--search <dir>]...
//       Apply one or more patch plans, in order. Patched assemblies are written to --out; --in is never modified.
//   k2c-patcher publicize --in <assembly.dll> --out <assembly.dll> [--search <dir>]...
//       Write a compile-time reference copy with every member public.

static string Require(Dictionary<string, List<string>> options, string name) =>
    options.TryGetValue(name, out var values) && values.Count > 0
        ? values[^1]
        : throw new PatchException($"missing --{name}");

static Dictionary<string, List<string>> ParseOptions(string[] args)
{
    var options = new Dictionary<string, List<string>>();
    for (var i = 1; i < args.Length; i++)
    {
        if (!args[i].StartsWith("--") || i + 1 >= args.Length)
            throw new PatchException($"unexpected argument '{args[i]}'");
        var name = args[i][2..];
        if (!options.TryGetValue(name, out var values)) options[name] = values = new List<string>();
        values.Add(args[++i]);
    }
    return options;
}

try
{
    if (args.Length == 0)
    {
        Console.Error.WriteLine("usage: k2c-patcher <apply|publicize> [options]");
        return 2;
    }
    var options = ParseOptions(args);
    var search = options.TryGetValue("search", out var dirs) ? dirs : new List<string>();
    switch (args[0])
    {
        case "apply":
        {
            var plans = options.TryGetValue("plan", out var planFiles) ? planFiles : new List<string>();
            var applier = new PlanApplier(Plan.LoadAll(plans), Require(options, "in"), Require(options, "out"), search);
            var applied = applier.Apply();
            foreach (var line in applier.Log) Console.WriteLine(line);
            Console.WriteLine($"k2c-patcher: {applied} change(s) applied");
            return 0;
        }
        case "publicize":
        {
            var changed = Publicizer.Publicize(Require(options, "in"), Require(options, "out"), search);
            Console.WriteLine($"k2c-patcher: publicized {changed} member(s) -> {Require(options, "out")}");
            return 0;
        }
        default:
            throw new PatchException($"unknown command '{args[0]}'");
    }
}
catch (PatchException error)
{
    Console.Error.WriteLine($"k2c-patcher: error: {error.Message}");
    return 1;
}
