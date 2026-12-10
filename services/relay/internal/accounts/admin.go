// SPDX-License-Identifier: AGPL-3.0-or-later

package accounts

import (
	"context"
	"errors"
	"net/http"
	"strings"
	"time"

	"k2c/relay/internal/store"
)

// The admins' Users page (docs/services/accounts.md, "Users"), and the
// server commands that share its rules (cmd/relay/commands.go).
//
// Rules: an admin may not disable, demote,
// reset or delete their own account here; the last enabled admin cannot be
// disabled, demoted or deleted by anyone; deleting needs the account's exact
// name; a role change, a reset, a disable and "Sign out everywhere" end every
// session and device link of the account at once.

// UserView is an account as the Users page lists it.
type UserView struct {
	ID          int64  `json:"id"`
	Name        string `json:"name"`
	Role        string `json:"role"`
	State       string `json:"state"` // active, disabled, or waiting (no password set yet)
	CreatedBy   string `json:"created_by"`
	Created     string `json:"created"`
	PasswordSet string `json:"password_set,omitempty"`
	LastUsed    string `json:"last_used,omitempty"`
	Sessions    int    `json:"sessions"`
	Devices     int    `json:"devices"`
	Revisions   int    `json:"revisions"`
	SaveBytes   int64  `json:"save_bytes"`
}

func viewUser(r store.AccountRow) UserView {
	state := "active"
	switch {
	case r.Disabled:
		state = "disabled"
	case !r.HasPassword:
		state = "waiting"
	}
	return UserView{ID: r.ID, Name: r.Name, Role: r.Role, State: state, CreatedBy: r.CreatedBy, Created: stamp(r.Created),
		PasswordSet: stampOrEmpty(r.Changed), LastUsed: stampOrEmpty(r.LastUsed), Sessions: r.Sessions, Devices: r.Devices,
		Revisions: r.Revisions, SaveBytes: r.SaveBytes}
}

// ListUsers lists every account.
func ListUsers(ctx context.Context, st *store.Store) ([]UserView, error) {
	rows, err := st.Accounts(ctx)
	if err != nil {
		return nil, err
	}
	out := make([]UserView, 0, len(rows))
	for _, r := range rows {
		out = append(out, viewUser(r))
	}
	return out, nil
}

// ErrBadName refuses a name that breaks NameRule.
var ErrBadName = errors.New(NameRule)

// Bootstrap makes the first admin and returns its one-time link to set a
// password: the server command of the first setup. Refused once any admin
// exists (store.ErrAdminExists), so there is a single bootstrap admin and
// never a default password.
func Bootstrap(ctx context.Context, st *store.Store, origin, name string, maxAccounts int) (string, time.Time, error) {
	if !ValidName(name) {
		return "", time.Time{}, ErrBadName
	}
	token, hash := newToken()
	_, expires, err := st.CreateAccount(ctx, name, store.RoleAdmin, store.ByCommand, hash, maxAccounts)
	if err != nil {
		return "", time.Time{}, err
	}
	return LinkURL(origin, token), expires, nil
}

// ResetByName is the server command's reset: the way back in when the last
// admin forgot the password. The account's password stops working at once.
func ResetByName(ctx context.Context, st *store.Store, origin, name string) (string, time.Time, error) {
	acc, err := st.AccountByName(ctx, name)
	if err != nil {
		return "", time.Time{}, err
	}
	token, hash := newToken()
	_, expires, err := st.ResetAccount(ctx, acc.ID, hash)
	if err != nil {
		return "", time.Time{}, err
	}
	return LinkURL(origin, token), expires, nil
}

// ---- the API ------------------------------------------------------------------------

func (s *Server) adminList(w http.ResponseWriter, r *http.Request) {
	list, err := ListUsers(r.Context(), s.store)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	open, pinned, err := s.registration(r.Context())
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	admins, err := s.store.EnabledAdmins(r.Context())
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"users": list, "you": caller(r).acc.ID, "enabled_admins": admins,
		"registration": map[string]any{"open": open, "pinned": pinned}, "max_accounts": s.cfg.MaxAccounts})
}

