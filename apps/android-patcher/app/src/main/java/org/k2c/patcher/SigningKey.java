// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;
import android.util.Base64;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.Key;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.PrivateKey;
import java.security.SecureRandom;
import java.security.Signature;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Enumeration;
import java.util.Locale;
import java.util.TimeZone;

/**
 * The key the patcher signs its APKs with. It is made on the device at the first run and stays
 * in the app's private storage. Android only installs an update over an app signed with the same
 * key, so losing this key means uninstalling the game (and its saves) to update it: the key can
 * be exported to a password-protected file and imported on another device or after a reinstall.
 *
 * <p>Format: a PKCS#12 store with one entry, an RSA 2048 key and a self-signed certificate. The
 * store in private storage is locked with a random password kept beside it (the app's private
 * folder is the protection); an exported file is locked with the password the player chooses.
 */
final class SigningKey {
    static final String ALIAS = "k2c";
    private static final int VALID_YEARS = 30;

    private SigningKey() {
    }

    private static File folder(Context context) {
        return new File(context.getFilesDir(), "keys");
    }

    private static File store(Context context) {
        return new File(folder(context), "signing.p12");
    }

    private static File secret(Context context) {
        return new File(folder(context), "signing.pass");
    }

    /** The PKCS#12 file, for the build stage that signs the APK. */
    static File storeFile(Context context) {
        return store(context);
    }

    /** The file's password, for the signing stage's environment (never for a command line or a log). */
    static synchronized String passwordForTool(Context context) throws IOException {
        return new String(password(context));
    }

    static synchronized boolean exists(Context context) {
        return store(context).isFile() && secret(context).isFile();
    }

    /** Make the key if there is none. Returns true when a new key was made. */
    static synchronized boolean ensure(Context context) throws GeneralSecurityException, IOException {
        if (exists(context)) {
            return false;
        }
        if (store(context).exists() || secret(context).exists()) {
            throw new IOException("the signing key in " + folder(context) + " is incomplete; import your exported key");
        }
        KeyPairGenerator generator = KeyPairGenerator.getInstance("RSA");
        generator.initialize(2048, new SecureRandom());
        KeyPair pair = generator.generateKeyPair();
        Certificate certificate = selfSigned(pair, "K2C patcher, key made on this device");
        byte[] random = new byte[24];
        new SecureRandom().nextBytes(random);
        char[] password = Base64.encodeToString(random, Base64.NO_WRAP | Base64.URL_SAFE).toCharArray();
        write(context, pair.getPrivate(), certificate, password);
        return true;
    }

    private static void write(Context context, Key key, Certificate certificate, char[] password)
            throws GeneralSecurityException, IOException {
        File dir = folder(context);
        if (!dir.isDirectory() && !dir.mkdirs()) {
            throw new IOException("cannot create " + dir);
        }
        KeyStore keys = KeyStore.getInstance("PKCS12");
        keys.load(null, null);
        keys.setKeyEntry(ALIAS, key, password, new Certificate[] {certificate});
        File freshStore = new File(dir, "signing.p12.new");
        File freshSecret = new File(dir, "signing.pass.new");
        try (FileOutputStream out = new FileOutputStream(freshStore)) {
            keys.store(out, password);
            out.getFD().sync();
        }
        try (FileOutputStream out = new FileOutputStream(freshSecret)) {
            out.write(new String(password).getBytes(StandardCharsets.US_ASCII));
            out.getFD().sync();
        }
        if (!freshSecret.renameTo(secret(context)) || !freshStore.renameTo(store(context))) {
            throw new IOException("cannot store the signing key in " + dir);
        }
    }

    private static char[] password(Context context) throws IOException {
        try (InputStream in = new FileInputStream(secret(context))) {
            byte[] bytes = new byte[256];
            int count = Math.max(0, in.read(bytes));
            return new String(bytes, 0, count, StandardCharsets.US_ASCII).trim().toCharArray();
        }
    }

    private static KeyStore open(Context context) throws GeneralSecurityException, IOException {
        KeyStore keys = KeyStore.getInstance("PKCS12");
        try (InputStream in = new FileInputStream(store(context))) {
            keys.load(in, password(context));
        }
        return keys;
    }

