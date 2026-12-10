// SPDX-License-Identifier: AGPL-3.0-or-later
using System.Text;
using Mono.Cecil;
using Mono.Cecil.Cil;

namespace K2C.PhonePatch;

/// <summary>
/// A text listing of an assembly: references, types, members, method code and attributes, in a
/// fixed order and without what differs between two writers of the same code (module version id,
/// heap layout, debug data). Two assemblies with the same listing hold the same program.
/// </summary>
public static class AssemblyDump
{
    public static string Dump(string path)
    {
        using var assembly = AssemblyDefinition.ReadAssembly(path, new ReaderParameters { InMemory = true });
        var text = new StringBuilder();
        var module = assembly.MainModule;
        text.Append("assembly ").Append(assembly.Name.FullName).Append('\n');
        text.Append("runtime ").Append(module.RuntimeVersion).Append(" kind ").Append(module.Kind)
            .Append(" attributes ").Append(module.Attributes).Append('\n');
        foreach (var reference in module.AssemblyReferences.OrderBy(r => r.FullName, StringComparer.Ordinal))
            text.Append("reference ").Append(reference.FullName).Append('\n');
        foreach (var reference in module.ModuleReferences.OrderBy(r => r.Name, StringComparer.Ordinal))
            text.Append("native ").Append(reference.Name).Append('\n');
        Attributes(text, "", assembly.CustomAttributes);
        Attributes(text, "module ", module.CustomAttributes);
        foreach (var resource in module.Resources.OrderBy(r => r.Name, StringComparer.Ordinal))
            text.Append("resource ").Append(resource.Name).Append(' ').Append(resource.ResourceType).Append('\n');

        foreach (var type in module.GetTypes().OrderBy(t => t.FullName, StringComparer.Ordinal))
        {
            text.Append("\ntype ").Append(type.FullName).Append(" : ").Append(type.BaseType?.FullName ?? "-")
                .Append(" [").Append(type.Attributes).Append("]\n");
            foreach (var item in type.Interfaces.OrderBy(i => i.InterfaceType.FullName, StringComparer.Ordinal))
                text.Append("  implements ").Append(item.InterfaceType.FullName).Append('\n');
            foreach (var parameter in type.GenericParameters)
                text.Append("  generic ").Append(parameter.FullName).Append(" [").Append(parameter.Attributes).Append("] ")
                    .Append(string.Join(",", parameter.Constraints.Select(c => c.ConstraintType.FullName))).Append('\n');
            if (type.PackingSize >= 0 || type.ClassSize >= 0)
                text.Append("  layout ").Append(type.PackingSize).Append(' ').Append(type.ClassSize).Append('\n');
            Attributes(text, "  ", type.CustomAttributes);
            foreach (var field in type.Fields.OrderBy(f => f.FullName, StringComparer.Ordinal))
            {
                text.Append("  field ").Append(field.FullName).Append(" [").Append(field.Attributes).Append(']');
                if (field.HasConstant) text.Append(" = ").Append(Value(field.Constant));
                if (field.InitialValue is { Length: > 0 } initial) text.Append(" data ").Append(Convert.ToHexString(initial));
                if (field.Offset >= 0) text.Append(" at ").Append(field.Offset);
                text.Append('\n');
                Attributes(text, "    ", field.CustomAttributes);
            }
            foreach (var property in type.Properties.OrderBy(p => p.FullName, StringComparer.Ordinal))
            {
                text.Append("  property ").Append(property.FullName).Append(" get ").Append(property.GetMethod?.FullName ?? "-")
                    .Append(" set ").Append(property.SetMethod?.FullName ?? "-").Append('\n');
                Attributes(text, "    ", property.CustomAttributes);
            }
            foreach (var item in type.Events.OrderBy(e => e.FullName, StringComparer.Ordinal))
            {
                text.Append("  event ").Append(item.FullName).Append('\n');
                Attributes(text, "    ", item.CustomAttributes);
            }
            foreach (var method in type.Methods.OrderBy(m => m.FullName, StringComparer.Ordinal))
                Method(text, method);
        }
        return text.ToString();
    }

