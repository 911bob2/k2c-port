// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The version of a game copy, for the messages about a copy that is not the one this patcher
 * builds: the constant {@code BuildInfo.version} in the game's {@code Assembly-CSharp.dll}, else
 * {@code CFBundleShortVersionString} of the app's {@code Info.plist} (which the game's builds do
 * not keep up to date). The same rule as {@code k2c/gameversion.py}, line for line: the assembly's
 * metadata tables (ECMA-335, II.22 and II.24) are walked far enough to find the field and its value.
 *
 * <p>No Android classes: the tests run it on the PC.
 */
final class GameVersion {
    static final String MANAGED = "KingdomTwoCrowns.app/Contents/Resources/Data/Managed/";
    static final String ASSEMBLY = "Assembly-CSharp.dll";
    static final String PLIST = "KingdomTwoCrowns.app/Contents/Info.plist";
    static final String TYPE = "BuildInfo";
    static final String FIELD = "version";
    /** An assembly larger than this is not read (the game's is a few MB). */
    static final long MAX_BYTES = 256L << 20;

    private static final int MODULE = 0, TYPE_REF = 1, TYPE_DEF = 2, FIELD_PTR = 3, FIELD_TABLE = 4, METHOD_PTR = 5,
            METHOD_DEF = 6, PARAM_PTR = 7, PARAM = 8, INTERFACE_IMPL = 9, MEMBER_REF = 10, CONSTANT = 11;
    private static final int MODULE_REF = 0x1A, TYPE_SPEC = 0x1B, PROPERTY = 0x17, ASSEMBLY_REF = 0x23;
    private static final int ELEMENT_TYPE_STRING = 0x0E;

    /** The file is not a .NET assembly this reader understands. */
    static final class NotAnAssembly extends IllegalArgumentException {
        NotAnAssembly(String message) {
            super(message);
        }
    }

    private GameVersion() {
    }

    /** The version of the copy in {@code depot} (the folder that holds KingdomTwoCrowns.app), or null. */
    static String of(File depot) {
        String version = fromAssembly(new File(depot, MANAGED + ASSEMBLY));
        return version != null ? version : fromPlist(new File(depot, PLIST));
    }

    /** The version constant of an assembly file, or null. */
    static String fromAssembly(File assembly) {
        if (!assembly.isFile() || assembly.length() > MAX_BYTES) {
            return null;
        }
        try {
            String value = constantString(read(assembly), TYPE, FIELD);
            return value == null || value.trim().isEmpty() ? null : value.trim();
        } catch (IOException | IllegalArgumentException unreadable) {
            return null;
        }
    }

    private static final Pattern PLIST_VERSION =
            Pattern.compile("<key>\\s*CFBundleShortVersionString\\s*</key>\\s*<string>\\s*([^<]*?)\\s*</string>");

    /** {@code CFBundleShortVersionString} of an XML Info.plist, or null (a binary plist counts as unknown). */
    static String fromPlist(File plist) {
        if (!plist.isFile() || plist.length() > (1 << 20)) {
            return null;
        }
        try {
            Matcher found = PLIST_VERSION.matcher(new String(read(plist), StandardCharsets.UTF_8));
            return found.find() && !found.group(1).isEmpty() ? found.group(1) : null;
        } catch (IOException unreadable) {
            return null;
        }
    }

    private static byte[] read(File file) throws IOException {
        byte[] data = new byte[(int) file.length()];
        try (InputStream in = new FileInputStream(file)) {
            int at = 0;
            while (at < data.length) {
                int count = in.read(data, at, data.length - at);
                if (count < 0) {
                    throw new IOException("the file got shorter while it was read");
                }
                at += count;
            }
        }
        return data;
    }

    /**
     * The value of the string constant {@code typeName.fieldName} of an assembly, or null if it has
     * no such constant. Throws {@link NotAnAssembly} for anything else.
     */
    static String constantString(byte[] assembly, String typeName, String fieldName) {
        try {
            return new Reader(assembly).constant(typeName, fieldName);
        } catch (IndexOutOfBoundsException damaged) {
            throw new NotAnAssembly("damaged metadata: " + damaged.getMessage());
        }
    }

    private static final class Reader {
        private final byte[] data;
        private final int[] rows = new int[64];
        private final int[] start = new int[CONSTANT + 1];
        private final int[][] layout = new int[CONSTANT + 1][];

        Reader(byte[] data) {
            this.data = data;
        }

