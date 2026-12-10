// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.net.URISyntaxException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.Map;

/**
 * The site's API as the game uses it (docs/services/accounts.md, "The API"): redeeming a link code, and the cloud
 * save with its revisions. Plain HttpURLConnection, which on Android is the platform's own
 * HTTP stack with the system's trust store; no Android types, so it runs on a desktop JVM in
 * the tests.
 *
 * Every request has short timeouts, follows no redirect (a redirect would carry the token to
 * wherever it points) and sends no Origin header (the game is not a browser). The device token
 * is only ever put into the Authorization header; it is never part of a message or a log line.
 */
final class CloudApi {
    /** Largest JSON answer read. */
    static final int MAX_JSON_BYTES = 1024 * 1024;

    final String base;
    int connectTimeoutMs = 4000;
    int readTimeoutMs = 8000;
    String userAgent = "K2C-Port";

    /** One answer: its status, its body (JSON or the archive), and the headers the client reads. */
    static final class Reply {
        int status;
        byte[] data = new byte[0];
        String etag;
        String retryAfter;
        String revision;
        String sha256;

        String text() {
            return new String(data, StandardCharsets.UTF_8);
        }

        /** The body as a JSON object, or null when it is not one. */
        Map<?, ?> json() {
            try {
                Object parsed = MiniJson.parse(text());
                return parsed instanceof Map ? (Map<?, ?>) parsed : null;
            } catch (IOException | RuntimeException notJson) {
                return null;
            }
        }

        /** The API's error code ({"error": "..."}), or "" when there is none. */
        String error() {
            Map<?, ?> body = json();
            Object code = body != null ? body.get("error") : null;
            return code instanceof String ? (String) code : "";
        }

        /** The API's sentence for people ({"message": "..."}), or "". */
        String message() {
            Map<?, ?> body = json();
            Object text = body != null ? body.get("message") : null;
            return text instanceof String ? (String) text : "";
        }
    }

    /** The relay address cannot lead to an API the game may use; the message is a short reason code. */
    static final class BadAddress extends Exception {
        BadAddress(String reason) {
            super(reason);
        }
    }

    CloudApi(String base) {
        this.base = base;
    }

    /**
     * The host (and port) of a server address as typed or a relay URL, for the saves screen's
     * field and its messages; "" when there is none. A relay at the default path gives its host
     * alone, which {@link #baseFromRelay} reads back as the same server.
     */
    static String hostOf(String address) {
        if (address == null) return "";
        String text = address.trim();
        int scheme = text.indexOf("://");
        if (scheme >= 0) text = text.substring(scheme + 3);
        int slash = text.indexOf('/');
        String host = slash >= 0 ? text.substring(0, slash) : text;
        String path = slash >= 0 ? text.substring(slash) : "";
        if (host.contains("@")) return "";
        if (!(path.isEmpty() || path.equals("/") || path.equals("/v1/ws") || path.equals("/v1/ws/"))) return text;
        boolean plain = address.trim().toLowerCase(Locale.ROOT).startsWith("ws://")
                || address.trim().toLowerCase(Locale.ROOT).startsWith("http://");
        return plain ? "http://" + host : host;
    }

    /**
     * The API base for a relay address (docs/port/cloud-saves.md): wss://HOST/v1/ws becomes
     * https://HOST/api/v1 and ws:// becomes http://. A bare host name is read as wss://, and an
     * address without a path as /v1/ws, as the game's relay client does. Plain http is allowed
     * only to 127.0.0.1 (a server on the PC, reached through adb reverse in the tests); the
     * network security configuration allows clear text there and nowhere else.
     */
    static String baseFromRelay(String relayUrl) throws BadAddress {
        if (relayUrl == null || relayUrl.trim().isEmpty()) throw new BadAddress("no_relay");
        String text = relayUrl.trim();
        String lower = text.toLowerCase(Locale.ROOT);
        String scheme;
        if (lower.startsWith("wss://")) { scheme = "https"; text = text.substring(6); }
        else if (lower.startsWith("ws://")) { scheme = "http"; text = text.substring(5); }
        else if (lower.startsWith("https://")) { scheme = "https"; text = text.substring(8); }
        else if (lower.startsWith("http://")) { scheme = "http"; text = text.substring(7); }
        else if (lower.contains("://")) throw new BadAddress("bad_relay");
        else scheme = "https";
        URI uri;
        try {
            uri = new URI(scheme + "://" + text);
        } catch (URISyntaxException bad) {
            throw new BadAddress("bad_relay");
        }
        String host = uri.getHost();
        if (host == null || host.isEmpty()) throw new BadAddress("bad_relay");
        host = host.toLowerCase(Locale.ROOT);
        String path = uri.getRawPath() == null ? "" : uri.getRawPath();
        if (path.isEmpty() || path.equals("/")) path = "/v1/ws";
        if (path.endsWith("/")) path = path.substring(0, path.length() - 1);
        if (!path.endsWith("/v1/ws")) throw new BadAddress("bad_relay");
        path = path.substring(0, path.length() - "/v1/ws".length()) + "/api/v1";
        if (scheme.equals("http") && !host.equals("127.0.0.1")) throw new BadAddress("insecure");
        // getHost keeps the brackets of an IPv6 literal.
        return scheme + "://" + host + (uri.getPort() >= 0 ? ":" + uri.getPort() : "") + path;
    }

