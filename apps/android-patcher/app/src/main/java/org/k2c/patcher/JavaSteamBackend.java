// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import in.dragonbra.javasteam.enums.EDepotFileFlag;
import in.dragonbra.javasteam.enums.EResult;
import in.dragonbra.javasteam.protobufs.steamclient.SteammessagesAuthSteamclient.CAuthentication_AllowedConfirmation;
import in.dragonbra.javasteam.protobufs.steamclient.SteammessagesAuthSteamclient.EAuthSessionGuardType;
import in.dragonbra.javasteam.steam.authentication.AuthPollResult;
import in.dragonbra.javasteam.steam.authentication.AuthSessionDetails;
import in.dragonbra.javasteam.steam.authentication.AuthenticationException;
import in.dragonbra.javasteam.steam.authentication.CredentialsAuthSession;
import in.dragonbra.javasteam.steam.authentication.IAuthenticator;
import in.dragonbra.javasteam.steam.cdn.Client;
import in.dragonbra.javasteam.steam.cdn.Server;
import in.dragonbra.javasteam.steam.handlers.steamapps.License;
import in.dragonbra.javasteam.steam.handlers.steamapps.PICSProductInfo;
import in.dragonbra.javasteam.steam.handlers.steamapps.PICSRequest;
import in.dragonbra.javasteam.steam.handlers.steamapps.SteamApps;
import in.dragonbra.javasteam.steam.handlers.steamapps.callback.DepotKeyCallback;
import in.dragonbra.javasteam.steam.handlers.steamapps.callback.LicenseListCallback;
import in.dragonbra.javasteam.steam.handlers.steamapps.callback.PICSProductInfoCallback;
import in.dragonbra.javasteam.steam.handlers.steamapps.callback.PICSTokensCallback;
import in.dragonbra.javasteam.steam.handlers.steamcontent.SteamContent;
import in.dragonbra.javasteam.steam.handlers.steamuser.LogOnDetails;
import in.dragonbra.javasteam.steam.handlers.steamuser.SteamUser;
import in.dragonbra.javasteam.steam.handlers.steamuser.callback.LoggedOffCallback;
import in.dragonbra.javasteam.steam.handlers.steamuser.callback.LoggedOnCallback;
import in.dragonbra.javasteam.steam.steamclient.SteamClient;
import in.dragonbra.javasteam.steam.steamclient.callbackmgr.CallbackManager;
import in.dragonbra.javasteam.steam.steamclient.callbacks.ConnectedCallback;
import in.dragonbra.javasteam.steam.steamclient.callbacks.DisconnectedCallback;
import in.dragonbra.javasteam.types.AsyncJobMultiple;
import in.dragonbra.javasteam.types.ChunkData;
import in.dragonbra.javasteam.types.DepotManifest;
import in.dragonbra.javasteam.types.FileData;
import in.dragonbra.javasteam.types.KeyValue;

import java.io.IOException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Future;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

import kotlinx.coroutines.CoroutineScope;
import kotlinx.coroutines.CoroutineScopeKt;
import kotlinx.coroutines.Dispatchers;
import kotlinx.coroutines.future.FutureKt;

/**
 * Steam through the JavaSteam library (MIT, a port of SteamKit): the connection, the sign-in
 * with Steam's authentication session, the licence list, the app's public facts, the depot's
 * manifest and its chunks.
 *
 * <p>No Android class is used here, so the parts that need no account (the connection, the
 * anonymous sign-in, an app's public facts) are also run on a PC by the tests.
 *
 * <p>The password is handed to the library's sign-in call and to nothing else; the library sends
 * it to Steam encrypted with the RSA key Steam gives for the account. Nothing in this class
 * writes the account name, the password, a code or a token anywhere: lines for the log go through
 * the {@link Redactor}, and the library's own logging is never switched on.
 */
final class JavaSteamBackend implements SteamBackend {
    private static final long ANSWER_MILLIS = 45_000;