        private int u8(int at) {
            if (at < 0 || at >= data.length) {
                throw new IndexOutOfBoundsException("offset " + at);
            }
            return data[at] & 0xFF;
        }

        private int u16(int at) {
            return u8(at) | (u8(at + 1) << 8);
        }

        /** An unsigned 32-bit value; the ones read here are offsets and counts, far below 2^31 in a real file. */
        private int u32(int at) {
            long value = (long) u8(at) | ((long) u8(at + 1) << 8) | ((long) u8(at + 2) << 16) | ((long) u8(at + 3) << 24);
            if (value > Integer.MAX_VALUE) {
                throw new NotAnAssembly("a value too large for this file");
            }
            return (int) value;
        }

        private long u64(int at) {
            long low = (long) u8(at) | ((long) u8(at + 1) << 8) | ((long) u8(at + 2) << 16) | ((long) u8(at + 3) << 24);
            long high = (long) u8(at + 4) | ((long) u8(at + 5) << 8) | ((long) u8(at + 6) << 16) | ((long) u8(at + 7) << 24);
            return low | (high << 32);
        }

        private int zero(int from) {
            for (int at = from; at < data.length; at++) {
                if (data[at] == 0) {
                    return at;
                }
            }
            throw new IndexOutOfBoundsException("no end of a name");
        }

        /** Offset of the metadata root in the file. */
        private int metadata() {
            if (data.length < 2 || data[0] != 'M' || data[1] != 'Z') {
                throw new NotAnAssembly("no MZ header");
            }
            int pe = u32(0x3C);
            if (u8(pe) != 'P' || u8(pe + 1) != 'E' || u8(pe + 2) != 0 || u8(pe + 3) != 0) {
                throw new NotAnAssembly("no PE header");
            }
            int sections = u16(pe + 6);
            int optionalSize = u16(pe + 20);
            int optional = pe + 24;
            int magic = u16(optional);
            int directories;
            if (magic == 0x10B) {
                directories = optional + 96;
            } else if (magic == 0x20B) {
                directories = optional + 112;
            } else {
                throw new NotAnAssembly("unknown optional header");
            }
            int table = optional + optionalSize;
            int[][] ranges = new int[sections][];
            for (int index = 0; index < sections; index++) {
                int row = table + 40 * index;
                ranges[index] = new int[] {u32(row + 12), Math.max(u32(row + 8), u32(row + 16)), u32(row + 20)};
            }
            int cliRva = u32(directories + 8 * 14);
            if (cliRva == 0) {
                throw new NotAnAssembly("no CLI header");
            }
            int cli = offset(ranges, cliRva);
            return offset(ranges, u32(cli + 8));
        }

        private static int offset(int[][] ranges, int rva) {
            for (int[] range : ranges) {
                if (range[0] <= rva && rva < range[0] + range[1]) {
                    return range[2] + rva - range[0];
                }
            }
            throw new NotAnAssembly("an address outside every section");
        }

        private Map<String, Integer> streams(int root) {
            if (u32(root) != 0x424A5342) {
                throw new NotAnAssembly("no metadata signature");
            }
            int at = root + 16 + u32(root + 12);
            int count = u16(at + 2);
            at += 4;
            Map<String, Integer> out = new HashMap<>();
            for (int i = 0; i < count; i++) {
                int offset = u32(at);
                int end = zero(at + 8);
                out.put(new String(data, at + 8, end - (at + 8), StandardCharsets.US_ASCII), root + offset);
                at = (end + 4) & ~3;            // the name is padded with zeros to four bytes
            }
            return out;
        }

        private String heapString(int heap, int index) {
            int from = heap + index;
            return new String(data, from, zero(from) - from, StandardCharsets.UTF_8);
        }

        private String blobUtf16(int heap, int index) {
            int at = heap + index;
            int first = u8(at);
            int length;
            if (first < 0x80) {
                length = first;
                at += 1;
            } else if ((first & 0xC0) == 0x80) {
                length = ((first & 0x3F) << 8) | u8(at + 1);
                at += 2;
            } else {
                length = ((first & 0x1F) << 24) | (u8(at + 1) << 16) | (u8(at + 2) << 8) | u8(at + 3);
                at += 4;
            }
            if (length < 0 || at + length > data.length) {
                throw new IndexOutOfBoundsException("a blob past the end");
            }
            return new String(data, at, length, StandardCharsets.UTF_16LE);
        }

        private int index(int table) {
            return rows[table] >= (1 << 16) ? 4 : 2;
        }

