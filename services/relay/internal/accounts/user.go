// SPDX-License-Identifier: AGPL-3.0-or-later

package accounts

import (
	"context"
	"crypto/sha256"
	"errors"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"time"

	"k2c/relay/internal/joincode"
	"k2c/relay/internal/password"
	"k2c/relay/internal/ratelimit"
	"k2c/relay/internal/store"
)

// Body size cap of the JSON endpoints.
const smallBody = 4 << 10

// LinkCodeLength is the number of characters of a link code for the game and
// the Play page.
const LinkCodeLength = 8

// nameRule: 1 to 32 characters, letters, digits and . _ -, starting with a
// letter or digit. Names compare without regard to case.
var nameRule = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$`)

// ValidName reports whether name may be an account name.
func ValidName(name string) bool { return nameRule.MatchString(name) }

// NameRule says the rule in words.
const NameRule = "a name has 1 to 32 letters, digits, '.', '_' or '-', starting with a letter or digit"

// storeFailed answers a database error that is not the caller's fault.
func (s *Server) storeFailed(w http.ResponseWriter, err error) {
	s.log.Error("store_failed", "error", err.Error())
	fail(w, http.StatusServiceUnavailable, "unavailable", "the server could not complete this; try again later")
}

func busy(w http.ResponseWriter) {
	w.Header().Set("Retry-After", "5")
	fail(w, http.StatusServiceUnavailable, "busy", "the server is busy; try again in a moment")
}

func throttled(w http.ResponseWriter, retry time.Duration, message string) {
	w.Header().Set("Retry-After", strconv.Itoa(int(retry.Seconds())))
	fail(w, http.StatusTooManyRequests, "throttled", message)
}

// hashCtx bounds how long a request waits for a hashing slot.
func hashCtx(r *http.Request) (context.Context, context.CancelFunc) {
	return context.WithTimeout(r.Context(), 15*time.Second)
}

// uaLabel names a browser and system from a User-Agent, without keeping the
// string itself.
func uaLabel(ua string) string {
	browser := "Browser"
	for _, b := range []struct{ token, name string }{
		{"Edg/", "Edge"}, {"OPR/", "Opera"}, {"SamsungBrowser/", "Samsung Internet"}, {"Firefox/", "Firefox"},
		{"FxiOS/", "Firefox"}, {"CriOS/", "Chrome"}, {"Chrome/", "Chrome"}, {"Safari/", "Safari"},
	} {
		if strings.Contains(ua, b.token) {
			browser = b.name
			break
		}
	}
	system := ""
	for _, o := range []struct{ token, name string }{
		{"Android", "Android"}, {"iPhone", "iOS"}, {"iPad", "iPadOS"}, {"CrOS", "ChromeOS"}, {"Windows", "Windows"},
		{"Mac OS X", "macOS"}, {"Linux", "Linux"},
	} {
		if strings.Contains(ua, o.token) {
			system = o.name
			break
		}
	}
	if system == "" {
		return browser
	}
	return browser + " on " + system
}

// registration is the registration state: open, and whether the setting is
// pinned by the server's configuration.
func (s *Server) registration(ctx context.Context) (open, pinned bool, err error) {
	if s.cfg.Registration == "closed" {
		return false, true, nil
	}
	v, err := s.store.Registration(ctx)
	return v != "closed", false, err
}

// ---- what the server offers ----------------------------------------------------

func (s *Server) config(w http.ResponseWriter, r *http.Request) {
	open, pinned, err := s.registration(r.Context())
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	reg := "closed"
	if open {
		reg = "open"
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"accounts": true, "registration": reg, "registration_pinned": pinned,
		"password_min": password.MinRunes, "password_max": password.MaxRunes, "name_rule": NameRule,
		"save_max_bytes": s.cfg.SaveMaxBytes, "save_quota_bytes": s.cfg.SaveQuotaBytes, "keep_revisions": store.KeepRevisions,
		"play": s.hasPlay,
		// Whether the Play page links a saves-only token (a Play host of its
		// own) rather than using this site's sign-in (the same host).
		"play_link": s.hasPlay && s.cfg.PlayHost != "",
	})
}

// ---- registration, sign-in and sign-out -----------------------------------------

type credentials struct {
	Name     string `json:"name"`
	Password string `json:"password"`
}

func (s *Server) register(w http.ResponseWriter, r *http.Request) {
	var req credentials
	if !readJSON(w, r, &req, smallBody, false) {
		return
	}
	ctx, cancel := hashCtx(r)
	defer cancel()
	open, _, err := s.registration(ctx)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	if !open {
		fail(w, http.StatusForbidden, "registration_closed", "this server takes no new accounts at the moment; ask its admin")
		return
	}
	if s.signedInAlready(r) {
		fail(w, http.StatusConflict, "signed_in", "this browser is signed in; sign out first to make another account")
		return
	}
	name := strings.TrimSpace(req.Name)
	if !ValidName(name) {
		fail(w, http.StatusBadRequest, "bad_name", NameRule)
		return
	}
	if why := password.Check(req.Password, name); why != "" {
		fail(w, http.StatusBadRequest, "password_rejected", why)
		return
	}
	addr, masked := s.clientKey(r)
	if !ratelimit.Take(s.lim.registerAddr.Slot(addr), s.lim.registerGlobal.Slot("")) {
		s.log.Warn("register_throttled", "ip", masked)
		throttled(w, 10*time.Minute, "too many new accounts from here or on this server; try again later")
		return
	}
	ph, err := s.hasher.Hash(ctx, req.Password)
	if errors.Is(err, password.ErrBusy) {
		busy(w)
		return
	}
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	token, hash := newToken()
	acc, sess, err := s.store.Register(ctx, name, ph, s.cfg.MaxAccounts, store.NewSession{Hash: hash, Label: uaLabel(r.UserAgent())})
	switch {
	case errors.Is(err, store.ErrExists):
		// The same words for every taken name.
		fail(w, http.StatusConflict, "name_taken", "this name is taken; pick another")
		return
	case errors.Is(err, store.ErrFull):
		fail(w, http.StatusServiceUnavailable, "server_full", "this server holds as many accounts as it takes; ask its admin")
		return
	case err != nil:
		s.storeFailed(w, err)
		return
	}
	s.setSessionCookie(w, token, sess.Expires)
	s.log.Info("registered", "account", acc.Name, "session", sess.ID, "ip", masked)
	writeJSON(w, http.StatusCreated, map[string]any{"account": acc.Name, "role": acc.Role})
}

func (s *Server) signIn(w http.ResponseWriter, r *http.Request) {
	var req credentials
	if !readJSON(w, r, &req, smallBody, false) {
		return
	}
	addr, masked := s.clientKey(r)
	name := strings.TrimSpace(req.Name)
	nameKey := strings.ToLower(name)
	if len(nameKey) > 64 {
		nameKey = nameKey[:64]
	}
	pairKey := addr + "\x00" + nameKey
	// A failure is charged before the password is checked and given back
	// when the attempt was not a failure; so a burst of attempts sent
	// together is checked no more often than the limits allow. Past 30
	// failures in an hour the name is locked for everyone until the bucket
	// refills (one attempt every two minutes).
	held := []ratelimit.Slot{s.lim.signInAddrAccount.Slot(pairKey), s.lim.signInAddr.Slot(addr), s.lim.signInAccount.Slot(nameKey)}
	if !ratelimit.Take(held...) {
		s.log.Warn("sign_in_throttled", "ip", masked)
		throttled(w, 5*time.Minute, "too many failed sign-ins; wait a few minutes")
		return
	}
	charged := false
	defer func() {
		if !charged {
			ratelimit.Refund(held...)
		}
	}()
	ctx, cancel := hashCtx(r)
	defer cancel()
	acc, err := s.store.AccountByName(ctx, name)
	known := err == nil
	if err != nil && !errors.Is(err, store.ErrNotFound) {
		s.storeFailed(w, err)
		return
	}
	ok, stale := false, false
	if known && acc.HasPassword {
		ok, stale, err = s.hasher.Verify(ctx, req.Password, acc.Password)
	} else {
		// The same work for an unknown name, so the answer's timing does
		// not tell which names exist.
		err = s.hasher.Dummy(ctx, req.Password)
	}
	s.at("sign_in_verified")
	if errors.Is(err, password.ErrBusy) {
		busy(w)
		return
	}
	if err != nil && !errors.Is(err, password.ErrMalformed) {
		s.storeFailed(w, err)
		return
	}
	failed := func(meanwhile bool) {
		charged = true
		if known {
			s.log.Info("sign_in_failed", "account", acc.Name, "disabled", acc.Disabled, "changed_meanwhile", meanwhile, "ip", masked)
		} else {
			// The typed name is not logged: people type a password into
			// the name field by mistake.
			s.log.Info("sign_in_failed", "account", "", "ip", masked)
		}
		fail(w, http.StatusUnauthorized, "sign_in_failed", "the name or the password is not right")
	}
	if !ok || acc.Disabled {
		failed(false)
		return
	}
	token, hash := newToken()
	sess, err := s.store.CreateSession(ctx, acc.ID, acc.Password, store.NewSession{Hash: hash, Label: uaLabel(r.UserAgent())})
	if errors.Is(err, store.ErrNotFound) {
		failed(true)
		return
	}
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	if stale {
		if h, err := s.hasher.Hash(ctx, req.Password); err == nil {
			_ = s.store.RehashPassword(ctx, acc.ID, acc.Password, h)
		}
	}
	s.endEarlierSession(r, acc.ID)
	s.setSessionCookie(w, token, sess.Expires)
	s.log.Info("signed_in", "account", acc.Name, "session", sess.ID, "ip", masked)
	writeJSON(w, http.StatusOK, map[string]any{"account": acc.Name, "role": acc.Role})
}

func (s *Server) signOut(w http.ResponseWriter, r *http.Request) {
	if !readJSON(w, r, &struct{}{}, smallBody, true) {
		return
	}
	c := caller(r)
	if err := s.store.EndSession(r.Context(), c.acc.ID, c.sess.ID); err != nil && !errors.Is(err, store.ErrNotFound) {
		s.storeFailed(w, err)
		return
	}
	clearSessionCookie(w)
	s.log.Info("signed_out", "account", c.acc.Name, "session", c.sess.ID)
	w.WriteHeader(http.StatusNoContent)
}

// ---- one-time links: set a password ---------------------------------------------

type linkReq struct {
	Token    string `json:"token"`
	Password string `json:"password,omitempty"`
}

// linkLookup finds a live link, counting failures per address.
func (s *Server) linkLookup(w http.ResponseWriter, r *http.Request, token string) (store.LinkInfo, []byte, bool) {
	addr, masked := s.clientKey(r)
	held := s.lim.linkTokenAddr.Slot(addr)
	if !ratelimit.Take(held) {
		throttled(w, 15*time.Minute, "too many links that do not work; wait a few minutes")
		return store.LinkInfo{}, nil, false
	}
	charged := false
	defer func() {
		if !charged {
			ratelimit.Refund(held)
		}
	}()
	hash := tokenHash(token)
	var li store.LinkInfo
	err := store.ErrNotFound
	if hash != nil {
		li, err = s.store.Link(r.Context(), hash)
	}
	if err != nil {
		if !errors.Is(err, store.ErrNotFound) {
			s.storeFailed(w, err)
			return li, nil, false
		}
		charged = true
		s.log.Info("link_invalid", "ip", masked)
		fail(w, http.StatusNotFound, "invalid_link", "this link does not work: it was used already, it expired, or a newer one replaced it")
		return li, nil, false
	}
	return li, hash, true
}

func (s *Server) linkCheck(w http.ResponseWriter, r *http.Request) {
	var req linkReq
	if !readJSON(w, r, &req, smallBody, false) {
		return
	}
	li, _, ok := s.linkLookup(w, r, req.Token)
	if !ok {
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"account": li.Account.Name, "kind": li.Kind, "expires": stamp(li.Expires),
		"password_min": password.MinRunes, "password_max": password.MaxRunes})
}

func (s *Server) linkRedeem(w http.ResponseWriter, r *http.Request) {
	var req linkReq
	if !readJSON(w, r, &req, smallBody, false) {
		return
	}
	li, hash, ok := s.linkLookup(w, r, req.Token)
	if !ok {
		return
	}
	if why := password.Check(req.Password, li.Account.Name); why != "" {
		fail(w, http.StatusBadRequest, "password_rejected", why)
		return
	}
	ctx, cancel := hashCtx(r)
	defer cancel()
	ph, err := s.hasher.Hash(ctx, req.Password)
	if errors.Is(err, password.ErrBusy) {
		busy(w)
		return
	}
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	s.at("link_hashed")
	_, masked := s.clientKey(r)
	token, sessHash := newToken()
	acc, sess, err := s.store.RedeemLink(ctx, hash, li.Account.Password, ph, store.NewSession{Hash: sessHash, Label: uaLabel(r.UserAgent())})
	if errors.Is(err, store.ErrNotFound) {
		fail(w, http.StatusNotFound, "invalid_link", "this link was used, replaced or ended a moment ago")
		return
	}
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	s.setSessionCookie(w, token, sess.Expires)
	s.log.Info("link_redeemed", "account", acc.Name, "kind", li.Kind, "session", sess.ID, "ip", masked)
	writeJSON(w, http.StatusOK, map[string]any{"account": acc.Name, "role": acc.Role})
}

// ---- the game and the Play page: link codes and device tokens --------------------

type deviceLinkReq struct {
	Code       string `json:"code"`
	DeviceName string `json:"device_name"`
}

func (s *Server) deviceLink(w http.ResponseWriter, r *http.Request) {
	var req deviceLinkReq
	if !readJSON(w, r, &req, smallBody, false) {
		return
	}
	addr, masked := s.clientKey(r)
	// Per address, and for the whole server: while the server's budget is
	// spent, nobody may try. A failure is charged before the code is tried
	// and given back when it was right.
	held := []ratelimit.Slot{s.lim.linkCodeAddr.Slot(addr), s.lim.linkCodeGlobal.Slot("")}
	if !ratelimit.Take(held...) {
		s.log.Warn("link_code_throttled", "ip", masked)
		throttled(w, 15*time.Minute, "too many wrong codes; wait a few minutes")
		return
	}
	charged := false
	defer func() {
		if !charged {
			ratelimit.Refund(held...)
		}
	}()
	name := cleanText(req.DeviceName, 64)
	if name == "" {
		name = uaLabel(r.UserAgent())
	}
	code, valid := joincode.NormalizeN(req.Code, LinkCodeLength)
	var acc store.Account
	var dev store.Device
	err := store.ErrNotFound
	token, devHash := newToken()
	if valid {
		acc, dev, err = s.store.RedeemLinkCode(r.Context(), codeHash(code), devHash, name)
	}
	if err != nil {
		if !errors.Is(err, store.ErrNotFound) {
			s.storeFailed(w, err)
			return
		}
		charged = true
		s.log.Info("link_code_failed", "ip", masked)
		fail(w, http.StatusNotFound, "invalid_code", "this code does not work: it was used already, it expired, or it is mistyped")
		return
	}
	s.log.Info("device_linked", "account", acc.Name, "device", dev.ID, "ip", masked)
	writeJSON(w, http.StatusOK, map[string]any{
		"token": token, "account": acc.Name, "device": map[string]any{"id": dev.ID, "name": dev.Name},
	})
}

// codeHash is the stored form of a normalised link code.
func codeHash(code string) []byte {
	sum := sha256.Sum256([]byte("k2c-link-code:" + code))
	return sum[:]
}

func (s *Server) unlinkSelf(w http.ResponseWriter, r *http.Request) {
	if !readJSON(w, r, &struct{}{}, smallBody, true) {
		return
	}
	c := caller(r)
	if err := s.store.EndDeviceByID(r.Context(), c.dev.ID); err != nil && !errors.Is(err, store.ErrNotFound) {
		s.storeFailed(w, err)
		return
	}
	s.log.Info("device_unlinked", "account", c.acc.Name, "device", c.dev.ID, "by", "itself")
	w.WriteHeader(http.StatusNoContent)
}

// issueCode makes a fresh link code for the account (replacing any earlier
// one) and returns it written as XXXX-XXXX.
func (s *Server) issueCode(ctx context.Context, accountID int64) (string, time.Time, error) {
	for range 5 {
		code := joincode.GenerateN(LinkCodeLength)
		expires, err := s.store.SetLinkCode(ctx, accountID, codeHash(code))
		if errors.Is(err, store.ErrExists) {
			continue
		}
		if err != nil {
			return "", time.Time{}, err
		}
		return code[:4] + "-" + code[4:], expires, nil
	}
	return "", time.Time{}, errors.New("no free link code after 5 draws")
}

func (s *Server) newLinkCode(w http.ResponseWriter, r *http.Request) {
	if !readJSON(w, r, &struct{}{}, smallBody, true) {
		return
	}
	c := caller(r)
	code, expires, err := s.issueCode(r.Context(), c.acc.ID)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	s.log.Info("link_code_created", "account", c.acc.Name, "session", c.sess.ID)
	writeJSON(w, http.StatusCreated, map[string]any{"code": code, "expires": stamp(expires)})
}

func (s *Server) cancelLinkCode(w http.ResponseWriter, r *http.Request) {
	if !readJSON(w, r, &struct{}{}, smallBody, true) {
		return
	}
	if err := s.store.CancelLinkCode(r.Context(), caller(r).acc.ID); err != nil {
		s.storeFailed(w, err)
		return
	}
	w.WriteHeader(http.StatusNoContent)
}

// playLink is the site's half of "Use cloud saves" on a Play page on a Play
// host of its own: a link code for this account, handed to the Play page in
// the address's fragment (never a query: no server or proxy log sees it).
// The address is built from the configuration only, so nobody can make the
// site send a code elsewhere. The Play page on the site's own host needs no
// code: it syncs with the session.
func (s *Server) playLink(w http.ResponseWriter, r *http.Request) {
	if !readJSON(w, r, &struct{}{}, smallBody, true) {
		return
	}
	if !s.hasPlay {
		fail(w, http.StatusConflict, "no_play_page", "this server has no Play page")
		return
	}
	if s.cfg.PlayHost == "" {
		// The Play page on this host syncs with the session itself.
		fail(w, http.StatusConflict, "same_host", "the Play page uses this site's sign-in; nothing to link")
		return
	}
	c := caller(r)
	code, expires, err := s.issueCode(r.Context(), c.acc.ID)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	s.log.Info("play_link_created", "account", c.acc.Name, "session", c.sess.ID)
	writeJSON(w, http.StatusCreated, map[string]any{"url": s.playOrigin + "/play/#link=" + code, "expires": stamp(expires)})
}

// ---- the account itself ------------------------------------------------------------

func capabilities(role string) []string {
	if role == store.RoleAdmin {
		return []string{"cloud-saves", "users"}
	}
	return []string{"cloud-saves"}
}

func (s *Server) me(w http.ResponseWriter, r *http.Request) {
	c := caller(r)
	out := map[string]any{"account": c.acc.Name, "role": c.acc.Role, "capabilities": capabilities(c.acc.Role)}
	if c.dev != nil {
		out["auth"] = "device"
		out["device"] = map[string]any{"id": c.dev.ID, "name": c.dev.Name}
	} else {
		out["auth"] = "session"
		out["session"] = map[string]any{"id": c.sess.ID, "expires": stamp(c.sess.Expires)}
		u, err := s.store.SaveUsage(r.Context(), c.acc.ID)
		if err != nil {
			s.storeFailed(w, err)
			return
		}
		out["saves"] = map[string]any{"revisions": u.Revisions, "bytes": u.Bytes, "quota_bytes": s.cfg.SaveQuotaBytes}
	}
	writeJSON(w, http.StatusOK, out)
}

// verifyCurrent checks the caller's current password under the sign-in
// limits (per address and account, and per account). It answers itself and
// returns false when the password is not right or cannot be checked.
func (s *Server) verifyCurrent(w http.ResponseWriter, r *http.Request, ctx context.Context, c *who, pw, what string) bool {
	addr, masked := s.clientKey(r)
	nameKey := strings.ToLower(c.acc.Name)
	held := []ratelimit.Slot{s.lim.signInAddrAccount.Slot(addr + "\x00" + nameKey), s.lim.signInAccount.Slot(nameKey)}
	if !ratelimit.Take(held...) {
		throttled(w, 5*time.Minute, "too many wrong passwords; wait a few minutes")
		return false
	}
	ok, _, err := s.hasher.Verify(ctx, pw, c.acc.Password)
	if errors.Is(err, password.ErrBusy) {
		ratelimit.Refund(held...)
		busy(w)
		return false
	}
	if !ok {
		s.log.Info(what+"_failed", "account", c.acc.Name, "ip", masked)
		fail(w, http.StatusForbidden, "wrong_password", "the current password is not right")
		return false
	}
	ratelimit.Refund(held...)
	return true
}

type passwordReq struct {
	Current string `json:"current"`
	New     string `json:"new"`
}

func (s *Server) changePassword(w http.ResponseWriter, r *http.Request) {
	var req passwordReq
	if !readJSON(w, r, &req, smallBody, false) {
		return
	}
	c := caller(r)
	ctx, cancel := hashCtx(r)
	defer cancel()
	if !s.verifyCurrent(w, r, ctx, c, req.Current, "password_change") {
		return
	}
	s.at("password_verified")
	if why := password.Check(req.New, c.acc.Name); why != "" {
		fail(w, http.StatusBadRequest, "password_rejected", why)
		return
	}
	ph, err := s.hasher.Hash(ctx, req.New)
	if errors.Is(err, password.ErrBusy) {
		busy(w)
		return
	}
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	// Only if the password is still the one just checked. This session goes
	// on under a new token (a copied cookie stops working); every other
	// session and device link ends.
	token, sessHash := newToken()
	if err := s.store.SetPassword(ctx, c.acc.ID, c.acc.Password, ph, c.sess.ID, sessHash); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			fail(w, http.StatusForbidden, "wrong_password", "the password was changed meanwhile; sign in again")
			return
		}
		s.storeFailed(w, err)
		return
	}
	w.Header().Del("Set-Cookie")
	s.setSessionCookie(w, token, c.sess.Expires)
	s.log.Info("password_changed", "account", c.acc.Name, "session", c.sess.ID)
	w.WriteHeader(http.StatusNoContent)
}

type deleteOwnReq struct {
	Password string `json:"password"`
	Confirm  string `json:"confirm"`
}

// deleteOwnAccount removes the caller's account and every save of it, after
// the current password and the exact name.
func (s *Server) deleteOwnAccount(w http.ResponseWriter, r *http.Request) {
	var req deleteOwnReq
	if !readJSON(w, r, &req, smallBody, false) {
		return
	}
	c := caller(r)
	if req.Confirm != c.acc.Name {
		fail(w, http.StatusBadRequest, "confirm_mismatch", "type the account's name exactly as it is written")
		return
	}
	ctx, cancel := hashCtx(r)
	defer cancel()
	if !s.verifyCurrent(w, r, ctx, c, req.Password, "account_delete") {
		return
	}
	err := s.store.DeleteAccount(ctx, c.acc.ID, c.acc.Password)
	switch {
	case errors.Is(err, store.ErrLastAdmin):
		fail(w, http.StatusConflict, "last_admin", "the last enabled admin cannot delete their account; make another admin first")
		return
	case errors.Is(err, store.ErrNotFound):
		fail(w, http.StatusForbidden, "wrong_password", "the password was changed meanwhile; sign in again")
		return
	case err != nil:
		s.storeFailed(w, err)
		return
	}
	clearSessionCookie(w)
	s.log.Info("account_deleted", "account", c.acc.Name, "by", "itself")
	w.WriteHeader(http.StatusNoContent)
}

func (s *Server) listSessions(w http.ResponseWriter, r *http.Request) {
	c := caller(r)
	list, err := s.store.Sessions(r.Context(), c.acc.ID)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	out := make([]map[string]any, 0, len(list))
	for _, x := range list {
		out = append(out, map[string]any{"id": x.ID, "label": x.Label, "created": stamp(x.Created),
			"last_used": stamp(x.LastUsed), "expires": stamp(x.Expires), "current": x.ID == c.sess.ID})
	}
	writeJSON(w, http.StatusOK, map[string]any{"sessions": out})
}

func pathID(r *http.Request, name string) (int64, bool) {
	v := r.PathValue(name)
	if v == "" || len(v) > 18 || strings.TrimLeft(v, "0123456789") != "" {
		return 0, false
	}
	n, err := strconv.ParseInt(v, 10, 64)
	return n, err == nil && n > 0
}

func (s *Server) endSession(w http.ResponseWriter, r *http.Request) {
	if !readJSON(w, r, &struct{}{}, smallBody, true) {
		return
	}
	c := caller(r)
	id, ok := pathID(r, "id")
	if !ok {
		fail(w, http.StatusNotFound, "not_found", "no such session")
		return
	}
	if err := s.store.EndSession(r.Context(), c.acc.ID, id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			fail(w, http.StatusNotFound, "not_found", "no such session")
			return
		}
		s.storeFailed(w, err)
		return
	}
	if id == c.sess.ID {
		clearSessionCookie(w)
	}
	s.log.Info("session_ended", "account", c.acc.Name, "session", id, "by_session", c.sess.ID)
	w.WriteHeader(http.StatusNoContent)
}

func (s *Server) listDevices(w http.ResponseWriter, r *http.Request) {
	list, err := s.store.Devices(r.Context(), caller(r).acc.ID)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	out := make([]map[string]any, 0, len(list))
	for _, d := range list {
		out = append(out, map[string]any{"id": d.ID, "name": d.Name, "created": stamp(d.Created), "last_used": stamp(d.LastUsed)})
	}
	writeJSON(w, http.StatusOK, map[string]any{"devices": out})
}

func (s *Server) endDevice(w http.ResponseWriter, r *http.Request) {
	if !readJSON(w, r, &struct{}{}, smallBody, true) {
		return
	}
	c := caller(r)
	id, ok := pathID(r, "id")
	if !ok {
		fail(w, http.StatusNotFound, "not_found", "no such device")
		return
	}
	if err := s.store.EndDevice(r.Context(), c.acc.ID, id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			fail(w, http.StatusNotFound, "not_found", "no such device")
			return
		}
		s.storeFailed(w, err)
		return
	}
	s.log.Info("device_unlinked", "account", c.acc.Name, "device", id, "by_session", c.sess.ID)
	w.WriteHeader(http.StatusNoContent)
}
