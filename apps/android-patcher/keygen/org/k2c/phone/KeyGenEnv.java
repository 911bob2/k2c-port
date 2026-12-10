// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.phone;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.util.Locale;

/**
 * The key maker ({@link KeyGen}) started without its password on the command line: a command line
 * can be read by every process of the same user for as long as the program runs.
 *
 * <pre>
 *   KeyGenEnv new &lt;store.p12&gt;      write a new key; fails if the file exists
 *   KeyGenEnv show &lt;store.p12&gt;     print the certificate's SHA-256 fingerprint
 * </pre>
 *
 * The password is taken from the environment variable {@code K2C_KS_PASS} (the one apksigner is
 * given it in); without that variable, from the first line of standard input. It is never an
 * argument and never printed.
 */
public final class KeyGenEnv {
    static final String VARIABLE = "K2C_KS_PASS";

    private KeyGenEnv() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 2 || !(args[0].equals("new") || args[0].equals("show"))) {
            System.err.println("usage: KeyGenEnv <new|show> <store.p12>   (password: " + VARIABLE + ", or a line on standard input)");
            System.exit(2);
        }
        String secret = System.getenv(VARIABLE);
        if (secret == null || secret.isEmpty()) {
            secret = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8)).readLine();
        }
        if (secret == null || secret.isEmpty()) {
            System.err.println("KeyGenEnv: no password (set " + VARIABLE + " or write it to standard input)");
            System.exit(2);
        }
        File store = new File(args[1]);
        char[] password = secret.toCharArray();
        if (args[0].equals("new")) {
            if (store.exists()) {
                System.err.println("KeyGenEnv: " + store + " exists; a signing key is never replaced");
                System.exit(1);
            }
            KeyGen.create(store, password);
        }
        KeyStore keys = KeyStore.getInstance("PKCS12");
        try (FileInputStream in = new FileInputStream(store)) {
            keys.load(in, password);
        }
        byte[] digest = MessageDigest.getInstance("SHA-256").digest(keys.getCertificate(KeyGen.ALIAS).getEncoded());
        StringBuilder hex = new StringBuilder();
        for (byte b : digest) {
            hex.append(String.format(Locale.ROOT, "%02x", b));
        }
        System.out.println("certificate SHA-256: " + hex);
    }
}