// target reads {id} and refuses the caller's own account for actions an
// admin may not take on themselves.
func (s *Server) target(w http.ResponseWriter, r *http.Request, notSelf string) (store.Account, bool) {
	id, ok := pathID(r, "id")
	if !ok {
		fail(w, http.StatusNotFound, "not_found", "no such account")
		return store.Account{}, false
	}
	acc, err := s.store.AccountByID(r.Context(), id)
	if errors.Is(err, store.ErrNotFound) {
		fail(w, http.StatusNotFound, "not_found", "no such account")
		return acc, false
	}
	if err != nil {
		s.storeFailed(w, err)
		return acc, false
	}
	if notSelf != "" && acc.ID == caller(r).acc.ID {
		fail(w, http.StatusConflict, "self", notSelf)
		return acc, false
	}
	return acc, true
}

func (s *Server) adminDetails(w http.ResponseWriter, r *http.Request) {
	acc, ok := s.target(w, r, "")
	if !ok {
		return
	}
	row, err := s.store.AccountRowByID(r.Context(), acc.ID)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	sessions, err := s.store.Sessions(r.Context(), acc.ID)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	devices, err := s.store.Devices(r.Context(), acc.ID)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	set, err := s.store.Saves(r.Context(), acc.ID)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	ss := make([]map[string]any, 0, len(sessions))
	for _, x := range sessions {
		ss = append(ss, map[string]any{"label": x.Label, "created": stamp(x.Created), "last_used": stamp(x.LastUsed)})
	}
	ds := make([]map[string]any, 0, len(devices))
	for _, d := range devices {
		ds = append(ds, map[string]any{"name": d.Name, "created": stamp(d.Created), "last_used": stamp(d.LastUsed)})
	}
	var current any
	if set.Current != nil {
		current = map[string]any{"revision": set.Current.Revision, "created": stamp(set.Current.Created),
			"label": set.Current.Label, "bytes": set.Current.Size}
	}
	writeJSON(w, http.StatusOK, map[string]any{"user": viewUser(row), "sessions": ss, "devices": ds,
		"saves": map[string]any{"current": current, "revisions": len(set.Revisions), "bytes": row.SaveBytes,
			"quota_bytes": s.cfg.SaveQuotaBytes}})
}

type createReq struct {
	Name string `json:"name"`
	Role string `json:"role"`
}

func (s *Server) adminCreate(w http.ResponseWriter, r *http.Request) {
	var req createReq
	if !readJSON(w, r, &req, smallBody, false) {
		return
	}
	c := caller(r)
	name := strings.TrimSpace(req.Name)
	if req.Role == "" {
		req.Role = store.RoleExternal
	}
	if !ValidName(name) {
		fail(w, http.StatusBadRequest, "bad_name", NameRule)
		return
	}
	if !store.ValidRole(req.Role) {
		fail(w, http.StatusBadRequest, "bad_role", "the role is admin or external-user")
		return
	}
	token, hash := newToken()
	acc, expires, err := s.store.CreateAccount(r.Context(), name, req.Role, store.ByAdmin, hash, s.cfg.MaxAccounts)
	switch {
	case errors.Is(err, store.ErrExists):
		fail(w, http.StatusConflict, "name_taken", "an account with this name exists already")
		return
	case errors.Is(err, store.ErrFull):
		fail(w, http.StatusConflict, "server_full", "the server holds as many accounts as it takes (K2C_RELAY_MAX_ACCOUNTS)")
		return
	case err != nil:
		s.storeFailed(w, err)
		return
	}
	s.log.Info("account_created", "account", acc.Name, "role", acc.Role, "by", c.acc.Name)
	row, err := s.store.AccountRowByID(r.Context(), acc.ID)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{"user": viewUser(row), "link": LinkURL(s.cfg.Origin, token), "expires": stamp(expires)})
}

func (s *Server) adminReset(w http.ResponseWriter, r *http.Request) {
	if !readJSON(w, r, &struct{}{}, smallBody, true) {
		return
	}
	acc, ok := s.target(w, r, "change your own password on the Account page")
	if !ok {
		return
	}
	token, hash := newToken()
	_, expires, err := s.store.ResetAccount(r.Context(), acc.ID, hash)
	if errors.Is(err, store.ErrDisabled) {
		fail(w, http.StatusConflict, "account_disabled", "the account is disabled; enable it first")
		return
	}
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	s.log.Info("account_reset", "account", acc.Name, "by", caller(r).acc.Name)
	writeJSON(w, http.StatusCreated, map[string]any{"link": LinkURL(s.cfg.Origin, token), "expires": stamp(expires)})
}