    private final Redactor log;
    private final CoroutineScope scope = CoroutineScopeKt.CoroutineScope(Dispatchers.getIO());
    private final LinkedBlockingQueue<Object> signals = new LinkedBlockingQueue<>();
    private final LinkedBlockingQueue<Step> authSteps = new LinkedBlockingQueue<>();
    private final Object licenceLock = new Object();

    private SteamClient client;
    private CallbackManager manager;
    private SteamUser user;
    private SteamApps apps;
    private SteamContent content;
    private Client cdn;
    private Thread pump;
    private volatile boolean running;
    private volatile boolean connected;
    private volatile boolean loggedOn;
    private List<License> licences;

    private CredentialsAuthSession auth;
    private CompletableFuture<AuthPollResult> authResult;
    private volatile CompletableFuture<String> wantedCode;
    private boolean approvalMode;

    private List<Server> servers;
    private int serverAt;
    private final Map<Integer, byte[]> depotKeys = new HashMap<>();

    /** How Steam names this sign-in in the account's list of devices. */
    String deviceName = "K2C Port patcher (Android)";
    /** A long-lived token: the phone keeps it sealed; the PC patcher keeps none and asks for a short-lived one. */
    boolean persistentSession = true;

    JavaSteamBackend(Redactor log) {
        this.log = log;
    }

    /**
     * For the anonymous probe of the tests only: pass the library's own diagnostics on, through
     * the redactor. Never called for a sign-in with an account.
     */
    static in.dragonbra.javasteam.util.log.LogListener diagnostics(final Redactor log) {
        in.dragonbra.javasteam.util.log.LogListener listener = new in.dragonbra.javasteam.util.log.LogListener() {
            @Override
            public void onLog(Class<?> clazz, String message, Throwable throwable) {
                log.line("lib: " + clazz.getSimpleName() + ": " + message + (throwable == null ? "" : " [" + throwable + "]"));
            }

            @Override
            public void onError(Class<?> clazz, String message, Throwable throwable) {
                log.line("lib error: " + clazz.getSimpleName() + ": " + message + (throwable == null ? "" : " [" + throwable + "]"));
            }
        };
        in.dragonbra.javasteam.util.log.LogManager.addListener(listener);
        return listener;
    }

    // ---- connection ----

    @Override
    public synchronized void connect() throws IOException {
        if (client != null && connected) {
            return;
        }
        shutdown();
        client = new SteamClient();
        manager = new CallbackManager(client);
        user = client.getHandler(SteamUser.class);
        apps = client.getHandler(SteamApps.class);
        content = client.getHandler(SteamContent.class);
        manager.subscribe(ConnectedCallback.class, callback -> {
            connected = true;
            signals.add("connected");
        });
        manager.subscribe(DisconnectedCallback.class, callback -> {
            connected = false;
            loggedOn = false;
            signals.add("disconnected");
        });
        manager.subscribe(LoggedOnCallback.class, signals::add);
        manager.subscribe(LoggedOffCallback.class, callback -> loggedOn = false);
        manager.subscribe(LicenseListCallback.class, callback -> {
            synchronized (licenceLock) {
                licences = new ArrayList<>(callback.getLicenseList());
                licenceLock.notifyAll();
            }
        });
        running = true;
        final CallbackManager pumped = manager;
        pump = new Thread(() -> {
            while (running && pumped == manager) {
                try {
                    pumped.runWaitCallbacks(500L);
                } catch (RuntimeException error) {
                    log.failure("steam: a callback failed", error);
                }
            }
        }, "k2c-steam-callbacks");
        pump.setDaemon(true);
        pump.start();
        signals.clear();
        log.line("steam: connecting");
        Object signal = null;
        for (int attempt = 1; attempt <= 3 && !"connected".equals(signal); attempt++) {
            // A refused or silent server is common; the library moves on to the next one.
            client.connect();
            signal = waitSignal(ANSWER_MILLIS, "connected", "disconnected");
        }
        if (!"connected".equals(signal)) {
            shutdown();
            throw new IOException("Steam could not be reached. Check the internet connection and try again.");
        }
        log.line("steam: connected");
    }

