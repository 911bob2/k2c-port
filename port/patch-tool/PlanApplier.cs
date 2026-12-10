// SPDX-License-Identifier: AGPL-3.0-or-later
using Mono.Cecil;
using Mono.Cecil.Cil;

namespace K2C.Patcher;

/// <summary>
/// Applies a patch plan to a set of assemblies.
///
/// Hook conventions (hooks are public static methods in the mod assembly):
///   prefix   bool Hook([T self,] original parameters..., [out TResult result])
///            Returning true skips the original method (and returns `result` for non-void methods).
///   replace  TResult Hook([T self,] original parameters...)
///            The original body is replaced by a call to the hook.
///   redirect_call
///            Every call site of the target method is rewritten to call the hook, which takes
///            the same arguments (preceded by the instance for instance methods) and returns
///            the same type. "within" limits the rewrite to call sites inside one type and the
///            types nested in it (for example the state machines of its async methods).
/// </summary>
public sealed class PlanApplier
{
    private readonly Plan _plan;
    private readonly string _inputDir;
    private readonly string _outputDir;
    private readonly List<string> _searchDirs;
    private readonly Dictionary<string, AssemblyDefinition> _loaded = new(StringComparer.OrdinalIgnoreCase);
    private readonly HashSet<string> _dirty = new(StringComparer.OrdinalIgnoreCase);
    private readonly DefaultAssemblyResolver _resolver = new();
    private AssemblyDefinition? _mod;

    public List<string> Log { get; } = new();

    public PlanApplier(Plan plan, string inputDir, string outputDir, IEnumerable<string> extraSearchDirs)
    {
        _plan = plan;
        _inputDir = Canonical(inputDir);
        _outputDir = Canonical(outputDir);
        _searchDirs = new List<string> { _inputDir };
        _searchDirs.AddRange(extraSearchDirs.Select(Path.GetFullPath));
        foreach (var dir in _searchDirs) _resolver.AddSearchDirectory(dir);
    }

    /// <summary>
    /// A folder's full path with links (symbolic links, junctions) followed and without a trailing
    /// separator, so two spellings of one folder compare equal.
    /// </summary>
    internal static string Canonical(string path)
    {
        var full = Path.TrimEndingDirectorySeparator(Path.GetFullPath(path));
        try
        {
            var target = new DirectoryInfo(full).ResolveLinkTarget(returnFinalTarget: true);
            if (target != null) full = Path.TrimEndingDirectorySeparator(target.FullName);
        }
        catch (IOException)
        {
            // Not a link, or not there yet: the plain full path stands.
        }
        return full;
    }

    public int Apply()
    {
        if (string.Equals(_inputDir, _outputDir, StringComparison.OrdinalIgnoreCase))
            throw new PatchException("output directory must differ from the input directory; the user's files are never modified in place");
        Directory.CreateDirectory(_outputDir);

        var applied = 0;
        foreach (var patch in _plan.Patches)
        {
            var count = patch.Op switch
            {
                "prefix" => ApplyPrefix(patch),
                "replace" => ApplyReplace(patch),
                "redirect_call" => ApplyRedirect(patch),
                "field_not_serialized" => ApplyFieldNotSerialized(patch),
                _ => throw new PatchException($"unknown op '{patch.Op}'"),
            };
            if (count == 0)
            {
                if (!patch.Optional) throw new PatchException($"patch matched nothing: {patch.Describe()}");
                Log.Add($"skipped (no match, optional): {patch.Describe()}");
            }
            else
            {
                Log.Add($"applied x{count}: {patch.Describe()}");
                applied += count;
            }
        }

        foreach (var name in _dirty)
        {
            var target = Path.Combine(_outputDir, name);
            _loaded[name].Write(target);
            Log.Add($"wrote {name}");
        }
        foreach (var assembly in _loaded.Values) assembly.Dispose();
        _mod?.Dispose();
        return applied;
    }

    private AssemblyDefinition Load(string fileName)
    {
        if (_loaded.TryGetValue(fileName, out var cached)) return cached;
        var path = _searchDirs.Select(dir => Path.Combine(dir, fileName)).FirstOrDefault(File.Exists)
                   ?? throw new PatchException($"assembly '{fileName}' not found in {string.Join(", ", _searchDirs)}");
        var assembly = AssemblyDefinition.ReadAssembly(path, new ReaderParameters { AssemblyResolver = _resolver, InMemory = true });
        _loaded[fileName] = assembly;
        return assembly;
    }

    private AssemblyDefinition Mod => _mod ??= ReadMod();

