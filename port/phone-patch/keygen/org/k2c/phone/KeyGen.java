// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.phone;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.security.Signature;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.TimeZone;

/**
 * Makes a signing key where there is no keytool: an RSA key and a self-signed certificate in a
 * PKCS#12 file, the same kind of key k2c/apk.py makes with keytool on a PC (alias "k2c",
 * RSA 2048, "CN=k2c local build", valid 30 years).
 *
 * Only java.* is used, so the same class runs on a desktop JVM and on Android's runtime. Android
 * has no public class that builds a certificate, so the certificate's bytes are written here:
 * an X.509 v3 certificate is a short fixed structure once the key is given.
 *
 * <pre>
 *   KeyGen new &lt;store.p12&gt; &lt;password&gt;     write a new key; fails if the file exists
 *   KeyGen show &lt;store.p12&gt; &lt;password&gt;    print the certificate's SHA-256 fingerprint
 * </pre>
 */
public final class KeyGen {
    static final String ALIAS = "k2c";
    static final String NAME = "k2c local build";
    static final int VALID_YEARS = 30;

    private KeyGen() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 3 || !(args[0].equals("new") || args[0].equals("show"))) {
            System.err.println("usage: KeyGen <new|show> <store.p12> <password>");
            System.exit(2);
        }
        File store = new File(args[1]);
        char[] password = args[2].toCharArray();
        if (args[0].equals("new")) {
            if (store.exists()) {
                System.err.println("KeyGen: " + store + " exists; a signing key is never replaced");
                System.exit(1);
            }
            create(store, password);
        }
        KeyStore keys = KeyStore.getInstance("PKCS12");
        try (java.io.FileInputStream in = new java.io.FileInputStream(store)) {
            keys.load(in, password);
        }
        byte[] digest = MessageDigest.getInstance("SHA-256").digest(keys.getCertificate(ALIAS).getEncoded());
        StringBuilder hex = new StringBuilder();
        for (byte b : digest) hex.append(String.format(Locale.ROOT, "%02x", b));
        System.out.println("certificate SHA-256: " + hex);
    }

    static void create(File store, char[] password) throws Exception {
        KeyPairGenerator generator = KeyPairGenerator.getInstance("RSA");
        generator.initialize(2048, new SecureRandom());
        KeyPair pair = generator.generateKeyPair();

        Date from = new Date(System.currentTimeMillis() - 24L * 3600 * 1000);
        Date until = new Date(from.getTime() + VALID_YEARS * 365L * 24 * 3600 * 1000);
        byte[] algorithm = sequence(oid(1, 2, 840, 113549, 1, 1, 11), new byte[] {0x05, 0x00});   // sha256WithRSAEncryption
        byte[] name = sequence(set(sequence(oid(2, 5, 4, 3), tagged(0x0C, NAME.getBytes(StandardCharsets.UTF_8)))));
        byte[] serial = new BigInteger(63, new SecureRandom()).add(BigInteger.ONE).toByteArray();
        byte[] body = sequence(
                tagged(0xA0, tagged(0x02, new byte[] {2})),          // version 3
                tagged(0x02, serial),
                algorithm,
                name,                                                // issuer
                sequence(time(from), time(until)),
                name,                                                // subject: self-signed
                pair.getPublic().getEncoded());                      // already a SubjectPublicKeyInfo
        Signature signer = Signature.getInstance("SHA256withRSA");
        signer.initSign(pair.getPrivate());
        signer.update(body);
        byte[] signature = signer.sign();
        byte[] bits = new byte[signature.length + 1];                // a bit string starts with its unused-bit count
        System.arraycopy(signature, 0, bits, 1, signature.length);
        byte[] encoded = sequence(body, algorithm, tagged(0x03, bits));

        Certificate certificate = CertificateFactory.getInstance("X.509")
                .generateCertificate(new ByteArrayInputStream(encoded));
        certificate.verify(pair.getPublic());

        KeyStore keys = KeyStore.getInstance("PKCS12");
        keys.load(null, null);
        keys.setKeyEntry(ALIAS, pair.getPrivate(), password, new Certificate[] {certificate});
        File part = new File(store.getPath() + ".part");
        try (OutputStream out = new FileOutputStream(part)) {
            keys.store(out, password);
        }
        if (!part.renameTo(store)) throw new java.io.IOException("could not write " + store);
    }

    // The few DER pieces a certificate needs.

    static byte[] tagged(int tag, byte[] content) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(tag);
        int length = content.length;
        if (length < 0x80) {
            out.write(length);
        } else {
            byte[] digits = BigInteger.valueOf(length).toByteArray();
            int skip = digits[0] == 0 ? 1 : 0;
            out.write(0x80 | (digits.length - skip));
            out.write(digits, skip, digits.length - skip);
        }
        out.write(content, 0, content.length);
        return out.toByteArray();
    }

    static byte[] join(byte[]... parts) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (byte[] part : parts) out.write(part, 0, part.length);
        return out.toByteArray();
    }

    static byte[] sequence(byte[]... parts) {
        return tagged(0x30, join(parts));
    }

    static byte[] set(byte[]... parts) {
        return tagged(0x31, join(parts));
    }

    static byte[] oid(int... arcs) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(arcs[0] * 40 + arcs[1]);
        for (int i = 2; i < arcs.length; i++) {
            int arc = arcs[i];
            int groups = 1;
            for (int rest = arc >>> 7; rest != 0; rest >>>= 7) groups++;
            for (int group = groups - 1; group >= 0; group--) {
                out.write(((arc >>> (7 * group)) & 0x7F) | (group > 0 ? 0x80 : 0));
            }
        }
        return tagged(0x06, out.toByteArray());
    }

    /** UTCTime up to 2049, GeneralizedTime from 2050, as X.509 asks. */
    static byte[] time(Date date) {
        SimpleDateFormat year = new SimpleDateFormat("yyyy", Locale.ROOT);
        year.setTimeZone(TimeZone.getTimeZone("UTC"));
        boolean utc = Integer.parseInt(year.format(date)) < 2050;
        SimpleDateFormat format = new SimpleDateFormat(utc ? "yyMMddHHmmss'Z'" : "yyyyMMddHHmmss'Z'", Locale.ROOT);
        format.setTimeZone(TimeZone.getTimeZone("UTC"));
        return tagged(utc ? 0x17 : 0x18, format.format(date).getBytes(StandardCharsets.US_ASCII));
    }
}