    private Object waitSignal(long millis, Object... wanted) {
        long end = System.currentTimeMillis() + millis;
        while (true) {
            long left = end - System.currentTimeMillis();
            if (left <= 0) {
                return null;
            }
            try {
                Object signal = signals.poll(left, TimeUnit.MILLISECONDS);
                if (signal == null) {
                    return null;
                }
                for (Object one : wanted) {
                    if (one instanceof Class ? ((Class<?>) one).isInstance(signal) : one.equals(signal)) {
                        return signal;
                    }
                }
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                return null;
            }
        }
    }

    private void needConnection() throws IOException {
        if (client == null || !connected) {
            connect();
        }
    }

    // ---- sign-in ----

    @Override
    public synchronized Step begin(String account, char[] password) throws IOException, Refused {
        needConnection();
        abandon();
        log.hide(account);
        log.hide(new String(password));
        AuthSessionDetails details = new AuthSessionDetails();
        details.username = account;
        details.password = new String(password);
        details.persistentSession = persistentSession;
        details.deviceFriendlyName = deviceName;
        details.authenticator = new IAuthenticator() {
            @Override
            public CompletableFuture<String> getDeviceCode(boolean previousCodeWasIncorrect) {
                return want(false, previousCodeWasIncorrect);
            }

            @Override
            public CompletableFuture<String> getEmailCode(String email, boolean previousCodeWasIncorrect) {
                return want(true, previousCodeWasIncorrect);
            }

            @Override
            public CompletableFuture<Boolean> acceptDeviceConfirmation() {
                // The Steam app is on this very phone: wait for its approval. A code typed in
                // instead is sent to the same session (see code()).
                approvalMode = true;
                authSteps.add(Step.waiting());
                return CompletableFuture.completedFuture(Boolean.TRUE);
            }
        };
        try {
            log.line("steam: starting the sign-in");
            auth = get(client.getAuthentication().beginAuthSessionViaCredentials(details), ANSWER_MILLIS);
            authSteps.clear();
            approvalMode = false;
            authResult = auth.pollingWaitForResult();
        } catch (AuthenticationException refused) {
            auth = null;
            throw refusal(refused.getResult(), false);
        } catch (AuthFailure refused) {
            auth = null;
            throw refusal(refused.refusal.getResult(), false);
        } finally {
            details.password = null;
        }
        return next(ANSWER_MILLIS);
    }

    private CompletableFuture<String> want(boolean byEmail, boolean previousWrong) {
        CompletableFuture<String> code = new CompletableFuture<>();
        wantedCode = code;
        authSteps.add(Step.needsCode(byEmail, previousWrong));
        return code;
    }

    @Override
    public synchronized Step code(String code) throws IOException, Refused {
        if (auth == null || authResult == null) {
            throw new Refused(Refused.EXPIRED, "The sign-in is no longer open. Start it again.");
        }
        log.hide(code);
        CompletableFuture<String> wanted = wantedCode;
        if (wanted != null && !wanted.isDone()) {
            wantedCode = null;
            wanted.complete(code);
            return next(ANSWER_MILLIS);
        }
        // Steam waits for the approval in the app; a code from the app ends the wait as well.
        boolean codeAllowed = false;
        for (CAuthentication_AllowedConfirmation allowed : auth.getAllowedConfirmations()) {
            codeAllowed |= allowed.getConfirmationType() == EAuthSessionGuardType.k_EAuthSessionGuardType_DeviceCode;
        }
        if (!codeAllowed) {
            throw new Refused(Refused.WRONG_CODE,
                    "Steam does not take a code for this sign-in. Approve it in the Steam app instead.");
        }
        try {
            get(auth.sendSteamGuardCode(code, EAuthSessionGuardType.k_EAuthSessionGuardType_DeviceCode), ANSWER_MILLIS);
        } catch (AuthenticationException refused) {
            throw refusal(refused.getResult(), true);
        } catch (AuthFailure refused) {
            throw refusal(refused.refusal.getResult(), true);
        }
        return next(ANSWER_MILLIS);
    }

    @Override
    public synchronized Step await(long millis) throws IOException, Refused {
        if (auth == null || authResult == null) {
            throw new Refused(Refused.EXPIRED, "The sign-in is no longer open. Start it again.");
        }
        return next(millis);
    }

