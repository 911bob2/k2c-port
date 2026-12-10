// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import java.io.File;
import java.security.Security;

/**
 * The PC patcher's Steam tool with the real Steam (the JavaSteam library). Started by
 * {@code k2c/pcsteam.py} on the patcher's own Java runtime:
 *
 * <pre>
 * download --dest FOLDER [--manifest ID]   sign in (questions on stdin, see {@link PcSteamTool}) and
 *                          download the game: that manifest of the macOS depot, else the public one
 * probe                    connect as nobody and read the game's public facts; no account
 * </pre>
 *
 * There is no other mode and no made-up Steam in this class: the tests' fake is compiled only
 * into the tests' own copy of the tool.
 */
public final class PcSteamMain {
    private PcSteamMain() {
    }

    public static void main(String[] args) {
        PcSteamTool tool = PcSteamTool.start();
        // JavaSteam asks for Bouncy Castle by name; a desktop Java runtime does not bring it.
        Security.removeProvider("BC");
        Security.addProvider(new org.bouncycastle.jce.provider.BouncyCastleProvider());
        int code;
        if ((args.length == 3 || args.length == 5 && args[3].equals("--manifest")) && args[0].equals("download")
                && args[1].equals("--dest")) {
            JavaSteamBackend steam = new JavaSteamBackend(tool.log);
            steam.deviceName = "K2C Port patcher (PC)";
            steam.persistentSession = false;
            code = tool.download(steam, new File(args[2]), args.length == 5 ? Long.parseUnsignedLong(args[4]) : 0);
        } else if (args.length == 1 && args[0].equals("probe")) {
            code = probe(tool);
        } else {
            tool.error("failed", "usage: download --dest FOLDER [--manifest ID] | probe");
            code = 2;
        }
        System.exit(code);
    }

    /** Connect to Steam as nobody and read the game's public facts. */
    static int probe(PcSteamTool tool) {
        JavaSteamBackend steam = new JavaSteamBackend(tool.log);
        try {
            long started = System.currentTimeMillis();
            steam.connect();
            steam.anonymous();
            SteamBackend.DepotInfo info = steam.depot(SteamSignIn.APP, SteamSignIn.DEPOT, SteamSignIn.BRANCH);
            boolean manifest;
            try {
                steam.manifest(info);
                manifest = true;
            } catch (SteamBackend.Refused expected) {
                manifest = false;
            }
            StringBuilder depots = new StringBuilder();
            for (int depot : info.depots) {
                depots.append(depots.length() == 0 ? "" : ",").append(depot);
            }
            tool.send("@probe {\"ms\":" + (System.currentTimeMillis() - started) + ",\"manifest\":\""
                    + Long.toUnsignedString(info.manifestId) + "\",\"size\":" + info.size + ",\"os\":\"" + info.os
                    + "\",\"depots\":[" + depots + "],\"anonymous_got_manifest\":" + manifest + "}");
            return 0;
        } catch (Exception failed) {
            tool.error("offline", failed.getClass().getSimpleName() + ": " + failed.getMessage());
            return 1;
        } finally {
            steam.close();
        }
    }
}
