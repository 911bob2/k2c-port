// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.IOException;
import java.util.Map;

/**
 * Linking the device to an account with a link code (docs/port/cloud-saves.md, "Linking"): the code
 * the player got with "Link a phone" on the site's account page goes to POST /devices/link with the device's
 * name; the device token that comes back is stored through {@link TokenStore}. No Android
 * types (desktop JVM tests).
 */
final class CloudLink {
    static final String LINKED = "linked";
    static final String BAD_CODE = "bad_code";          // not 8 characters of the code alphabet
    static final String INVALID_CODE = "invalid_code";  // wrong, used, expired or cancelled
    static final String THROTTLED = "throttled";
    static final String NO_ACCOUNTS = "no_accounts";    // the server answers, but has no accounts (a relay only)
    static final String OFFLINE = "offline";
    static final String NO_RELAY = "no_relay";
    static final String BAD_RELAY = "bad_relay";
    static final String INSECURE = "insecure";          // plain http to a server other than 127.0.0.1
    static final String WRONG_HOST = "wrong_host";      // 421: the server answers only to its public name
    static final String BUSY = "busy";
    static final String ERROR = "error";

    /** The join-code alphabet (services/relay/PROTOCOL.md); link codes use it too. */
    static final String ALPHABET = "23456789ACDEFHJKMNPQRTVWXY";
    static final int LENGTH = 8;

    static final class Result {
        final String result;
        final String account;

        Result(String result, String account) {
            this.result = result;
            this.account = account;
        }
    }

    private CloudLink() {
    }

    /** The server's reading of a typed code: upper case, no spaces, tabs or dashes, B S Z G as 8 5 2 6. */
    static String normalize(String typed) {
        StringBuilder out = new StringBuilder();
        for (int i = 0; typed != null && i < typed.length(); i++) {
            char c = typed.charAt(i);
            if (c == ' ' || c == '\t' || c == '-') continue;
            c = Character.toUpperCase(c);
            switch (c) {
                case 'B': c = '8'; break;
                case 'S': c = '5'; break;
                case 'Z': c = '2'; break;
                case 'G': c = '6'; break;
                default: break;
            }
            out.append(c);
        }
        return out.toString();
    }

    static boolean isLinkCode(String normalized) {
        if (normalized == null || normalized.length() != LENGTH) return false;
        for (int i = 0; i < normalized.length(); i++) {
            if (ALPHABET.indexOf(normalized.charAt(i)) < 0) return false;
        }
        return true;
    }

    static Result link(TokenStore store, String typed, String relayUrl, String deviceName, int connectMs, int readMs) {
        String code = normalize(typed);
        if (!isLinkCode(code)) return new Result(BAD_CODE, "");
        String base;
        try {
            base = CloudApi.baseFromRelay(relayUrl);
        } catch (CloudApi.BadAddress bad) {
            return new Result(bad.getMessage(), "");
        }
        CloudApi api = new CloudApi(base);
        api.connectTimeoutMs = connectMs;
        api.readTimeoutMs = readMs;
        CloudApi.Reply reply;
        try {
            reply = api.link(code.substring(0, 4) + "-" + code.substring(4), deviceName);
        } catch (IOException offline) {
            return new Result(OFFLINE, "");
        }
        switch (reply.status) {
            case 200: {
                Map<?, ?> body = reply.json();
                Object token = body != null ? body.get("token") : null;
                Object account = body != null ? body.get("account") : null;
                Object device = body != null ? body.get("device") : null;
                if (!(token instanceof String) || !(account instanceof String)) return new Result(ERROR, "");
                long id = 0L;
                String name = deviceName;
                if (device instanceof Map) {
                    Object deviceId = ((Map<?, ?>) device).get("id");
                    Object deviceLabel = ((Map<?, ?>) device).get("name");
                    if (deviceId instanceof Long) id = (Long) deviceId;
                    if (deviceLabel instanceof String) name = (String) deviceLabel;
                }
                try {
                    store.save((String) token, (String) account, base, id, name);
                } catch (IOException cannotKeep) {
                    return new Result(ERROR, "");
                }
                return new Result(LINKED, (String) account);
            }
            case 404:
                return new Result("invalid_code".equals(reply.error()) ? INVALID_CODE : NO_ACCOUNTS, "");
            case 405:
                return new Result(NO_ACCOUNTS, "");
            case 421:
                return new Result(WRONG_HOST, "");
            case 429:
                return new Result(THROTTLED, "");
            case 503:
                return new Result(BUSY, "");
            default:
                return new Result(ERROR + " " + reply.status, "");
        }
    }
}