    /** The next thing the sign-in needs, or its result. */
    private Step next(long millis) throws IOException, Refused {
        long end = System.currentTimeMillis() + millis;
        while (true) {
            if (authResult.isDone()) {
                try {
                    AuthPollResult result = authResult.get();
                    log.hide(result.getRefreshToken());
                    log.hide(result.getAccessToken());
                    log.hide(result.getAccountName());
                    auth = null;
                    authResult = null;
                    wantedCode = null;
                    log.line("steam: the sign-in was accepted");
                    return Step.done(result.getAccountName(), result.getRefreshToken());
                } catch (ExecutionException failed) {
                    auth = null;
                    authResult = null;
                    Throwable cause = rootCause(failed);
                    if (cause instanceof AuthenticationException) {
                        throw refusal(((AuthenticationException) cause).getResult(), approvalMode);
                    }
                    log.failure("steam: the sign-in ended", cause);
                    throw new IOException("The sign-in was interrupted. Check the connection and try again.");
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    throw new IOException("The sign-in was interrupted.");
                }
            }
            Step step;
            try {
                step = authSteps.poll(200, TimeUnit.MILLISECONDS);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new IOException("The sign-in was interrupted.");
            }
            if (step != null) {
                return step;
            }
            if (System.currentTimeMillis() >= end) {
                // Still waiting: for the approval, or for a code the player has been asked for.
                CompletableFuture<String> wanted = wantedCode;
                return wanted != null && !wanted.isDone() ? Step.needsCode(false, false) : Step.waiting();
            }
        }
    }

    @Override
    public synchronized void abandon() {
        CompletableFuture<String> wanted = wantedCode;
        wantedCode = null;
        if (wanted != null) {
            wanted.cancel(true);
        }
        if (authResult != null) {
            authResult.cancel(true);
        }
        auth = null;
        authResult = null;
        authSteps.clear();
    }

    private Refused refusal(EResult result, boolean aboutCode) {
        log.line("steam: the sign-in was refused (" + result + ")");
        if (result == EResult.InvalidPassword || result == EResult.PasswordUnset || result == EResult.AccountLogonDenied) {
            return new Refused(Refused.WRONG_PASSWORD, "Steam did not accept the account name or the password.");
        }
        if (result == EResult.TwoFactorCodeMismatch || result == EResult.InvalidLoginAuthCode
                || result == EResult.ExpiredLoginAuthCode) {
            return new Refused(Refused.WRONG_CODE, "Steam did not accept that code. Codes change every 30 seconds; try the current one.");
        }
        if (result == EResult.RateLimitExceeded || result == EResult.AccountLoginDeniedThrottle) {
            return new Refused(Refused.TOO_MANY_TRIES, "Steam is refusing sign-ins from here for a while (too many tries). Wait before trying again.");
        }
        if (result == EResult.Expired || result == EResult.Timeout || result == EResult.FileNotFound) {
            return new Refused(Refused.EXPIRED, "The sign-in was not confirmed in time. Start it again.");
        }
        return new Refused(aboutCode ? Refused.WRONG_CODE : Refused.OTHER, "Steam refused the sign-in (" + result + ").");
    }

    @Override
    public synchronized void resume(String account, String refreshToken) throws IOException, Refused {
        needConnection();
        log.hide(account);
        log.hide(refreshToken);
        LogOnDetails details = new LogOnDetails();
        details.setUsername(account);
        details.setAccessToken(refreshToken);
        details.setShouldRememberPassword(true);
        logOn(() -> user.logOn(details), true);
    }

    @Override
    public boolean ready() {
        return client != null && connected && loggedOn;
    }

    @Override
    public synchronized void anonymous() throws IOException {
        needConnection();
        try {
            logOn(() -> user.logOnAnonymous(), false);
        } catch (Refused refused) {
            throw new IOException(refused.getMessage());
        }
    }