        private int coded(int bits, int... among) {
            int most = 0;
            for (int table : among) {
                most = Math.max(most, rows[table]);
            }
            return most >= (1 << (16 - bits)) ? 4 : 2;
        }

        private int width(int table) {
            int sum = 0;
            for (int column : layout[table]) {
                sum += column;
            }
            return sum;
        }

        /** Row numbers start at 1, as the indexes in the tables do. */
        private int cell(int table, int row, int column) {
            int where = start[table] + (row - 1) * width(table);
            for (int i = 0; i < column; i++) {
                where += layout[table][i];
            }
            return layout[table][column] == 4 ? u32(where) : u16(where);
        }

        String constant(String typeName, String fieldName) {
            Map<String, Integer> streams = streams(metadata());
            Integer tables = streams.containsKey("#~") ? streams.get("#~") : streams.get("#-");
            Integer strings = streams.get("#Strings");
            Integer blobs = streams.get("#Blob");
            if (tables == null || strings == null || blobs == null) {
                throw new NotAnAssembly("a metadata stream is missing");
            }
            int at = tables;
            int heapSizes = u8(at + 6);
            long valid = u64(at + 8);
            at += 24;
            for (int number = 0; number < 64; number++) {
                if (((valid >>> number) & 1) != 0) {
                    rows[number] = u32(at);
                    at += 4;
                }
            }
            int wideString = (heapSizes & 1) != 0 ? 4 : 2;
            int wideGuid = (heapSizes & 2) != 0 ? 4 : 2;
            int wideBlob = (heapSizes & 4) != 0 ? 4 : 2;
            int typeDefOrRef = coded(2, TYPE_DEF, TYPE_REF, TYPE_SPEC);
            int hasConstant = coded(2, FIELD_TABLE, PARAM, PROPERTY);
            // The columns of the tables up to Constant, as widths; a table that is absent has no rows.
            layout[MODULE] = new int[] {2, wideString, wideGuid, wideGuid, wideGuid};
            layout[TYPE_REF] = new int[] {coded(2, MODULE, MODULE_REF, ASSEMBLY_REF, TYPE_REF), wideString, wideString};
            layout[TYPE_DEF] = new int[] {4, wideString, wideString, typeDefOrRef, index(FIELD_TABLE), index(METHOD_DEF)};
            layout[FIELD_PTR] = new int[] {index(FIELD_TABLE)};
            layout[FIELD_TABLE] = new int[] {2, wideString, wideBlob};
            layout[METHOD_PTR] = new int[] {index(METHOD_DEF)};
            layout[METHOD_DEF] = new int[] {4, 2, 2, wideString, wideBlob, index(PARAM)};
            layout[PARAM_PTR] = new int[] {index(PARAM)};
            layout[PARAM] = new int[] {2, 2, wideString};
            layout[INTERFACE_IMPL] = new int[] {index(TYPE_DEF), typeDefOrRef};
            layout[MEMBER_REF] = new int[] {coded(3, TYPE_DEF, TYPE_REF, MODULE_REF, METHOD_DEF, TYPE_SPEC), wideString, wideBlob};
            layout[CONSTANT] = new int[] {2, hasConstant, wideBlob};
            for (int number = 0; number <= CONSTANT; number++) {
                start[number] = at;
                at += rows[number] * width(number);
            }
            if (rows[FIELD_PTR] != 0) {
                throw new NotAnAssembly("an unoptimised assembly (field pointers)");
            }
            for (int row = 1; row <= rows[TYPE_DEF]; row++) {
                if (!heapString(strings, cell(TYPE_DEF, row, 1)).equals(typeName)) {
                    continue;
                }
                int first = cell(TYPE_DEF, row, 4);
                int after = row < rows[TYPE_DEF] ? cell(TYPE_DEF, row + 1, 4) : rows[FIELD_TABLE] + 1;
                for (int field = first; field < after; field++) {
                    if (!heapString(strings, cell(FIELD_TABLE, field, 1)).equals(fieldName)) {
                        continue;
                    }
                    int parent = field << 2;            // HasConstant: tag 0 is Field
                    for (int constant = 1; constant <= rows[CONSTANT]; constant++) {
                        if (cell(CONSTANT, constant, 1) == parent && (cell(CONSTANT, constant, 0) & 0xFF) == ELEMENT_TYPE_STRING) {
                            return blobUtf16(blobs, cell(CONSTANT, constant, 2));
                        }
                    }
                }
            }
            return null;
        }
    }
}
