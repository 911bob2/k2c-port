// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.GeneralSecurityException;
import java.security.KeyStore;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/**
 * Keeps the Steam sign-in of this device: the account name and the token Steam handed back,
 * sealed with an AES-256-GCM key that is made inside the Android Keystore and cannot leave it
 * (the same approach as the port's own device token). The file is useless on another device and
 * to a backup. The password is never given to this class.
 *
 * <p>File: {@code files/steam/session.bin} = version byte, 12-byte nonce, ciphertext of
 * {@code account \n token}.
 */
final class TokenVault implements SteamSignIn.Vault {
    private static final String STORE = "AndroidKeyStore";
    private static final String ALIAS = "k2c-patcher-steam-session";
    private static final byte VERSION = 1;

    private final File file;

    TokenVault(Context context) {
        file = new File(new File(context.getFilesDir(), "steam"), "session.bin");
    }

    private static SecretKey key(boolean make) throws GeneralSecurityException, IOException {
        KeyStore store = KeyStore.getInstance(STORE);
        store.load(null);
        if (store.containsAlias(ALIAS)) {
            return (SecretKey) store.getKey(ALIAS, null);
        }
        if (!make) {
            return null;
        }
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE);
        generator.init(new KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build());
        return generator.generateKey();
    }

    @Override
    public synchronized void store(String account, String token) throws IOException {
        try {
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, key(true));
            byte[] sealed = cipher.doFinal((account + "\n" + token).getBytes(StandardCharsets.UTF_8));
            byte[] nonce = cipher.getIV();
            File dir = file.getParentFile();
            if (!dir.isDirectory() && !dir.mkdirs()) {
                throw new IOException("cannot create the folder for the sign-in");
            }
            File temp = new File(dir, "session.new");
            try (FileOutputStream out = new FileOutputStream(temp)) {
                out.write(VERSION);
                out.write(nonce.length);
                out.write(nonce);
                out.write(sealed);
                out.getFD().sync();
            }
            if (file.exists() && !file.delete()) {
                throw new IOException("cannot replace the kept sign-in");
            }
            if (!temp.renameTo(file)) {
                throw new IOException("cannot keep the sign-in");
            }
        } catch (GeneralSecurityException failed) {
            throw new IOException("the device's keystore could not seal the sign-in: " + failed.getClass().getSimpleName());
        }
    }

    @Override
    public synchronized String[] load() {
        if (!file.isFile()) {
            return null;
        }
        try {
            byte[] all = Files.readAllBytes(file.toPath());
            if (all.length < 2 || all[0] != VERSION || all.length < 2 + all[1]) {
                return null;
            }
            SecretKey key = key(false);
            if (key == null) {
                return null;
            }
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, all, 2, all[1]));
            String text = new String(cipher.doFinal(all, 2 + all[1], all.length - 2 - all[1]), StandardCharsets.UTF_8);
            int split = text.indexOf('\n');
            return split <= 0 ? null : new String[] {text.substring(0, split), text.substring(split + 1)};
        } catch (GeneralSecurityException | IOException | RuntimeException unreadable) {
            // A key that is gone (a keystore reset) or a damaged file ends the sign-in here.
            return null;
        }
    }

    @Override
    public synchronized void clear() {
        if (file.exists() && !file.delete()) {
            file.deleteOnExit();
        }
        try {
            KeyStore store = KeyStore.getInstance(STORE);
            store.load(null);
            if (store.containsAlias(ALIAS)) {
                store.deleteEntry(ALIAS);
            }
        } catch (GeneralSecurityException | IOException ignored) {
            // the file is gone, which is what matters
        }
    }
}