    private void logOn(Runnable send, boolean withLicences) throws IOException, Refused {
        synchronized (licenceLock) {
            licences = null;
        }
        signals.clear();
        send.run();
        Object signal = waitSignal(ANSWER_MILLIS, LoggedOnCallback.class, "disconnected");
        if (!(signal instanceof LoggedOnCallback)) {
            throw new IOException("Steam did not answer the sign-in. Check the connection and try again.");
        }
        EResult result = ((LoggedOnCallback) signal).getResult();
        if (result != EResult.OK) {
            log.line("steam: the session was refused (" + result + ")");
            if (result == EResult.InvalidPassword || result == EResult.Expired || result == EResult.AccessDenied
                    || result == EResult.InvalidSignature) {
                throw new Refused(Refused.EXPIRED, "Steam no longer accepts the stored sign-in. Sign in again.");
            }
            if (result == EResult.TryAnotherCM || result == EResult.ServiceUnavailable) {
                connected = false;
                throw new IOException("Steam is busy. Try again in a moment.");
            }
            throw new Refused(Refused.OTHER, "Steam refused the session (" + result + ").");
        }
        loggedOn = true;
        log.line("steam: signed in");
        if (withLicences) {
            synchronized (licenceLock) {
                long end = System.currentTimeMillis() + ANSWER_MILLIS;
                while (licences == null && System.currentTimeMillis() < end) {
                    try {
                        licenceLock.wait(250);
                    } catch (InterruptedException interrupted) {
                        Thread.currentThread().interrupt();
                        break;
                    }
                }
            }
        }
    }

    // ---- what the account owns ----

    @Override
    public synchronized Ownership ownership(int appId, int[] dlc) throws IOException {
        List<License> owned;
        synchronized (licenceLock) {
            owned = licences == null ? null : new ArrayList<>(licences);
        }
        if (!loggedOn || owned == null) {
            throw new IOException("Steam has not sent the account's licences. Sign in again.");
        }
        List<PICSRequest> requests = new ArrayList<>();
        Set<Integer> seen = new HashSet<>();
        for (License licence : owned) {
            if (seen.add(licence.getPackageID())) {
                requests.add(new PICSRequest(licence.getPackageID(), licence.getAccessToken()));
            }
        }
        Set<Integer> appIds = new HashSet<>();
        if (!requests.isEmpty()) {
            AsyncJobMultiple.ResultSet<PICSProductInfoCallback> answer =
                    get(apps.picsGetProductInfo(Collections.<PICSRequest>emptyList(), requests).toFuture(), 2 * ANSWER_MILLIS);
            if (answer.getFailed()) {
                throw new IOException("Steam did not answer what the account owns. Try again.");
            }
            for (PICSProductInfoCallback part : answer.getResults()) {
                for (PICSProductInfo pack : part.getPackages().values()) {
                    KeyValue ids = pack.getKeyValues().get("appids");
                    for (KeyValue child : ids.getChildren()) {
                        appIds.add(child.asInteger(0));
                    }
                }
            }
        }
        Ownership result = new Ownership();
        result.licences = requests.size();
        result.game = appIds.contains(appId);
        List<Integer> have = new ArrayList<>();
        for (int one : dlc) {
            if (appIds.contains(one)) {
                have.add(one);
            }
        }
        result.dlc = new int[have.size()];
        for (int i = 0; i < have.size(); i++) {
            result.dlc[i] = have.get(i);
        }
        log.line("steam: " + result.licences + " licences read; the game is " + (result.game ? "owned" : "not owned")
                + ", " + result.dlc.length + " of " + dlc.length + " DLC owned");
        return result;
    }

    // ---- the depot ----

