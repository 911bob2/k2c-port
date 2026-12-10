// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.util.Map;

/**
 * The device's link to an account: the device token from POST /devices/link and what goes with
 * it. The token is kept only sealed by a {@link Sealer} (on the phone an AES-GCM key in the
 * Android Keystore that cannot leave the device, {@code KeystoreSealer}); the account name, the
 * server and the device's id sit beside it in plain JSON because they are shown on screen.
 *
 * The folder is the app's private no-backup storage. The token is never written anywhere else:
 * not into the game's preferences, not into a save archive, not into a log line.
 */
final class TokenStore {
    static final String TOKEN_FILE = "device-token.sealed";
    static final String LINK_FILE = "link.json";
    private static final int MAX_FILE = 64 * 1024;

    /** Seals and opens the token; {@link #forget} destroys the key. */
    interface Sealer {
        byte[] seal(byte[] plain) throws GeneralSecurityException, IOException;

        byte[] open(byte[] sealed) throws GeneralSecurityException, IOException;

        void forget();
    }

    /** What the device knows about its link. {@code token} is null in {@link #info()}. */
    static final class Link {
        final String token;
        final String account;
        final String server;
        final long deviceId;
        final String deviceName;
        final long linkedAt;

        Link(String token, String account, String server, long deviceId, String deviceName, long linkedAt) {
            this.token = token;
            this.account = account;
            this.server = server;
            this.deviceId = deviceId;
            this.deviceName = deviceName;
            this.linkedAt = linkedAt;
        }
    }

    private final File dir;
    private final Sealer sealer;

    TokenStore(File dir, Sealer sealer) {
        this.dir = dir;
        this.sealer = sealer;
    }

    void save(String token, String account, String server, long deviceId, String deviceName) throws IOException {
        if (token == null || token.isEmpty()) throw new IOException("the server sent no token");
        if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("cannot create " + dir);
        byte[] sealed;
        try {
            sealed = sealer.seal(token.getBytes(StandardCharsets.UTF_8));
        } catch (GeneralSecurityException failed) {
            throw new IOException("the token cannot be stored securely on this device (" + failed.getClass().getSimpleName() + ")");
        }
        String link = "{\"account\": " + MiniJson.quote(account) + ", \"server\": " + MiniJson.quote(server)
                + ", \"device_id\": " + deviceId + ", \"device_name\": " + MiniJson.quote(deviceName)
                + ", \"linked_at\": " + System.currentTimeMillis() + "}\n";
        writeWhole(new File(dir, TOKEN_FILE), sealed);
        writeWhole(new File(dir, LINK_FILE), link.getBytes(StandardCharsets.UTF_8));
    }

    /** The link without the token (no key operation), or null when the device is not linked. */
    Link info() {
        File linkFile = new File(dir, LINK_FILE);
        if (!linkFile.isFile() || !new File(dir, TOKEN_FILE).isFile()) return null;
        try {
            Object parsed = MiniJson.parse(new String(readWhole(linkFile), StandardCharsets.UTF_8));
            if (!(parsed instanceof Map)) return null;
            Map<?, ?> link = (Map<?, ?>) parsed;
            Object account = link.get("account");
            Object server = link.get("server");
            Object id = link.get("device_id");
            Object name = link.get("device_name");
            Object at = link.get("linked_at");
            if (!(account instanceof String) || !(server instanceof String)) return null;
            return new Link(null, (String) account, (String) server, id instanceof Long ? (Long) id : 0L,
                    name instanceof String ? (String) name : "", at instanceof Long ? (Long) at : 0L);
        } catch (IOException unreadable) {
            return null;
        }
    }

    /**
     * The link with its token, or null when the device is not linked. A token that can no
     * longer be opened (the key is gone: the app's data was restored elsewhere, or the
     * Keystore was reset) ends the link here; the player links again.
     */
    Link load() {
        Link info = info();
        if (info == null) return null;
        try {
            byte[] plain = sealer.open(readWhole(new File(dir, TOKEN_FILE)));
            String token = new String(plain, StandardCharsets.UTF_8);
            if (token.isEmpty()) return null;
            return new Link(token, info.account, info.server, info.deviceId, info.deviceName, info.linkedAt);
        } catch (GeneralSecurityException | IOException | RuntimeException lost) {
            clear();
            return null;
        }
    }

    /** Forgets the link on this device: the sealed token, its key and the link file. */
    void clear() {
        new File(dir, TOKEN_FILE).delete();
        new File(dir, LINK_FILE).delete();
        try {
            sealer.forget();
        } catch (RuntimeException ignored) {
            // nothing more to forget
        }
    }

    static void writeWhole(File file, byte[] data) throws IOException {
        File temp = new File(file.getPath() + ".tmp");
        try (FileOutputStream out = new FileOutputStream(temp)) {
            out.write(data);
            out.getFD().sync();
        }
        if (!temp.renameTo(file)) {
            file.delete();
            if (!temp.renameTo(file)) throw new IOException("cannot write " + file);
        }
    }

    static byte[] readWhole(File file) throws IOException {
        if (file.length() > MAX_FILE) throw new IOException(file.getName() + " is too large");
        try (InputStream in = new FileInputStream(file)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[4096];
            int count;
            while ((count = in.read(buffer)) > 0) {
                out.write(buffer, 0, count);
                if (out.size() > MAX_FILE) throw new IOException(file.getName() + " is too large");
            }
            return out.toByteArray();
        }
    }
}
