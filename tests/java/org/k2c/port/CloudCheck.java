// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.GeneralSecurityException;
import java.security.SecureRandom;

import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * Drives the app's optional cloud saves (CloudLink, TokenStore, CloudSync, CloudApi;
 * docs/port/cloud-saves.md) on a desktop JVM for tests/integration/test_cloud_java.py. The Android Keystore is not there; a
 * stand-in sealer keeps an AES-GCM key in a file beside the cloud folder and seals in the same
 * format as KeystoreSealer (version byte, 12-byte nonce, ciphertext and tag, the same
 * associated data).
 *
 *   link DIR RELAY CODE NAME          redeem a link code; prints {"result", "account"}
 *   token DIR                         prints "TOKEN <the stored token>" or "TOKEN none" (tests only)
 *   host ADDRESS                      the server field's reading of an address: "HOST <host>"
 *   sync DIR RELEASE start|background a full sync (start: may install); prints the outcome
 *   saved DIR RELEASE                 the upload after the game saved
 *   resolve DIR RELEASE cloud|keep    the player's choice in a conflict
 *   describe DIR RELEASE              the two lines the screens show
 *   conflict DIR RELEASE              a sync, and the conflict text the player would read
 *   summary RELEASE                   the K2C-Save-Summary JSON of a save folder
 *
 * Timeouts: -Dk2c.connect=ms, -Dk2c.read=ms. Exit code 0, or 2 on bad usage.
 */
public final class CloudCheck {
    private CloudCheck() {
    }

    /** The Keystore stand-in: a 256-bit key in a file. */
    static final class FileKeySealer implements TokenStore.Sealer {
        private static final byte[] PURPOSE = "k2c device token v1".getBytes(StandardCharsets.UTF_8);
        private final File keyFile;

        FileKeySealer(File keyFile) {
            this.keyFile = keyFile;
        }

        private SecretKeySpec key(boolean create) throws IOException, GeneralSecurityException {
            if (!keyFile.isFile()) {
                if (!create) throw new GeneralSecurityException("no key");
                byte[] fresh = new byte[32];
                new SecureRandom().nextBytes(fresh);
                Files.write(keyFile.toPath(), fresh);
            }
            return new SecretKeySpec(Files.readAllBytes(keyFile.toPath()), "AES");
        }

        @Override
        public byte[] seal(byte[] plain) throws GeneralSecurityException, IOException {
            byte[] nonce = new byte[12];
            new SecureRandom().nextBytes(nonce);
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, key(true), new GCMParameterSpec(128, nonce));
            cipher.updateAAD(PURPOSE);
            byte[] sealed = cipher.doFinal(plain);
            byte[] out = new byte[1 + 12 + sealed.length];
            out[0] = 1;
            System.arraycopy(nonce, 0, out, 1, 12);
            System.arraycopy(sealed, 0, out, 13, sealed.length);
            return out;
        }

