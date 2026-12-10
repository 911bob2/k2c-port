// SPDX-License-Identifier: AGPL-3.0-or-later
using System.Text.RegularExpressions;
using K2C.Patcher;
using Mono.Cecil;

namespace K2C.PhonePatch;

/// <summary>
/// The per-user values of the mod. On a PC they are compiler properties (port/mod/K2C.Mod/K2C.Mod.csproj
/// writes them as AssemblyMetadata attributes, port/mod/K2C.Mod/ModEnv.cs reads them); here they are
/// written into the same attributes of an assembly that is already compiled.
/// </summary>
public sealed class ModValues
{
    public const string OwnedDlcKey = "K2C.OwnedDlc";
    public const string RelayUrlKey = "K2C.RelayUrl";
    public const string GameVersionKey = "K2C.GameVersion";
    public const string ReleaseUrlKey = "K2C.ReleaseUrl";
    public const string PatchVersionKey = "K2C.ModVersion";
    public const string ProtocolVersionKey = "K2C.ProtocolVersion";

    /// <summary>Metadata key to value; a key that is absent keeps the prebuilt assembly's value.</summary>
    public Dictionary<string, string> Values { get; } = new();

    /// <summary>
    /// Check the values the way k2c/mod.py does before a PC build and put them in the form that
    /// build writes (app IDs joined with '+'). A null argument leaves that value as it is.
    /// <paramref name="releaseUrl"/> is the address of the release file the game's patch notice
    /// reads; <paramref name="patchVersion"/> is the patch version the prebuilt mod belongs to (a
    /// bundle's mod is compiled with it already, so it is only given when that is not so);
    /// <paramref name="protocolVersion"/> is the co-op protocol number, which belongs to the mod's
    /// code: <see cref="ModStamp.Stamp"/> refuses one that differs from the prebuilt mod's.
    /// </summary>
    public static ModValues Checked(string? ownedDlc, string? relayUrl, string? gameVersion,
        string? releaseUrl = null, string? patchVersion = null, string? protocolVersion = null)
    {
        var result = Checked(ownedDlc, relayUrl, gameVersion);
        if (releaseUrl != null)
        {
            if (releaseUrl.Any(c => ";%$@\"'".Contains(c) || c < 0x21 || c > 0x7E))
                throw new PatchException($"release file address has characters that cannot go into the build: '{releaseUrl}'");
            if (releaseUrl.Length > 0 && !releaseUrl.StartsWith("https://", StringComparison.OrdinalIgnoreCase)
                                      && !releaseUrl.StartsWith("http://", StringComparison.OrdinalIgnoreCase))
                throw new PatchException($"release file address must start with https:// or http://: '{releaseUrl}'");
            result.Values[ReleaseUrlKey] = releaseUrl;
        }
        if (patchVersion != null)
        {
            if (!Regex.IsMatch(patchVersion, @"\A[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}([-+][0-9A-Za-z._+-]{1,20})?\z"))
                throw new PatchException($"patch version cannot go into the build: '{patchVersion}'");
            result.Values[PatchVersionKey] = patchVersion;
        }
        if (protocolVersion != null)
        {
            if (!Regex.IsMatch(protocolVersion, @"\A[1-9][0-9]{0,3}\z"))
                throw new PatchException($"protocol version must be a number from 1 to 9999: '{protocolVersion}'");
            result.Values[ProtocolVersionKey] = protocolVersion;
        }
        return result;
    }

