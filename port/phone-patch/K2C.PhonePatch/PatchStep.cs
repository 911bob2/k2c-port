// SPDX-License-Identifier: AGPL-3.0-or-later
using K2C.Patcher;

namespace K2C.PhonePatch;

/// <summary>
/// The patch step as k2c/mod.py does it on a PC, without the two compiles: the mod arrives
/// compiled, the plans are applied by the PC patcher's own code.
///
/// Inputs are only read. The output folder receives every game assembly (the patched copy where a
/// plan changed it, the user's file otherwise) and the mod with the per-user values written in;
/// engine and class-library assemblies are left to the step that assembles the player.
/// </summary>
public sealed class PatchStep
{
    public const string ModAssembly = "K2C.Mod.dll";

    // Class-library assemblies come with the runtime, not with the game (k2c/mod.py, is_class_library).
    private static readonly string[] ClassLibraryPrefixes = { "System.", "Mono.", "Microsoft.", "I18N" };
    private static readonly HashSet<string> ClassLibraryNames = new(StringComparer.Ordinal)
        { "mscorlib.dll", "netstandard.dll", "System.dll", "Accessibility.dll" };

    public string ManagedDir { get; }
    public string EngineDir { get; }
    public string PrebuiltMod { get; }
    public IReadOnlyList<string> Plans { get; }
    public string OutDir { get; }
    public string WorkDir { get; }

    public PatchStep(string managedDir, string engineDir, string prebuiltMod, IReadOnlyList<string> plans,
        string outDir, string? workDir)
    {
        ManagedDir = Path.GetFullPath(managedDir);
        EngineDir = Path.GetFullPath(engineDir);
        PrebuiltMod = Path.GetFullPath(prebuiltMod);
        Plans = plans;
        OutDir = Path.TrimEndingDirectorySeparator(Path.GetFullPath(outDir));
        WorkDir = Path.GetFullPath(workDir ?? OutDir + ".work");
        if (!File.Exists(Path.Combine(ManagedDir, "Assembly-CSharp.dll")))
            throw new PatchException($"{ManagedDir} has no Assembly-CSharp.dll");
        if (!File.Exists(Path.Combine(EngineDir, "UnityEngine.CoreModule.dll")))
            throw new PatchException($"{EngineDir} has no UnityEngine.CoreModule.dll");
        if (!File.Exists(PrebuiltMod))
            throw new PatchException($"the prebuilt mod is missing: {PrebuiltMod}");
        if (plans.Count == 0)
            throw new PatchException("no --plan given");
        if (string.Equals(OutDir, Path.TrimEndingDirectorySeparator(ManagedDir), StringComparison.OrdinalIgnoreCase))
            throw new PatchException("the output folder must differ from the game's Managed folder");
    }

    public static bool IsClassLibrary(string name) =>
        ClassLibraryNames.Contains(name) || ClassLibraryPrefixes.Any(prefix => name.StartsWith(prefix, StringComparison.Ordinal));

    /// <summary>Assemblies of the game's Managed folder that belong to the game (not the engine, not the class library).</summary>
    public List<string> GameAssemblies()
    {
        var engine = new HashSet<string>(Directory.GetFiles(EngineDir, "*.dll").Select(path => Path.GetFileName(path)!),
            StringComparer.OrdinalIgnoreCase);
        return Directory.GetFiles(ManagedDir, "*.dll").Select(path => Path.GetFileName(path)!)
            .Where(name => !engine.Contains(name) && !IsClassLibrary(name) && name != ModAssembly)
            .OrderBy(name => name, StringComparer.Ordinal).ToList();
    }

    public sealed record Result(int Applied, List<string> Patched, int Assemblies);

    public Result Run(ModValues values, Action<string> say)
    {
        var names = GameAssemblies();
        var stage = Path.Combine(WorkDir, "stage");
        var modDir = Path.Combine(WorkDir, "mod");
        var patchedDir = Path.Combine(WorkDir, "patched");
        foreach (var dir in new[] { stage, modDir, patchedDir })
        {
            if (Directory.Exists(dir)) Directory.Delete(dir, recursive: true);
            Directory.CreateDirectory(dir);
        }

        var mod = Path.Combine(modDir, ModAssembly);
        var stamped = ModStamp.Stamp(PrebuiltMod, mod, values.Values);
        say($"mod: {stamped} value(s) written ({string.Join(", ", values.Values.Keys.OrderBy(k => k, StringComparer.Ordinal))})");

        // The plans' "*" patches look at every assembly of the input folder, so it holds the game's own only.
        foreach (var name in names) File.Copy(Path.Combine(ManagedDir, name), Path.Combine(stage, name));

        var applier = new PlanApplier(Plan.LoadAll(Plans), stage, patchedDir, new[] { ManagedDir, EngineDir, modDir });
        var applied = applier.Apply();
        foreach (var line in applier.Log) say(line);

        var patched = Directory.GetFiles(patchedDir, "*.dll").Select(path => Path.GetFileName(path)!)
            .OrderBy(name => name, StringComparer.Ordinal).ToList();
        if (patched.Count == 0)
            throw new PatchException($"the plans changed no assembly; the game code would go out unpatched ({patchedDir})");

        if (Directory.Exists(OutDir)) Directory.Delete(OutDir, recursive: true);
        Directory.CreateDirectory(OutDir);
        foreach (var name in names)
        {
            var source = patched.Contains(name) ? Path.Combine(patchedDir, name) : Path.Combine(ManagedDir, name);
            File.Copy(source, Path.Combine(OutDir, name));
        }
        File.Copy(mod, Path.Combine(OutDir, ModAssembly));
        try
        {
            Directory.Delete(stage, recursive: true);
        }
        catch (IOException)
        {
            // Windows only: the plan code's assembly resolver still holds files it looked into. The
            // staged copies are scratch; the next run clears the folder before it starts.
        }
        return new Result(applied, patched, names.Count);
    }
}