    @Override
    public synchronized DepotInfo depot(int appId, int depotId, String branch) throws IOException, Refused {
        if (!loggedOn) {
            throw new IOException("Not signed in to Steam.");
        }
        PICSTokensCallback tokens = get(apps.picsGetAccessTokens(appId, null).toFuture(), ANSWER_MILLIS);
        Long token = tokens.getAppTokens().get(appId);
        PICSRequest request = new PICSRequest(appId, token == null ? 0L : token);
        AsyncJobMultiple.ResultSet<PICSProductInfoCallback> answer = get(apps.picsGetProductInfo(
                Collections.singletonList(request), Collections.<PICSRequest>emptyList()).toFuture(), ANSWER_MILLIS);
        PICSProductInfo info = null;
        for (PICSProductInfoCallback part : answer.getResults()) {
            if (part.getApps().containsKey(appId)) {
                info = part.getApps().get(appId);
            }
        }
        if (info == null) {
            throw new IOException("Steam did not give the game's public information.");
        }
        KeyValue depots = info.getKeyValues().get("depots");
        DepotInfo result = new DepotInfo();
        result.appId = appId;
        result.depotId = depotId;
        result.branch = branch;
        List<Integer> ids = new ArrayList<>();
        for (KeyValue child : depots.getChildren()) {
            try {
                ids.add(Integer.parseInt(child.getName()));
            } catch (NumberFormatException notADepot) {
                // "branches", "baselanguages" and the like
            }
        }
        result.depots = new int[ids.size()];
        for (int i = 0; i < ids.size(); i++) {
            result.depots[i] = ids.get(i);
        }
        List<String> names = new ArrayList<>();
        for (KeyValue child : depots.get("branches").getChildren()) {
            names.add(child.getName());
        }
        result.branches = names.toArray(new String[0]);
        if (!readDepot(depots.get(String.valueOf(depotId)), result)) {
            throw new Refused(Refused.OTHER, "Steam lists no " + branch + " version of the game's macOS files.");
        }
        for (int id : result.depots) {
            KeyValue other = depots.get(String.valueOf(id));
            String dlc = other.get("dlcappid").getValue();
            if (id == depotId || dlc == null) {
                continue;
            }
            DepotInfo extra = new DepotInfo();
            extra.appId = appId;
            extra.depotId = id;
            extra.branch = branch;
            try {
                extra.dlcAppId = Integer.parseInt(dlc.trim());
            } catch (NumberFormatException broken) {
                continue;
            }
            // A DLC depot without a system list is for every system; one for other systems only is not ours.
            if (readDepot(other, extra) && (extra.os.isEmpty() || (" " + extra.os.replace(',', ' ') + " ").contains(" macos "))) {
                result.dlcDepots.add(extra);
            }
        }
        log.line("steam: app " + appId + " has " + result.depots.length + " depots; depot " + depotId + " (" + result.os
                + ") is at manifest " + Long.toUnsignedString(result.manifestId) + " on " + branch + "; "
                + result.dlcDepots.size() + " DLC depots apply");
        return result;
    }

    /** Fill in a depot's system list, manifest and size from Steam's description. False: no manifest on the branch. */
    private static boolean readDepot(KeyValue depot, DepotInfo into) throws IOException {
        String os = depot.get("config").get("oslist").getValue();
        into.os = os == null ? "" : os;
        KeyValue manifest = depot.get("manifests").get(into.branch);
        String gid = manifest.get("gid").getValue();
        if (gid == null) {
            gid = manifest.getValue();          // the older layout: the id is the value itself
        }
        if (gid == null) {
            return false;
        }
        try {
            into.manifestId = Long.parseUnsignedLong(gid.trim());
        } catch (NumberFormatException broken) {
            throw new IOException("Steam's information about the game's files could not be read.");
        }
        String size = manifest.get("size").getValue();
        try {
            into.size = size == null ? 0 : Long.parseLong(size.trim());
        } catch (NumberFormatException noSize) {
            into.size = 0;
        }
        return true;
    }

    private byte[] depotKey(DepotInfo depot) throws IOException, Refused {
        byte[] key = depotKeys.get(depot.depotId);
        if (key != null) {
            return key;
        }
        DepotKeyCallback answer = get(apps.getDepotDecryptionKey(depot.depotId, depot.appId).toFuture(), ANSWER_MILLIS);
        if (answer.getResult() != EResult.OK || answer.getDepotKey() == null) {
            log.line("steam: no key for depot " + depot.depotId + " (" + answer.getResult() + ")");
            if (answer.getResult() == EResult.AccessDenied || answer.getResult() == EResult.Blocked) {
                throw new Refused(Refused.NOT_OWNED, "This Steam account does not own the game's macOS files.");
            }
            throw new IOException("Steam did not give the key to the game's files (" + answer.getResult() + ").");
        }
        depotKeys.put(depot.depotId, answer.getDepotKey());
        return answer.getDepotKey();
    }

