// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

/**
 * Desktop test driver for {@link SaveArchive} (tests/integration/test_saves_java.py):
 *
 *   write &lt;Release folder&gt; &lt;archive&gt;     pack a folder the way the Android app does
 *   install &lt;archive&gt; &lt;Release folder&gt;   check an archive and install it the way the app does
 *                                        (read through a stream, as from the document picker)
 *   judge &lt;folder&gt;                       for every *.k2csave in the folder: can it be read?
 *   files &lt;folder&gt; &lt;save name&gt;           for every file in the folder: is it a valid save file
 *                                        under that name?
 *
 * write and install print "OK name name ..." or "REFUSED reason" (exit code 3); judge and files
 * print one line per file, "name OK" or "name REFUSED reason".
 */
public final class SaveArchiveCheck {
    public static void main(String[] args) throws Exception {
        try {
            if (args.length == 3 && args[0].equals("write")) {
                List<String> names;
                try (OutputStream out = new FileOutputStream(args[2])) {
                    names = SaveArchive.write(SaveArchive.collect(new File(args[1])), out, "android", "2.5.0", "0.0.0");
                }
                System.out.println("OK " + String.join(" ", names));
            } else if (args.length == 3 && args[0].equals("install")) {
                File target = new File(args[2]).getAbsoluteFile();
                Map<String, byte[]> files;
                try (InputStream in = new FileInputStream(args[1])) {
                    files = SaveArchive.read(in, new File(target.getParentFile(), "scratch"));
                }
                File backup = SaveArchive.install(files, target);
                System.out.println("OK " + String.join(" ", files.keySet()));
                System.out.println("BACKUP " + (backup == null ? "-" : backup.getName()));
            } else if (args.length == 2 && args[0].equals("judge")) {
                File[] listed = new File(args[1]).listFiles();
                Arrays.sort(listed);
                for (File file : listed) {
                    if (!file.getName().endsWith(SaveArchive.EXTENSION)) continue;
                    try {
                        SaveArchive.read(file);
                        System.out.println(file.getName() + " OK");
                    } catch (SaveArchive.SaveException refused) {
                        System.out.println(file.getName() + " REFUSED " + refused.getMessage());
                    }
                }
            } else if (args.length == 3 && args[0].equals("files")) {
                File[] listed = new File(args[1]).listFiles();
                Arrays.sort(listed);
                for (File file : listed) {
                    try {
                        SaveArchive.checkFile(args[2], Files.readAllBytes(file.toPath()));
                        System.out.println(file.getName() + " OK");
                    } catch (SaveArchive.SaveException refused) {
                        System.out.println(file.getName() + " REFUSED " + refused.getMessage());
                    }
                }
            } else {
                System.err.println("usage: write <Release folder> <archive> | install <archive> <Release folder>"
                        + " | judge <folder> | files <folder> <save name>");
                System.exit(2);
            }
        } catch (SaveArchive.SaveException refused) {
            System.out.println("REFUSED " + refused.getMessage());
            System.exit(3);
        }
    }
}