    // -- the endpoints -----------------------------------------------------------------------

    /** POST /devices/link: a link code for a device token (public, no Origin). */
    Reply link(String code, String deviceName) throws IOException {
        String body = "{\"code\": " + MiniJson.quote(code) + ", \"device_name\": " + MiniJson.quote(deviceName) + "}";
        return send("POST", "/devices/link", null, "application/json", body.getBytes(StandardCharsets.UTF_8), null, MAX_JSON_BYTES);
    }

    /** GET /me: whether the token still works, and for which account. */
    Reply me(String token) throws IOException {
        return send("GET", "/me", token, null, null, null, MAX_JSON_BYTES);
    }

    /** GET /saves: the current revision and the kept ones. */
    Reply saves(String token) throws IOException {
        return send("GET", "/saves", token, null, null, null, MAX_JSON_BYTES);
    }

    /** GET /saves/current: the archive of the current revision. */
    Reply download(String token) throws IOException {
        return send("GET", "/saves/current", token, null, null, null, SaveArchive.MAX_ARCHIVE_BYTES);
    }

    /**
     * PUT /saves/current with a precondition: If-Match "base" when {@code base} is a revision,
     * If-None-Match * when it is null (only while the cloud holds no save).
     */
    Reply upload(String token, byte[] archive, Long base, String summary) throws IOException {
        String[][] headers = {
                base != null ? new String[]{"If-Match", "\"" + base + "\""} : new String[]{"If-None-Match", "*"},
                summary != null ? new String[]{"K2C-Save-Summary", summary} : null,
        };
        return send("PUT", "/saves/current", token, "application/octet-stream", archive, headers, MAX_JSON_BYTES);
    }

    // -- one request -------------------------------------------------------------------------

    private Reply send(String method, String path, String token, String contentType, byte[] body,
                       String[][] headers, int limit) throws IOException {
        HttpURLConnection connection = (HttpURLConnection) new URL(base + path).openConnection();
        try {
            connection.setRequestMethod(method);
            connection.setInstanceFollowRedirects(false);
            connection.setUseCaches(false);
            connection.setConnectTimeout(connectTimeoutMs);
            connection.setReadTimeout(readTimeoutMs);
            connection.setRequestProperty("User-Agent", userAgent);
            connection.setRequestProperty("Accept", "application/json, application/zip");
            if (token != null) connection.setRequestProperty("Authorization", "Bearer " + token);
            if (headers != null) {
                for (String[] header : headers) {
                    if (header != null) connection.setRequestProperty(header[0], header[1]);
                }
            }
            if (body != null) {
                connection.setDoOutput(true);
                connection.setRequestProperty("Content-Type", contentType);
                connection.setFixedLengthStreamingMode(body.length);
                try (OutputStream out = connection.getOutputStream()) {
                    out.write(body);
                }
            }
            Reply reply = new Reply();
            reply.status = connection.getResponseCode();
            reply.etag = connection.getHeaderField("ETag");
            reply.retryAfter = connection.getHeaderField("Retry-After");
            reply.revision = connection.getHeaderField("K2C-Revision");
            reply.sha256 = connection.getHeaderField("K2C-SHA256");
            InputStream in = reply.status >= 400 ? connection.getErrorStream() : connection.getInputStream();
            if (in != null) {
                try (InputStream stream = in) {
                    reply.data = readBounded(stream, limit);
                }
            }
            return reply;
        } finally {
            connection.disconnect();
        }
    }

    private static byte[] readBounded(InputStream in, int limit) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[16384];
        int count;
        long total = 0;
        while ((count = in.read(buffer)) > 0) {
            total += count;
            if (total > limit) throw new IOException("the server's answer is larger than expected");
            out.write(buffer, 0, count);
        }
        return out.toByteArray();
    }

    /** Seconds from a Retry-After header (a number of seconds), clamped to 1..3600; 30 when absent or a date. */
    static int retrySeconds(String header) {
        if (header != null) {
            try {
                int seconds = Integer.parseInt(header.trim());
                return Math.max(1, Math.min(3600, seconds));
            } catch (NumberFormatException date) {
                // An HTTP date: the server here sends seconds; wait a fixed while.
            }
        }
        return 30;
    }
}