func (s *Server) adminDisable(disabled bool) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if !readJSON(w, r, &struct{}{}, smallBody, true) {
			return
		}
		notSelf := ""
		if disabled {
			notSelf = "an admin cannot disable their own account"
		}
		acc, ok := s.target(w, r, notSelf)
		if !ok {
			return
		}
		s.at("disable_checked")
		err := s.store.SetDisabled(r.Context(), acc.ID, disabled)
		switch {
		case errors.Is(err, store.ErrLastAdmin):
			fail(w, http.StatusConflict, "last_admin", "the last enabled admin cannot be disabled")
			return
		case errors.Is(err, store.ErrNotFound):
			fail(w, http.StatusNotFound, "not_found", "no such account")
			return
		case err != nil:
			s.storeFailed(w, err)
			return
		}
		s.log.Info("account_disabled", "account", acc.Name, "disabled", disabled, "by", caller(r).acc.Name)
		w.WriteHeader(http.StatusNoContent)
	}
}

type roleReq struct {
	Role string `json:"role"`
}

func (s *Server) adminRole(w http.ResponseWriter, r *http.Request) {
	var req roleReq
	if !readJSON(w, r, &req, smallBody, false) {
		return
	}
	if !store.ValidRole(req.Role) {
		fail(w, http.StatusBadRequest, "bad_role", "the role is admin or external-user")
		return
	}
	acc, ok := s.target(w, r, "an admin cannot change their own role")
	if !ok {
		return
	}
	err := s.store.SetRole(r.Context(), acc.ID, req.Role)
	switch {
	case errors.Is(err, store.ErrLastAdmin):
		fail(w, http.StatusConflict, "last_admin", "the last enabled admin cannot be made an external user")
		return
	case errors.Is(err, store.ErrNotFound):
		fail(w, http.StatusNotFound, "not_found", "no such account")
		return
	case err != nil:
		s.storeFailed(w, err)
		return
	}
	s.log.Info("account_role", "account", acc.Name, "role", req.Role, "by", caller(r).acc.Name)
	w.WriteHeader(http.StatusNoContent)
}

func (s *Server) adminSignOut(w http.ResponseWriter, r *http.Request) {
	if !readJSON(w, r, &struct{}{}, smallBody, true) {
		return
	}
	acc, ok := s.target(w, r, "")
	if !ok {
		return
	}
	if err := s.store.EndEverywhere(r.Context(), acc.ID); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			fail(w, http.StatusNotFound, "not_found", "no such account")
			return
		}
		s.storeFailed(w, err)
		return
	}
	if acc.ID == caller(r).acc.ID {
		clearSessionCookie(w)
	}
	s.log.Info("account_signed_out", "account", acc.Name, "by", caller(r).acc.Name)
	w.WriteHeader(http.StatusNoContent)
}

type deleteReq struct {
	Confirm string `json:"confirm"`
}

func (s *Server) adminDelete(w http.ResponseWriter, r *http.Request) {
	var req deleteReq
	if !readJSON(w, r, &req, smallBody, false) {
		return
	}
	acc, ok := s.target(w, r, "delete your own account on the Account page")
	if !ok {
		return
	}
	if req.Confirm != acc.Name {
		fail(w, http.StatusBadRequest, "confirm_mismatch", "type the account's name exactly as it is written")
		return
	}
	err := s.store.DeleteAccount(r.Context(), acc.ID, "")
	switch {
	case errors.Is(err, store.ErrLastAdmin):
		fail(w, http.StatusConflict, "last_admin", "the last enabled admin cannot be deleted")
		return
	case errors.Is(err, store.ErrNotFound):
		fail(w, http.StatusNotFound, "not_found", "no such account")
		return
	case err != nil:
		s.storeFailed(w, err)
		return
	}
	s.log.Info("account_deleted", "account", acc.Name, "by", caller(r).acc.Name)
	w.WriteHeader(http.StatusNoContent)
}

type registrationReq struct {
	Open bool `json:"open"`
}

func (s *Server) adminRegistration(w http.ResponseWriter, r *http.Request) {
	var req registrationReq
	if !readJSON(w, r, &req, smallBody, false) {
		return
	}
	if s.cfg.Registration == "closed" {
		fail(w, http.StatusConflict, "pinned", "registration is closed by the server's configuration (K2C_RELAY_REGISTRATION=closed)")
		return
	}
	v := "closed"
	if req.Open {
		v = "open"
	}
	if err := s.store.SetRegistration(r.Context(), v); err != nil {
		s.storeFailed(w, err)
		return
	}
	s.log.Info("registration", "value", v, "by", caller(r).acc.Name)
	w.WriteHeader(http.StatusNoContent)
}
