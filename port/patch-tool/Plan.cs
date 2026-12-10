// SPDX-License-Identifier: AGPL-3.0-or-later
using System.Text.Json;
using System.Text.Json.Serialization;

namespace K2C.Patcher;

/// <summary>A patch plan: which assemblies to rewrite and how. Read from JSON.</summary>
public sealed class Plan
{
    /// <summary>File name of the mod assembly that holds the hook methods.</summary>
    [JsonPropertyName("mod_assembly")] public string ModAssembly { get; set; } = "";

    [JsonPropertyName("patches")] public List<Patch> Patches { get; set; } = new();

    public static Plan Load(string path)
    {
        var options = new JsonSerializerOptions { ReadCommentHandling = JsonCommentHandling.Skip, AllowTrailingCommas = true };
        var plan = JsonSerializer.Deserialize<Plan>(File.ReadAllText(path), options)
                   ?? throw new PatchException($"plan '{path}' is empty");
        if (string.IsNullOrWhiteSpace(plan.ModAssembly))
            throw new PatchException($"plan '{path}' has no 'mod_assembly'");
        return plan;
    }

    /// <summary>Several plan files applied as one: patches in the order given, one common mod assembly.</summary>
    public static Plan LoadAll(IReadOnlyList<string> paths)
    {
        if (paths.Count == 0) throw new PatchException("missing --plan");
        var merged = Load(paths[0]);
        foreach (var path in paths.Skip(1))
        {
            var next = Load(path);
            if (!string.Equals(next.ModAssembly, merged.ModAssembly, StringComparison.OrdinalIgnoreCase))
                throw new PatchException($"plan '{path}' names mod assembly '{next.ModAssembly}', expected '{merged.ModAssembly}'");
            merged.Patches.AddRange(next.Patches);
        }
        return merged;
    }
}

public sealed class Patch
{
    /// <summary>prefix | replace | redirect_call | field_not_serialized</summary>
    [JsonPropertyName("op")] public string Op { get; set; } = "";

    /// <summary>Target assembly file name; "*" means every assembly given to the patcher (redirect_call only).</summary>
    [JsonPropertyName("assembly")] public string Assembly { get; set; } = "";

    /// <summary>Full type name; nested types use '/' (Outer/Inner).</summary>
    [JsonPropertyName("type")] public string? Type { get; set; }

    [JsonPropertyName("method")] public string? Method { get; set; }

    /// <summary>Optional parameter type full names, to pick one overload (of the patched method, or for
    /// redirect_call of the called target).</summary>
    [JsonPropertyName("params")] public List<string>? Params { get; set; }

    [JsonPropertyName("field")] public string? Field { get; set; }

    /// <summary>For redirect_call: "Namespace.Type::Method" of the method whose call sites are rewritten.</summary>
    [JsonPropertyName("target")] public string? Target { get; set; }

    /// <summary>For redirect_call: only call sites inside this type (full name, nested types with '/')
    /// and the types nested in it, such as the state machines of its async methods. Null: every type.</summary>
    [JsonPropertyName("within")] public string? Within { get; set; }

    /// <summary>"Namespace.Type::Method" in the mod assembly.</summary>
    [JsonPropertyName("hook")] public string? Hook { get; set; }

    /// <summary>When true, a patch that matches nothing is reported but is not an error.</summary>
    [JsonPropertyName("optional")] public bool Optional { get; set; }

    public string Describe() => Op switch
    {
        "redirect_call" => $"redirect_call {Target} -> {Hook} in {Assembly}" + (Within != null ? $" within {Within}" : ""),
        "field_not_serialized" => $"field_not_serialized {Type}.{Field} in {Assembly}",
        _ => $"{Op} {Type}::{Method} -> {Hook} in {Assembly}",
    };
}

public sealed class PatchException : Exception
{
    public PatchException(string message) : base(message) { }
}
