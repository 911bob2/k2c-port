// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// A few lines of JSON writing for the direct path's status (automation net_path). No reflection,
// no Unity. Numbers in invariant form.

using System.Globalization;
using System.Text;

namespace K2C.Mod.Net.Direct
{
    internal static class Json
    {
        public static void Field(StringBuilder json, string name, long value, bool first = false)
        {
            Name(json, name, first);
            json.Append(value.ToString(CultureInfo.InvariantCulture));
        }

        public static void Field(StringBuilder json, string name, bool value, bool first = false)
        {
            Name(json, name, first);
            json.Append(value ? "true" : "false");
        }

        public static void Field(StringBuilder json, string name, string value, bool first = false)
        {
            Name(json, name, first);
            Quote(json, value ?? "");
        }

        private static void Name(StringBuilder json, string name, bool first)
        {
            if (!first) json.Append(',');
            Quote(json, name);
            json.Append(':');
        }

        public static void Quote(StringBuilder json, string value)
        {
            json.Append('"');
            foreach (var c in value)
            {
                switch (c)
                {
                    case '"': json.Append("\\\""); break;
                    case '\\': json.Append("\\\\"); break;
                    case '\n': json.Append("\\n"); break;
                    case '\r': json.Append("\\r"); break;
                    case '\t': json.Append("\\t"); break;
                    default:
                        if (c < 0x20) json.Append("\\u").Append(((int)c).ToString("x4", CultureInfo.InvariantCulture));
                        else json.Append(c);
                        break;
                }
            }
            json.Append('"');
        }
    }
}
