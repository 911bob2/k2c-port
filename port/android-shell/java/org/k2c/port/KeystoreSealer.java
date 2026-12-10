// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyStore;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/**
 * Seals the device token with an AES-256-GCM key in the Android Keystore. The key is made on
 * the device, inside the Keystore (in secure hardware where the phone has it), and is not
 * exportable: the app can ask the Keystore to encrypt and decrypt with it, but no process,
 * not even the app, can read the key. A copy of the app's files is therefore useless on
 * another device. A sealed token is: a version byte, the 12-byte nonce, the ciphertext with
 * its tag. The associated data names the purpose, so a blob sealed for something else does
 * not open as a token.
 */
final class KeystoreSealer implements TokenStore.Sealer {
    static final String ALIAS = "k2c-device-token";
    private static final String STORE = "AndroidKeyStore";
    private static final String CIPHER = "AES/GCM/NoPadding";
    private static final byte VERSION = 1;
    private static final byte[] PURPOSE = "k2c device token v1".getBytes(StandardCharsets.UTF_8);

    private static SecretKey key(boolean create) throws GeneralSecurityException, IOException {
        KeyStore store = KeyStore.getInstance(STORE);
        store.load(null);
        if (store.containsAlias(ALIAS)) return (SecretKey) store.getKey(ALIAS, null);
        if (!create) throw new GeneralSecurityException("no key");
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE);
        generator.init(new KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .setRandomizedEncryptionRequired(true)
                .build());
        return generator.generateKey();
    }

    @Override
    public byte[] seal(byte[] plain) throws GeneralSecurityException, IOException {
        Cipher cipher = Cipher.getInstance(CIPHER);
        cipher.init(Cipher.ENCRYPT_MODE, key(true));
        cipher.updateAAD(PURPOSE);
        byte[] nonce = cipher.getIV();
        byte[] sealed = cipher.doFinal(plain);
        if (nonce == null || nonce.length != 12) throw new GeneralSecurityException("unexpected nonce");
        byte[] out = new byte[1 + nonce.length + sealed.length];
        out[0] = VERSION;
        System.arraycopy(nonce, 0, out, 1, nonce.length);
        System.arraycopy(sealed, 0, out, 1 + nonce.length, sealed.length);
        return out;
    }

    @Override
    public byte[] open(byte[] sealed) throws GeneralSecurityException, IOException {
        if (sealed.length < 1 + 12 + 16 || sealed[0] != VERSION) throw new GeneralSecurityException("not a sealed token");
        Cipher cipher = Cipher.getInstance(CIPHER);
        cipher.init(Cipher.DECRYPT_MODE, key(false), new GCMParameterSpec(128, sealed, 1, 12));
        cipher.updateAAD(PURPOSE);
        return cipher.doFinal(sealed, 13, sealed.length - 13);
    }

    @Override
    public void forget() {
        try {
            KeyStore store = KeyStore.getInstance(STORE);
            store.load(null);
            if (store.containsAlias(ALIAS)) store.deleteEntry(ALIAS);
        } catch (GeneralSecurityException | IOException ignored) {
            // the key is gone or unreachable; the sealed file is deleted anyway
        }
    }
}
