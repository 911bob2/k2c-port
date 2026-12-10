// SPDX-License-Identifier: AGPL-3.0-or-later
using System.Text;
using K2C.Patcher;
using K2C.PhonePatch;

// k2c-phonepatch: the patch step of the build, for a device without a C# compiler.
//
//   k2c-phonepatch patch --managed <dir> --engine <dir> --mod <K2C.Mod.dll> --plan <plan.json> [--plan <more.json>]...
//                        --out <dir> [--work <dir>] [--owned-dlc 1+2+3] [--relay wss://...] [--game-version 2.5.0]
//                        [--release-url https://...] [--patch-version 0.1.0] [--protocol 1]
//       The whole step: write the per-user values into a copy of the prebuilt mod, apply the plans to a
//       copy of the game's own assemblies, and fill --out with every game assembly (patched or as it
//       was) plus the mod. --managed and the prebuilt mod are only read.
//   k2c-phonepatch stamp --in <K2C.Mod.dll> --out <K2C.Mod.dll> [--set Key=Value]...
//       Only the metadata part: set AssemblyMetadata values of an assembly.
//   k2c-phonepatch apply --plan <plan.json>... --in <dir> --out <dir> [--search <dir>]...
//       Only the plan part, with the PC patcher's arguments.
//   k2c-phonepatch dump --in <assembly.dll> --out <file.txt>
//       A text listing of an assembly (types, members, code, attributes) for comparing two builds.

static string Require(Dictionary<string, List<string>> options, string name) =>
    options.TryGetValue(name, out var values) && values.Count > 0
        ? values[^1]
        : throw new PatchException($"missing --{name}");

static string? Optional(Dictionary<string, List<string>> options, string name) =>
    options.TryGetValue(name, out var values) && values.Count > 0 ? values[^1] : null;

static List<string> All(Dictionary<string, List<string>> options, string name) =>
    options.TryGetValue(name, out var values) ? values : new List<string>();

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
        Console.Error.WriteLine("usage: k2c-phonepatch <patch|stamp|apply|dump> [options]");
        return 2;
    }
    var options = ParseOptions(args);
    switch (args[0])
    {
        case "patch":
        {
            var step = new PatchStep(
                managedDir: Require(options, "managed"),
                engineDir: Require(options, "engine"),
                prebuiltMod: Require(options, "mod"),
                plans: All(options, "plan"),
                outDir: Require(options, "out"),
                workDir: Optional(options, "work"));
            var values = ModValues.Checked(Optional(options, "owned-dlc"), Optional(options, "relay"),
                Optional(options, "game-version"), Optional(options, "release-url"),
                Optional(options, "patch-version"), Optional(options, "protocol"));
            var result = step.Run(values, Console.WriteLine);
            Console.WriteLine($"k2c-phonepatch: {result.Applied} change(s) applied, {result.Patched.Count} assembly(ies) " +
                              $"patched, {result.Assemblies} game assembly(ies) and the mod written to {step.OutDir}");
            return 0;
        }
        case "stamp":
        {
            var values = new Dictionary<string, string>();
            foreach (var item in All(options, "set"))
            {
                var at = item.IndexOf('=');
                if (at <= 0) throw new PatchException($"--set needs Key=Value, got '{item}'");
                values[item[..at]] = item[(at + 1)..];
            }
            var changed = ModStamp.Stamp(Require(options, "in"), Require(options, "out"), values);
            Console.WriteLine($"k2c-phonepatch: {changed} value(s) set -> {Require(options, "out")}");
            return 0;
        }
        case "apply":
        {
            var applier = new PlanApplier(Plan.LoadAll(All(options, "plan")), Require(options, "in"),
                Require(options, "out"), All(options, "search"));
            var applied = applier.Apply();
            foreach (var line in applier.Log) Console.WriteLine(line);
            Console.WriteLine($"k2c-phonepatch: {applied} change(s) applied");
            return 0;
        }
        case "dump":
        {
            File.WriteAllText(Require(options, "out"), AssemblyDump.Dump(Require(options, "in")), new UTF8Encoding(false));
            return 0;
        }
        default:
            throw new PatchException($"unknown command '{args[0]}'");
    }
}
catch (PatchException error)
{
    Console.Error.WriteLine($"k2c-phonepatch: error: {error.Message}");
    return 1;
}