    private Server server() throws IOException {
        if (servers == null || servers.isEmpty()) {
            List<Server> found = get(FutureKt.asCompletableFuture(content.getServersForSteamPipe(null, null, scope)), ANSWER_MILLIS);
            List<Server> usable = new ArrayList<>();
            for (Server one : found) {
                boolean kind = "SteamCache".equals(one.getType()) || "CDN".equals(one.getType());
                if (kind && !one.getSteamChinaOnly() && (one.getAllowedAppIds() == null || one.getAllowedAppIds().length == 0)) {
                    usable.add(one);
                }
            }
            if (usable.isEmpty()) {
                throw new IOException("Steam named no download server.");
            }
            servers = usable;
            serverAt = 0;
            log.line("steam: " + usable.size() + " download servers");
        }
        return servers.get(serverAt % servers.size());
    }

    private void nextServer() {
        serverAt++;
    }

    private Client cdn() {
        if (cdn == null) {
            cdn = new Client(client);
        }
        return cdn;
    }

    @Override
    public synchronized List<DepotDownload.Entry> manifest(DepotInfo depot) throws IOException, Refused {
        if (!loggedOn) {
            throw new IOException("Not signed in to Steam.");
        }
        byte[] key = depotKey(depot);
        Long code = get(FutureKt.asCompletableFuture(content.getManifestRequestCode(
                depot.depotId, depot.appId, depot.manifestId, depot.branch, null, scope)), ANSWER_MILLIS);
        if (code == null || code == 0L) {
            throw new Refused(Refused.NOT_OWNED, "Steam did not release the list of the game's files to this account.");
        }
        IOException last = null;
        for (int attempt = 0; attempt < 4; attempt++) {
            try {
                DepotManifest manifest = get(cdn().downloadManifestFuture(depot.depotId, depot.manifestId, code, server(), key),
                        2 * ANSWER_MILLIS);
                if (manifest.getFilenamesEncrypted()) {
                    throw new IOException("The list of the game's files could not be read.");
                }
                List<DepotDownload.Entry> entries = new ArrayList<>();
                for (FileData file : manifest.getFiles()) {
                    int kind = file.getFlags().contains(EDepotFileFlag.Directory) ? DepotDownload.Entry.DIRECTORY
                            : file.getFlags().contains(EDepotFileFlag.Symlink) ? DepotDownload.Entry.LINK
                            : DepotDownload.Entry.FILE;
                    List<DepotDownload.Chunk> chunks = new ArrayList<>();
                    List<ChunkData> ordered = new ArrayList<>(file.getChunks());
                    ordered.sort((a, b) -> Long.compare(a.getOffset(), b.getOffset()));
                    for (ChunkData chunk : ordered) {
                        chunks.add(new DepotDownload.Chunk(chunk.getChunkID(), chunk.getOffset(), chunk.getUncompressedLength(), chunk));
                    }
                    entries.add(new DepotDownload.Entry(file.getFileName().replace('\\', '/'), kind, file.getTotalSize(),
                            kind == DepotDownload.Entry.FILE ? file.getFileHash() : null,
                            file.getFlags().contains(EDepotFileFlag.Executable), file.getLinkTarget(), chunks));
                }
                log.line("steam: the manifest lists " + entries.size() + " entries, "
                        + DepotDownload.mib(manifest.getTotalUncompressedSize()) + " MB");
                return entries;
            } catch (IOException failed) {
                last = failed;
                nextServer();
            }
        }
        throw last;
    }

    /** The size of the buffer a piece is fetched into: room for its unpacked and for its packed form. */
    static int chunkBuffer(int unpackedLength, int packedLength) {
        return Math.max(unpackedLength, packedLength);
    }

