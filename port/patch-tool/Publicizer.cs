// SPDX-License-Identifier: AGPL-3.0-or-later
using Mono.Cecil;

namespace K2C.Patcher;

/// <summary>
/// Writes a reference-only copy of an assembly in which every type and member is public,
/// so that mod code can be compiled against members the game keeps private.
///
/// The copy is used only at compile time. The assembly that ships keeps its original
/// visibility: making fields public there would change which fields the engine
/// serializes, and making methods public could change reflection lookups.
/// </summary>
public static class Publicizer
{
    public static int Publicize(string inputPath, string outputPath, IEnumerable<string> searchDirs)
    {
        var resolver = new DefaultAssemblyResolver();
        resolver.AddSearchDirectory(Path.GetDirectoryName(Path.GetFullPath(inputPath))!);
        foreach (var dir in searchDirs) resolver.AddSearchDirectory(dir);

        using var assembly = AssemblyDefinition.ReadAssembly(inputPath, new ReaderParameters { AssemblyResolver = resolver, InMemory = true });
        var changed = 0;
        foreach (var type in assembly.MainModule.GetTypes())
        {
            if (type.IsNested)
            {
                if (!type.IsNestedPublic) { type.IsNestedPublic = true; changed++; }
            }
            else if (!type.IsPublic)
            {
                type.IsPublic = true;
                changed++;
            }

            // An event's backing field shares the event's name; making both public is ambiguous in C#.
            var eventNames = new HashSet<string>(type.Events.Select(e => e.Name));
            foreach (var field in type.Fields)
            {
                if (field.IsPublic || eventNames.Contains(field.Name)) continue;
                field.IsPublic = true;
                changed++;
            }
            foreach (var method in type.Methods)
            {
                if (method.IsPublic) continue;
                method.IsPublic = true;
                changed++;
            }
        }

        Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(outputPath))!);
        assembly.Write(outputPath);
        return changed;
    }
}