    private static void Method(StringBuilder text, MethodDefinition method)
    {
        text.Append("  method ").Append(method.FullName).Append(" [").Append(method.Attributes).Append("] [")
            .Append(method.ImplAttributes).Append("]\n");
        Attributes(text, "    ", method.CustomAttributes);
        Attributes(text, "    return ", method.MethodReturnType.CustomAttributes);
        foreach (var parameter in method.Parameters)
        {
            text.Append("    parameter ").Append(parameter.Index).Append(' ').Append(parameter.Name).Append(" [")
                .Append(parameter.Attributes).Append(']');
            if (parameter.HasConstant) text.Append(" = ").Append(Value(parameter.Constant));
            text.Append('\n');
            Attributes(text, "      ", parameter.CustomAttributes);
        }
        foreach (var parameter in method.GenericParameters)
            text.Append("    generic ").Append(parameter.FullName).Append(" [").Append(parameter.Attributes).Append("] ")
                .Append(string.Join(",", parameter.Constraints.Select(c => c.ConstraintType.FullName))).Append('\n');
        foreach (var overridden in method.Overrides)
            text.Append("    overrides ").Append(overridden.FullName).Append('\n');
        if (method.HasPInvokeInfo)
            text.Append("    pinvoke ").Append(method.PInvokeInfo.Module.Name).Append(' ').Append(method.PInvokeInfo.EntryPoint)
                .Append(" [").Append(method.PInvokeInfo.Attributes).Append("]\n");
        if (!method.HasBody) return;

        var body = method.Body;
        var index = new Dictionary<Instruction, int>();
        for (var i = 0; i < body.Instructions.Count; i++) index[body.Instructions[i]] = i;
        string Label(Instruction? instruction) => instruction == null ? "end" : "L" + index[instruction];

        text.Append("    stack ").Append(body.MaxStackSize).Append(" init ").Append(body.InitLocals).Append('\n');
        foreach (var local in body.Variables)
            text.Append("    local ").Append(local.Index).Append(' ').Append(local.VariableType.FullName)
                .Append(local.IsPinned ? " pinned" : "").Append('\n');
        for (var i = 0; i < body.Instructions.Count; i++)
        {
            var instruction = body.Instructions[i];
            text.Append("    L").Append(i).Append(' ').Append(instruction.OpCode.Name);
            switch (instruction.Operand)
            {
                case null: break;
                case Instruction target: text.Append(' ').Append(Label(target)); break;
                case Instruction[] targets: text.Append(' ').Append(string.Join(",", targets.Select(Label))); break;
                case VariableDefinition variable: text.Append(" local").Append(variable.Index); break;
                case ParameterDefinition parameter: text.Append(" arg").Append(parameter.Index); break;
                case MemberReference member: text.Append(' ').Append(member.FullName); break;
                case CallSite site: text.Append(' ').Append(site.FullName); break;
                default: text.Append(' ').Append(Value(instruction.Operand)); break;
            }
            text.Append('\n');
        }
        foreach (var handler in body.ExceptionHandlers)
            text.Append("    handler ").Append(handler.HandlerType).Append(" try ").Append(Label(handler.TryStart)).Append('-')
                .Append(Label(handler.TryEnd)).Append(" handler ").Append(Label(handler.HandlerStart)).Append('-')
                .Append(Label(handler.HandlerEnd)).Append(" filter ").Append(Label(handler.FilterStart))
                .Append(" catch ").Append(handler.CatchType?.FullName ?? "-").Append('\n');
    }

    private static void Attributes(StringBuilder text, string indent, IEnumerable<CustomAttribute> attributes)
    {
        var lines = new List<string>();
        foreach (var attribute in attributes)
        {
            var line = new StringBuilder();
            line.Append(indent).Append("attribute ").Append(attribute.Constructor.FullName).Append(" (")
                .Append(string.Join(", ", attribute.ConstructorArguments.Select(Argument))).Append(')');
            foreach (var named in attribute.Fields.Concat(attribute.Properties).OrderBy(n => n.Name, StringComparer.Ordinal))
                line.Append(' ').Append(named.Name).Append('=').Append(Argument(named.Argument));
            lines.Add(line.ToString());
        }
        lines.Sort(StringComparer.Ordinal);
        foreach (var line in lines) text.Append(line).Append('\n');
    }

    private static string Argument(CustomAttributeArgument argument) => argument.Value switch
    {
        CustomAttributeArgument boxed => Argument(boxed),
        CustomAttributeArgument[] items => "[" + string.Join(", ", items.Select(Argument)) + "]",
        _ => argument.Type.FullName + ":" + Value(argument.Value),
    };

    private static string Value(object? value) => value switch
    {
        null => "null",
        string text => "\"" + text.Replace("\\", "\\\\").Replace("\n", "\\n").Replace("\r", "\\r").Replace("\"", "\\\"") + "\"",
        IFormattable number => number.ToString(null, System.Globalization.CultureInfo.InvariantCulture),
        MemberReference member => member.FullName,
        byte[] bytes => Convert.ToHexString(bytes),
        _ => value.ToString() ?? "",
    };
}