        @Override
        public byte[] open(byte[] sealed) throws GeneralSecurityException, IOException {
            if (sealed.length < 29 || sealed[0] != 1) throw new GeneralSecurityException("not a sealed token");
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key(false), new GCMParameterSpec(128, sealed, 1, 12));
            cipher.updateAAD(PURPOSE);
            return cipher.doFinal(sealed, 13, sealed.length - 13);
        }

        @Override
        public void forget() {
            keyFile.delete();
        }
    }

    static TokenStore store(File dir) {
        return new TokenStore(dir, new FileKeySealer(new File(dir.getAbsoluteFile().getParentFile(), dir.getName() + ".stand-in-keystore")));
    }

    static CloudSync sync(File dir, File release) {
        CloudSync sync = new CloudSync(dir, store(dir), new CloudSync.Folder(release, new File(dir, "scratch"), "2.4.7", "0.1.0-test"));
        sync.connectTimeoutMs = Integer.getInteger("k2c.connect", 4000);
        sync.readTimeoutMs = Integer.getInteger("k2c.read", 8000);
        sync.localStamp = new File(release, SaveArchive.GLOBAL_NAME);
        return sync;
    }

    static String outcome(CloudSync.Outcome outcome, long millis) {
        return "{\"result\": " + MiniJson.quote(outcome.result) + ", \"cloud\": " + outcome.cloud + ", \"base\": " + outcome.base
                + ", \"message\": " + MiniJson.quote(outcome.message == null ? "" : outcome.message)
                + ", \"local_summary\": " + (outcome.localSummary == null ? "null" : outcome.localSummary)
                + ", \"ms\": " + millis + "}";
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 1) {
            System.out.println("usage: see the class comment");
            System.exit(2);
        }
        long started = System.currentTimeMillis();
        String command = args[0];
        switch (command) {
            case "link": {
                CloudLink.Result result = CloudLink.link(store(new File(args[1])), args[3], args[2], args[4],
                        Integer.getInteger("k2c.connect", 4000), Integer.getInteger("k2c.read", 8000));
                System.out.println("{\"result\": " + MiniJson.quote(result.result) + ", \"account\": " + MiniJson.quote(result.account) + "}");
                return;
            }
            case "token": {
                TokenStore.Link link = store(new File(args[1])).load();
                System.out.println("TOKEN " + (link != null ? link.token : "none"));
                return;
            }
            case "host": {
                System.out.println("HOST " + CloudApi.hostOf(args[1]));
                return;
            }
            case "base": {
                try {
                    System.out.println("BASE " + CloudApi.baseFromRelay(args[1]));
                } catch (CloudApi.BadAddress bad) {
                    System.out.println("REFUSED " + bad.getMessage());
                }
                return;
            }
            case "sync": {
                boolean start = "start".equals(args[3]);
                CloudSync.Outcome outcome = sync(new File(args[1]), new File(args[2])).sync(start ? new CloudSync.StartGate() : null);
                System.out.println(outcome(outcome, System.currentTimeMillis() - started));
                return;
            }
            case "saved": {
                CloudSync.Outcome outcome = sync(new File(args[1]), new File(args[2])).uploadIfChanged();
                System.out.println(outcome(outcome, System.currentTimeMillis() - started));
                return;
            }
            case "resolve": {
                CloudSync.Choice choice = "cloud".equals(args[3]) ? CloudSync.Choice.USE_CLOUD : CloudSync.Choice.KEEP_LOCAL;
                CloudSync.Outcome outcome = sync(new File(args[1]), new File(args[2])).resolve(choice, new CloudSync.StartGate());
                System.out.println(outcome(outcome, System.currentTimeMillis() - started));
                return;
            }
            case "describe": {
                String[] lines = sync(new File(args[1]), new File(args[2])).describe();
                System.out.println("LINK " + lines[0]);
                System.out.println("SYNC " + lines[1]);
                return;
            }
            case "conflict": {
                CloudSync.Outcome outcome = sync(new File(args[1]), new File(args[2])).sync(null);
                System.out.println(outcome(outcome, System.currentTimeMillis() - started));
                System.out.println("TEXT " + MiniJson.quote(CloudSync.describeConflict(outcome, System.currentTimeMillis())));
                return;
            }
            case "decide": {
                // The rule alone, every combination: cloud (none, = base, other), local, base, dirty.
                Long[] clouds = {null, 5L, 7L};
                Long[] bases = {null, 5L};
                for (Long cloud : clouds) {
                    for (Long base : bases) {
                        for (int local = 0; local < 2; local++) {
                            for (int dirty = 0; dirty < 2; dirty++) {
                                if (dirty == 1 && local == 0) continue;
                                System.out.println("DECIDE cloud=" + cloud + " base=" + base + " local=" + (local == 1)
                                        + " dirty=" + (dirty == 1) + " -> "
                                        + CloudSync.decide(cloud, local == 1, base, dirty == 1));
                            }
                        }
                    }
                }
                return;
            }
            case "summary": {
                CloudSync.Folder folder = new CloudSync.Folder(new File(args[1]), new File(args[1], "../scratch"), "", "");
                System.out.println("SUMMARY " + SaveSummary.json(folder.read()));
                System.out.println("HEADER " + SaveSummary.header(folder.read()));
                return;
            }
            default:
                System.out.println("unknown command " + command);
                System.exit(2);
        }
    }
}