    @Override
    public synchronized DepotDownload.ChunkSource chunks(final DepotInfo depot) throws IOException, Refused {
        final byte[] key = depotKey(depot);
        return (entry, chunk) -> {
            ChunkData data = (ChunkData) chunk.handle;
            // The library (1.8.0) refuses a buffer shorter than the piece's COMPRESSED length, even
            // with a depot key, although it writes the unpacked piece into it. A piece that does not
            // compress (sound, video) is longer packed than unpacked, so the buffer must hold the
            // larger of the two; found on the first real download, which stopped at such a piece.
            int unpacked = data.getUncompressedLength();
            byte[] out = new byte[chunkBuffer(unpacked, data.getCompressedLength())];
            Server from;
            synchronized (JavaSteamBackend.this) {
                from = server();
            }
            try {
                Integer written = get(cdn().downloadDepotChunkFuture(depot.depotId, data, from, out, key), 2 * ANSWER_MILLIS);
                if (written == null || written != unpacked) {
                    throw new IOException("a piece of the download was cut short");
                }
                return out.length == unpacked ? out : java.util.Arrays.copyOf(out, unpacked);
            } catch (IOException failed) {
                synchronized (JavaSteamBackend.this) {
                    nextServer();
                }
                throw failed;
            }
        };
    }

    // ---- end ----

    @Override
    public synchronized void close() {
        abandon();
        try {
            if (user != null && loggedOn) {
                user.logOff();
            }
        } catch (RuntimeException ignored) {
            // closing anyway
        }
        shutdown();
    }

    private void shutdown() {
        running = false;
        connected = false;
        loggedOn = false;
        try {
            if (cdn != null) {
                cdn.close();
            }
        } catch (RuntimeException ignored) {
            // closing anyway
        }
        cdn = null;
        servers = null;
        depotKeys.clear();
        try {
            if (client != null) {
                client.disconnect();
            }
        } catch (RuntimeException ignored) {
            // closing anyway
        }
        client = null;
        manager = null;
    }

    // ---- waiting for the library's answers ----

    private <T> T get(Future<T> future, long millis) throws IOException {
        try {
            return future.get(millis, TimeUnit.MILLISECONDS);
        } catch (TimeoutException slow) {
            future.cancel(true);
            throw new IOException("Steam did not answer in time. Check the connection and try again.");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new IOException("Interrupted while waiting for Steam.");
        } catch (ExecutionException failed) {
            Throwable cause = rootCause(failed);
            if (cause instanceof AuthenticationException) {
                throw new AuthFailure((AuthenticationException) cause);
            }
            log.failure("steam: a request failed", cause);
            throw failure(cause);
        } catch (java.util.concurrent.CancellationException cancelled) {
            throw new IOException("A request to Steam was stopped.");
        }
    }

    /**
     * What the player is told about a failed request. Only a failure of the connection says "check
     * the connection": an error Steam's server answered says so, and anything else (the library
     * refusing an argument, a state it did not expect) is an error inside the app, which the
     * connection cannot fix and which retrying does not help.
     */
    static IOException failure(Throwable cause) {
        if (cause instanceof IOException || cause instanceof TimeoutException
                || cause instanceof java.util.concurrent.CancellationException
                || cause instanceof in.dragonbra.javasteam.steam.steamclient.AsyncJobFailedException) {
            return new IOException("A request to Steam failed. Check the connection and try again.", cause);
        }
        if (cause instanceof in.dragonbra.javasteam.util.SteamKitWebRequestException) {
            return new IOException("Steam's server answered a request with an error. Try again later.", cause);
        }
        return new DepotDownload.AppError("An error inside the app stopped a request to Steam. Share the log.", cause);
    }

    /** Carries the library's refusal through get(); turned into Refused by the caller. */
    private static final class AuthFailure extends IOException {
        final AuthenticationException refusal;

        AuthFailure(AuthenticationException refusal) {
            this.refusal = refusal;
        }
    }

    private static Throwable rootCause(Throwable error) {
        Throwable cause = error;
        while (cause.getCause() != null && cause.getCause() != cause
                && (cause instanceof ExecutionException || cause instanceof java.util.concurrent.CompletionException)) {
            cause = cause.getCause();
        }
        return cause;
    }
}