    private AssemblyDefinition ReadMod()
    {
        var path = _searchDirs.Select(dir => Path.Combine(dir, _plan.ModAssembly)).FirstOrDefault(File.Exists)
                   ?? throw new PatchException($"mod assembly '{_plan.ModAssembly}' not found in {string.Join(", ", _searchDirs)}");
        return AssemblyDefinition.ReadAssembly(path, new ReaderParameters { AssemblyResolver = _resolver, InMemory = true });
    }

    private IEnumerable<string> TargetAssemblies(Patch patch)
    {
        if (patch.Assembly != "*") return new[] { patch.Assembly };
        return Directory.GetFiles(_inputDir, "*.dll").Select(Path.GetFileName)!
            .Where(name => !string.Equals(name, _plan.ModAssembly, StringComparison.OrdinalIgnoreCase))!;
    }

    private static TypeDefinition FindType(AssemblyDefinition assembly, string fullName)
    {
        foreach (var type in assembly.MainModule.GetTypes())
            if (type.FullName == fullName) return type;
        throw new PatchException($"type '{fullName}' not found in {assembly.Name.Name}");
    }

    private static List<MethodDefinition> FindMethods(TypeDefinition type, Patch patch)
    {
        var methods = type.Methods.Where(m => m.Name == patch.Method).ToList();
        if (patch.Params != null)
            methods = methods.Where(m => m.Parameters.Select(p => p.ParameterType.FullName).SequenceEqual(patch.Params)).ToList();
        if (methods.Count > 1)
            throw new PatchException($"'{type.FullName}::{patch.Method}' is ambiguous ({methods.Count} overloads); add 'params'");
        return methods;
    }

    private MethodDefinition FindHook(string? spec)
    {
        if (string.IsNullOrEmpty(spec) || !spec.Contains("::"))
            throw new PatchException($"hook must be 'Namespace.Type::Method', got '{spec}'");
        var parts = spec.Split("::", 2);
        var type = FindType(Mod, parts[0]);
        var hooks = type.Methods.Where(m => m.Name == parts[1]).ToList();
        if (hooks.Count != 1)
            throw new PatchException($"hook '{spec}' must exist exactly once in {_plan.ModAssembly} (found {hooks.Count})");
        if (!hooks[0].IsStatic || !hooks[0].IsPublic || !hooks[0].DeclaringType.IsPublic)
            throw new PatchException($"hook '{spec}' must be a public static method of a public type");
        return hooks[0];
    }

    /// <summary>The parameter types a hook must accept for a given original method (instance first).</summary>
    private static List<string> ExpectedHookParameters(MethodDefinition original)
    {
        var expected = new List<string>();
        if (!original.IsStatic)
        {
            if (original.DeclaringType.IsValueType)
                throw new PatchException($"'{original.FullName}': instance methods of value types are not supported");
            expected.Add(original.DeclaringType.FullName);
        }
        expected.AddRange(original.Parameters.Select(p => p.ParameterType.FullName));
        return expected;
    }

    private static void CheckSignature(MethodDefinition hook, List<string> expectedParams, string expectedReturn, string role)
    {
        var actual = hook.Parameters.Select(p => p.ParameterType.FullName).ToList();
        // A hook may declare the instance as System.Object when the game type is not accessible to it.
        var matches = actual.Count == expectedParams.Count &&
                      actual.Zip(expectedParams).All(pair => pair.First == pair.Second || pair.First == "System.Object");
        if (!matches || hook.ReturnType.FullName != expectedReturn)
            throw new PatchException(
                $"{role} hook '{hook.FullName}' has the wrong signature; expected {expectedReturn} ({string.Join(", ", expectedParams)})");
    }

    private int ApplyPrefix(Patch patch)
    {
        var assembly = Load(patch.Assembly);
        var type = FindType(assembly, patch.Type ?? throw new PatchException("prefix needs 'type'"));
        var methods = FindMethods(type, patch);
        if (methods.Count == 0) return 0;
        var method = methods[0];
        if (!method.HasBody) throw new PatchException($"'{method.FullName}' has no body");
        var hook = FindHook(patch.Hook);

        var returnsValue = method.ReturnType.FullName != "System.Void";
        var expected = ExpectedHookParameters(method);
        if (returnsValue) expected.Add(method.ReturnType.FullName + "&");
        CheckSignature(hook, expected, "System.Boolean", "prefix");

        var module = assembly.MainModule;
        var body = method.Body;
        var il = body.GetILProcessor();
        var first = body.Instructions[0];
        VariableDefinition? result = null;
        if (returnsValue)
        {
            result = new VariableDefinition(method.ReturnType);
            body.Variables.Add(result);
            body.InitLocals = true;
        }

        var emitted = new List<Instruction>();
        var argumentCount = method.Parameters.Count + (method.IsStatic ? 0 : 1);
        for (var i = 0; i < argumentCount; i++) emitted.Add(il.Create(OpCodes.Ldarg, ArgumentAt(method, i)));
        if (result != null) emitted.Add(il.Create(OpCodes.Ldloca, result));
        emitted.Add(il.Create(OpCodes.Call, module.ImportReference(hook)));
        emitted.Add(il.Create(OpCodes.Brfalse, first));
        if (result != null) emitted.Add(il.Create(OpCodes.Ldloc, result));
        emitted.Add(il.Create(OpCodes.Ret));
        foreach (var instruction in emitted) il.InsertBefore(first, instruction);

        _dirty.Add(patch.Assembly);
        return 1;
    }

