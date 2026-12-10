// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * The PC patcher's Steam tool against the made-up Steam ({@link FakeSteamBackend}): for
 * {@code tests/unit/test_pcsteam.py} only. It is never compiled into the tool the patcher ships,
 * so no player can reach the fake or its made-up licences.
 *
 * <pre>
 * download --dest FOLDER [--cut-after N] [--delay-ms N] [--owned none|ID,ID...] [--no-dlc-depot]
 * </pre>
 *
 * The account name picks the fake's scenario (see {@link FakeSteamBackend}). The made-up depot
 * gets the two files a game copy is recognised by ({@code Info.plist} and
 * {@code globalgamemanagers}), so the patcher's own check can run over it.
 */
public final class PcSteamFake {
    static final String PLIST = "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
            + "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
            + "<plist version=\"1.0\"><dict><key>CFBundleShortVersionString</key><string>2.5.0</string></dict></plist>\n";

    private PcSteamFake() {
    }

    public static void main(String[] args) {
        PcSteamTool tool = PcSteamTool.start();
        DepotDownload.defaultRetryPause = 1;
        FakeSteamBackend fake = new FakeSteamBackend();
        File dest = null;
        long delay = 0;
        long manifest = 0;
        for (int i = 0; i < args.length; i++) {
            switch (args[i]) {
                case "download":
                    break;
                case "--manifest":
                    manifest = Long.parseUnsignedLong(args[++i]);
                    break;
                case "--dest":
                    dest = new File(args[++i]);
                    break;
                case "--cut-after":
                    fake.cutAfter = Integer.parseInt(args[++i]);
                    break;
                case "--delay-ms":
                    delay = Long.parseLong(args[++i]);
                    break;
                case "--no-dlc-depot":
                    fake.dlcDepot = false;
                    break;
                case "--owned":
                    String list = args[++i];
                    List<Integer> ids = new ArrayList<>();
                    for (String id : list.equals("none") ? new String[0] : list.split(",")) {
                        ids.add(Integer.parseInt(id));
                    }
                    fake.ownedDlc = new int[ids.size()];
                    for (int k = 0; k < ids.size(); k++) {
                        fake.ownedDlc[k] = ids.get(k);
                    }
                    break;
                default:
                    tool.error("failed", "unknown argument " + args[i]);
                    System.exit(2);
            }
        }
        System.exit(tool.download(new WithGameFiles(fake, delay, manifest), dest, manifest));
    }

    /** The fake, with the files a game copy is recognised by added to its depot, and slow chunks if asked. */
    private static final class WithGameFiles implements SteamBackend {
        private final FakeSteamBackend fake;
        private final long delay;
        private final long wanted;

        WithGameFiles(FakeSteamBackend fake, long delay, long wanted) {
            this.fake = fake;
            this.delay = delay;
            this.wanted = wanted;
        }

        @Override
        public List<DepotDownload.Entry> manifest(DepotInfo depot) throws IOException, Refused {
            if (wanted != 0 && depot.dlcAppId == 0 && depot.manifestId != wanted) {
                throw new IOException("the made-up Steam was asked for manifest " + depot.manifestId + ", not " + wanted);
            }
            List<DepotDownload.Entry> entries = new ArrayList<>(fake.manifest(depot));
            if (depot.dlcAppId == 0) {
                String base = "KingdomTwoCrowns.app/Contents/";
                entries.add(file(base + "Info.plist", PLIST.getBytes(StandardCharsets.UTF_8)));
                byte[] managers = FakeSteamBackend.content(7, 7, 100_000);
                entries.add(file(base + "Resources/Data/globalgamemanagers", managers));
            }
            return entries;
        }

        private static DepotDownload.Entry file(String path, byte[] data) {
            List<DepotDownload.Chunk> chunks = new ArrayList<>();
            chunks.add(new DepotDownload.Chunk(DepotDownload.sha1(data), 0, data.length, data));
            return new DepotDownload.Entry(path, DepotDownload.Entry.FILE, data.length, DepotDownload.sha1(data), false,
                    null, chunks);
        }

        @Override
        public DepotDownload.ChunkSource chunks(DepotInfo depot) {
            final DepotDownload.ChunkSource made = fake.chunks(depot);
            return (entry, chunk) -> {
                if (delay > 0) {
                    try {
                        Thread.sleep(delay);
                    } catch (InterruptedException stop) {
                        Thread.currentThread().interrupt();
                    }
                }
                if (chunk.handle instanceof byte[]) {
                    return ((byte[]) chunk.handle).clone();
                }
                return made.fetch(entry, chunk);
            };
        }

        @Override
        public void connect() throws IOException {
            fake.connect();
        }

        @Override
        public Step begin(String account, char[] password) throws IOException, Refused {
            return fake.begin(account, password);
        }

        @Override
        public Step code(String code) throws IOException, Refused {
            return fake.code(code);
        }

        @Override
        public Step await(long millis) throws IOException, Refused {
            return fake.await(millis);
        }

        @Override
        public void abandon() {
            fake.abandon();
        }

        @Override
        public void resume(String account, String refreshToken) throws IOException, Refused {
            fake.resume(account, refreshToken);
        }

        @Override
        public void anonymous() {
            fake.anonymous();
        }

        @Override
        public Ownership ownership(int appId, int[] dlc) throws IOException {
            return fake.ownership(appId, dlc);
        }

        @Override
        public DepotInfo depot(int appId, int depotId, String branch) {
            return fake.depot(appId, depotId, branch);
        }

        @Override
        public void close() {
            fake.close();
        }
    }
}
