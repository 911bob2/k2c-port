// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Arrays;
import java.util.Collection;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Which stages of a run must run, and which can be left as an earlier run left them.
 *
 * <p>Every stage has a <em>fingerprint</em>: a hash of its definition, of the values of the inputs
 * it reads ({@link StageDef#inputs}) and of the fingerprints of the stages it needs. When a stage
 * ends well its fingerprint is recorded ({@link StageRecord}). A later run leaves a stage out when
 * <ul>
 *     <li>its results outlive a run (it declares {@link StageDef#outputs}),</li>
 *     <li>its fingerprint is the one recorded,</li>
 *     <li>its outputs are all still there, and</li>
 *     <li>none of the stages it needs runs in this run.</li>
 * </ul>
 * Everything else runs, and so does every stage after it that needs it. A newer patch bundle
 * changes the fingerprint of the stages that read the patch and of everything that needs them;
 * the game copy, Unity's parts and the tools are then not touched.
 *
 * <p>No Android classes: the rule is tested on the PC ({@code StagePlanTest}).
 */
final class StagePlan {
    /**
     * The inputs a stage can read, besides the stages it needs.
     * <ul>
     *     <li>{@code game}: the game copy (where it comes from, the manifest it must match, which copy is on the device)</li>
     *     <li>{@code patch}: the patch (a downloaded bundle's version and hash, else the one inside the app)</li>
     *     <li>{@code tools}: the tool bundle's id and the app's version</li>
     *     <li>{@code abi}: the ABI the game is built for</li>
     *     <li>{@code options}: the player's choices that change what is built (target, server, generics, DLC)</li>
     *     <li>{@code device}: this device (for the measurement of its speed)</li>
     * </ul>
     */
    static final List<String> INPUTS = Collections.unmodifiableList(Arrays.asList("game", "patch", "tools", "abi", "options", "device"));

    /** Something that says whether a stage's outputs are all on the device. */
    interface Outputs {
        boolean present(StageDef def);
    }

    private StagePlan() {
    }

    /**
     * The fingerprints of {@code stages} (in order; a stage's needs must come before it), from the
     * values of the inputs. An input without a value counts as empty.
     */
    static LinkedHashMap<String, String> fingerprints(Collection<StageDef> stages, Map<String, String> inputs) {
        LinkedHashMap<String, String> out = new LinkedHashMap<>();
        for (StageDef def : stages) {
            StringBuilder text = new StringBuilder();
            text.append("stage ").append(def.id).append('\n');
            text.append("command ").append(def.command).append('\n');
            text.append("outputs ").append(def.outputs).append('\n');
            for (String input : def.inputs) {
                String value = inputs.get(input);
                text.append("input ").append(input).append('=').append(value == null ? "" : value).append('\n');
            }
            for (String need : def.needs) {
                String print = out.get(need);
                text.append("need ").append(need).append('=').append(print == null ? "-" : print).append('\n');
            }
            out.put(def.id, sha256(text.toString()));
        }
        return out;
    }

    /**
     * The ids of the stages of a run ({@code stages}, in order) that need not run: see the class
     * comment. {@code recorded}: the fingerprints of the stages that last ended well.
     */
    static Set<String> skippable(Collection<StageDef> stages, Map<String, String> fingerprints, Map<String, String> recorded,
                                 Outputs outputs) {
        Set<String> running = new HashSet<>();
        Set<String> skip = new LinkedHashSet<>();
        for (StageDef def : stages) {
            boolean run = def.outputs == null;
            String print = fingerprints.get(def.id);
            run = run || print == null || !print.equals(recorded.get(def.id));
            for (String need : def.needs) {
                run = run || running.contains(need);
            }
            run = run || !outputs.present(def);
            if (run) {
                running.add(def.id);
            } else {
                skip.add(def.id);
            }
        }
        return skip;
    }

    /**
     * The stages that read the results of {@code id}, directly or through others. When a stage
     * starts, their records are forgotten with its own: until it has ended well, nothing built on
     * it may be taken as current.
     */
    static Set<String> dependents(Collection<StageDef> all, String id) {
        Set<String> out = new LinkedHashSet<>();
        Set<String> reached = new HashSet<>(Collections.singleton(id));
        for (StageDef def : all) {
            for (String need : def.needs) {
                if (reached.contains(need)) {
                    reached.add(def.id);
                    out.add(def.id);
                    break;
                }
            }
        }
        return out;
    }

    static String sha256(String text) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder();
            for (byte b : digest) {
                hex.append(String.format(java.util.Locale.ROOT, "%02x", b));
            }
            return hex.toString();
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }
}