    private int ApplyReplace(Patch patch)
    {
        var assembly = Load(patch.Assembly);
        var type = FindType(assembly, patch.Type ?? throw new PatchException("replace needs 'type'"));
        var methods = FindMethods(type, patch);
        if (methods.Count == 0) return 0;
        var method = methods[0];
        if (!method.HasBody) throw new PatchException($"'{method.FullName}' has no body");
        var hook = FindHook(patch.Hook);
        CheckSignature(hook, ExpectedHookParameters(method), method.ReturnType.FullName, "replace");

        var body = method.Body;
        body.Instructions.Clear();
        body.ExceptionHandlers.Clear();
        body.Variables.Clear();
        var il = body.GetILProcessor();
        var argumentCount = method.Parameters.Count + (method.IsStatic ? 0 : 1);
        for (var i = 0; i < argumentCount; i++) il.Append(il.Create(OpCodes.Ldarg, ArgumentAt(method, i)));
        il.Append(il.Create(OpCodes.Call, assembly.MainModule.ImportReference(hook)));
        il.Append(il.Create(OpCodes.Ret));

        _dirty.Add(patch.Assembly);
        return 1;
    }

    private int ApplyRedirect(Patch patch)
    {
        var target = patch.Target ?? throw new PatchException("redirect_call needs 'target'");
        if (!target.Contains("::")) throw new PatchException($"target must be 'Namespace.Type::Method', got '{target}'");
        var parts = target.Split("::", 2);
        var hook = FindHook(patch.Hook);
        var total = 0;

        foreach (var name in TargetAssemblies(patch))
        {
            var assembly = Load(name);
            var module = assembly.MainModule;
            MethodReference? imported = null;
            var count = 0;
            foreach (var type in module.GetTypes().Where(t => IsWithin(t, patch.Within)))
            foreach (var method in type.Methods.Where(m => m.HasBody))
            foreach (var instruction in method.Body.Instructions)
            {
                if (instruction.OpCode != OpCodes.Call && instruction.OpCode != OpCodes.Callvirt) continue;
                if (instruction.Operand is not MethodReference called) continue;
                if (called.Name != parts[1] || called.DeclaringType.FullName != parts[0]) continue;
                // 'params' picks one overload of the target; without it every overload must fit the hook.
                if (patch.Params != null &&
                    !called.Parameters.Select(p => p.ParameterType.FullName).SequenceEqual(patch.Params)) continue;

                var expected = new List<string>();
                if (called.HasThis) expected.Add(called.DeclaringType.FullName);
                expected.AddRange(called.Parameters.Select(p => p.ParameterType.FullName));
                CheckSignature(hook, expected, called.ReturnType.FullName, "redirect_call");

                imported ??= module.ImportReference(hook);
                instruction.OpCode = OpCodes.Call;
                instruction.Operand = imported;
                count++;
            }
            if (count > 0)
            {
                _dirty.Add(name);
                total += count;
            }
        }
        return total;
    }

    /// <summary>True when <paramref name="type"/> is the type named by 'within', or nested in it (at any depth).</summary>
    private static bool IsWithin(TypeDefinition type, string? within)
    {
        if (within == null) return true;
        return type.FullName == within || type.FullName.StartsWith(within + "/", StringComparison.Ordinal);
    }

    private int ApplyFieldNotSerialized(Patch patch)
    {
        var assembly = Load(patch.Assembly);
        var type = FindType(assembly, patch.Type ?? throw new PatchException("field_not_serialized needs 'type'"));
        var field = type.Fields.FirstOrDefault(f => f.Name == patch.Field);
        if (field == null) return 0;
        field.IsNotSerialized = true;
        // Unity serializes private fields carrying [SerializeField]; drop the attribute as well.
        foreach (var attribute in field.CustomAttributes.Where(a => a.AttributeType.FullName == "UnityEngine.SerializeField").ToList())
            field.CustomAttributes.Remove(attribute);
        _dirty.Add(patch.Assembly);
        return 1;
    }

    private static ParameterDefinition ArgumentAt(MethodDefinition method, int index)
    {
        if (method.IsStatic) return method.Parameters[index];
        return index == 0 ? method.Body.ThisParameter : method.Parameters[index - 1];
    }
}