    public static ModValues Checked(string? ownedDlc, string? relayUrl, string? gameVersion)
    {
        var result = new ModValues();
        if (ownedDlc != null)
        {
            var ids = new List<string>();
            foreach (var part in ownedDlc.Split(new[] { ',', ';', ' ', '+' }, StringSplitOptions.RemoveEmptyEntries))
            {
                if (!int.TryParse(part, out var id) || id <= 0)
                    throw new PatchException($"owned DLC must be Steam app IDs, got '{part}'");
                ids.Add(id.ToString(System.Globalization.CultureInfo.InvariantCulture));
            }
            result.Values[OwnedDlcKey] = string.Join("+", ids);
        }
        if (relayUrl != null)
        {
            if (relayUrl.Any(c => ";%$@\"'".Contains(c) || c < 0x21 || c > 0x7E))
                throw new PatchException($"relay URL has characters that cannot go into the build: '{relayUrl}'");
            if (relayUrl.Length > 0 && !relayUrl.StartsWith("ws://", StringComparison.OrdinalIgnoreCase)
                                    && !relayUrl.StartsWith("wss://", StringComparison.OrdinalIgnoreCase))
                throw new PatchException($"relay URL must start with ws:// or wss://: '{relayUrl}'");
            result.Values[RelayUrlKey] = relayUrl;
        }
        if (gameVersion != null)
        {
            if (!Regex.IsMatch(gameVersion, @"\A[0-9A-Za-z._+-]{1,32}\z"))
                throw new PatchException($"game version cannot go into the build: '{gameVersion}'");
            result.Values[GameVersionKey] = gameVersion;
        }
        return result;
    }
}

public static class ModStamp
{
    private const string MetadataAttribute = "System.Reflection.AssemblyMetadataAttribute";

    /// <summary>
    /// Copy an assembly with the given AssemblyMetadata values set. Every key must already be an
    /// attribute of the assembly: the mod is compiled with all of them, empty where nothing was
    /// given, so a missing key means the file is not the mod this tool was made for.
    /// Returns the number of values that changed.
    /// </summary>
    public static int Stamp(string inputPath, string outputPath, IReadOnlyDictionary<string, string> values)
    {
        if (string.Equals(Path.GetFullPath(inputPath), Path.GetFullPath(outputPath), StringComparison.OrdinalIgnoreCase))
            throw new PatchException("the stamped copy must not replace the prebuilt assembly");
        using var assembly = AssemblyDefinition.ReadAssembly(inputPath, new ReaderParameters { InMemory = true });
        var text = assembly.MainModule.TypeSystem.String;
        var changed = 0;
        foreach (var (key, value) in values.OrderBy(pair => pair.Key, StringComparer.Ordinal))
        {
            var attribute = assembly.CustomAttributes.FirstOrDefault(a =>
                a.AttributeType.FullName == MetadataAttribute && a.ConstructorArguments.Count == 2 &&
                a.ConstructorArguments[0].Value as string == key);
            if (attribute == null)
                throw new PatchException($"'{Path.GetFileName(inputPath)}' has no assembly metadata '{key}'");
            var before = attribute.ConstructorArguments[1].Value as string;
            if (before == value) continue;
            // The co-op protocol is a property of the compiled code (Session.ModNetVersion): a mod
            // that says another number would be let into rooms whose frames it does not speak.
            if (key == ModValues.ProtocolVersionKey && !string.IsNullOrEmpty(before))
                throw new PatchException($"'{Path.GetFileName(inputPath)}' was built for co-op protocol {before}; " +
                                         $"it cannot be stamped as protocol {value}");
            attribute.ConstructorArguments[1] = new CustomAttributeArgument(text, value);
            changed++;
        }
        Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(outputPath))!);
        assembly.Write(outputPath);
        return changed;
    }

    /// <summary>The AssemblyMetadata values of an assembly, for reports and checks.</summary>
    public static Dictionary<string, string> Read(string path)
    {
        using var assembly = AssemblyDefinition.ReadAssembly(path, new ReaderParameters { InMemory = true });
        var result = new Dictionary<string, string>();
        foreach (var attribute in assembly.CustomAttributes)
            if (attribute.AttributeType.FullName == MetadataAttribute && attribute.ConstructorArguments.Count == 2)
                result[(string)attribute.ConstructorArguments[0].Value] = attribute.ConstructorArguments[1].Value as string ?? "";
        return result;
    }
}