    /** The certificate's SHA-256, as Android shows it for an installed app, or "" without a key. */
    static synchronized String fingerprint(Context context) {
        if (!exists(context)) {
            return "";
        }
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(open(context).getCertificate(ALIAS).getEncoded());
            StringBuilder text = new StringBuilder();
            for (int i = 0; i < digest.length; i++) {
                text.append(String.format(Locale.ROOT, i == 0 ? "%02X" : ":%02X", digest[i] & 0xff));
            }
            return text.toString();
        } catch (GeneralSecurityException | IOException broken) {
            return "";
        }
    }

    /** Write the key to {@code out} as a PKCS#12 file locked with {@code password}. */
    static synchronized void exportTo(Context context, OutputStream out, char[] password)
            throws GeneralSecurityException, IOException {
        KeyStore keys = open(context);
        Key key = keys.getKey(ALIAS, password(context));
        KeyStore copy = KeyStore.getInstance("PKCS12");
        copy.load(null, null);
        copy.setKeyEntry(ALIAS, key, password, keys.getCertificateChain(ALIAS));
        copy.store(out, password);
    }

    /** Replace the key with the one in an exported file. The old key is gone afterwards. */
    static synchronized void importFrom(Context context, InputStream in, char[] password)
            throws GeneralSecurityException, IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        byte[] buffer = new byte[8192];
        int count;
        while ((count = in.read(buffer)) > 0) {
            bytes.write(buffer, 0, count);
            if (bytes.size() > 1 << 20) {
                throw new IOException("this is not a signing key file (too large)");
            }
        }
        KeyStore keys = KeyStore.getInstance("PKCS12");
        keys.load(new ByteArrayInputStream(bytes.toByteArray()), password);
        String found = null;
        for (Enumeration<String> names = keys.aliases(); names.hasMoreElements(); ) {
            String name = names.nextElement();
            if (keys.isKeyEntry(name)) {
                found = name;
                break;
            }
        }
        if (found == null) {
            throw new IOException("the file holds no signing key");
        }
        Key key = keys.getKey(found, password);
        Certificate[] chain = keys.getCertificateChain(found);
        if (!(key instanceof PrivateKey) || chain == null || chain.length == 0) {
            throw new IOException("the file holds no usable signing key");
        }
        char[] own = exists(context) ? password(context) : freshPassword();
        write(context, key, chain[0], own);
    }

    private static char[] freshPassword() {
        byte[] random = new byte[24];
        new SecureRandom().nextBytes(random);
        return Base64.encodeToString(random, Base64.NO_WRAP | Base64.URL_SAFE).toCharArray();
    }

    // ---- a self-signed X.509 certificate, written by hand: the platform has no public builder ----

    private static Certificate selfSigned(KeyPair pair, String commonName) throws GeneralSecurityException {
        byte[] algorithm = sequence(oid(0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x0b), new byte[] {0x05, 0x00});
        byte[] name = sequence(tagged(0x31, sequence(oid(0x55, 0x04, 0x03),
                tagged(0x0c, commonName.getBytes(StandardCharsets.UTF_8)))));
        Date from = new Date(System.currentTimeMillis() - 24L * 3600 * 1000);
        Date until = new Date(from.getTime() + VALID_YEARS * 365L * 24 * 3600 * 1000);
        byte[] serial = new byte[8];
        new SecureRandom().nextBytes(serial);
        byte[] body = sequence(
                tagged(0xa0, new byte[] {0x02, 0x01, 0x02}),                       // version 3
                tagged(0x02, new BigInteger(1, serial).toByteArray()),
                algorithm, name, sequence(time(from), time(until)), name,
                pair.getPublic().getEncoded());
        Signature signer = Signature.getInstance("SHA256withRSA");
        signer.initSign(pair.getPrivate());
        signer.update(body);
        byte[] signature = signer.sign();
        byte[] bits = new byte[signature.length + 1];                                // no unused bits
        System.arraycopy(signature, 0, bits, 1, signature.length);
        byte[] certificate = sequence(body, algorithm, tagged(0x03, bits));
        return CertificateFactory.getInstance("X.509").generateCertificate(new ByteArrayInputStream(certificate));
    }

    private static byte[] time(Date date) {
        SimpleDateFormat year = new SimpleDateFormat("yyyy", Locale.ROOT);
        year.setTimeZone(TimeZone.getTimeZone("UTC"));
        boolean general = Integer.parseInt(year.format(date)) >= 2050;                // UTCTime ends in 2049
        SimpleDateFormat format = new SimpleDateFormat(general ? "yyyyMMddHHmmss'Z'" : "yyMMddHHmmss'Z'", Locale.ROOT);
        format.setTimeZone(TimeZone.getTimeZone("UTC"));
        return tagged(general ? 0x18 : 0x17, format.format(date).getBytes(StandardCharsets.US_ASCII));
    }

    private static byte[] oid(int... bytes) {
        byte[] content = new byte[bytes.length];
        for (int i = 0; i < bytes.length; i++) {
            content[i] = (byte) bytes[i];
        }
        return tagged(0x06, content);
    }

    private static byte[] sequence(byte[]... parts) {
        ByteArrayOutputStream content = new ByteArrayOutputStream();
        for (byte[] part : parts) {
            content.write(part, 0, part.length);
        }
        return tagged(0x30, content.toByteArray());
    }

    private static byte[] tagged(int tag, byte[] content) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(tag);
        int length = content.length;
        if (length < 0x80) {
            out.write(length);
        } else if (length < 0x100) {
            out.write(0x81);
            out.write(length);
        } else if (length < 0x10000) {
            out.write(0x82);
            out.write(length >> 8);
            out.write(length & 0xff);
        } else {
            out.write(0x83);
            out.write(length >> 16);
            out.write((length >> 8) & 0xff);
            out.write(length & 0xff);
        }
        out.write(content, 0, content.length);
        return out.toByteArray();
    }
}
