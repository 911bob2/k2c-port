// SPDX-License-Identifier: AGPL-3.0-or-later

package accounts

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"

	"k2c/relay/internal/savearchive"
	"k2c/relay/internal/store"
)

// SummaryHeader carries the uploader's optional summary of the kingdoms in
// an archive, as unpadded base64url of a small JSON object (docs/services/accounts.md).
const SummaryHeader = "K2C-Save-Summary"

const maxSummaryBytes = 4096

// Summary is the shape-checked form of the uploader's summary. It is shown
// to the account's own pages only, and treated as untrusted text.
type Summary struct {
	Kingdoms []Kingdom `json:"kingdoms"`
}

// Kingdom is one row of a save's summary on the Account page.
type Kingdom struct {
	Slot    int    `json:"slot"`
	Kind    string `json:"kind,omitempty"` // "campaign" or "challenge"
	Title   string `json:"title,omitempty"`
	Day     *int   `json:"day,omitempty"`
	Island  *int   `json:"island,omitempty"`
	Cheated bool   `json:"cheated,omitempty"`
}

// parseSummary checks the header's value; "" when there is none.
func parseSummary(header string) (string, error) {
	if header == "" {
		return "", nil
	}
	if len(header) > base64.RawURLEncoding.EncodedLen(maxSummaryBytes) {
		return "", errors.New("the summary is too large")
	}
	raw, err := base64.RawURLEncoding.DecodeString(header)
	if err != nil {
		return "", errors.New("the summary is not base64url")
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	var s Summary
	if err := dec.Decode(&s); err != nil {
		return "", errors.New("the summary is not the expected JSON")
	}
	if _, err := dec.Token(); err != io.EOF {
		return "", errors.New("the summary has data after the JSON value")
	}
	return checkedSummary(s)
}

// checkedSummary checks a summary's values and returns it as stored.
func checkedSummary(s Summary) (string, error) {
	if len(s.Kingdoms) > 32 {
		return "", errors.New("the summary lists more than 32 kingdoms")
	}
	for i := range s.Kingdoms {
		k := &s.Kingdoms[i]
		if k.Slot < 0 || k.Slot > 999 {
			return "", errors.New("a slot is out of range")
		}
		if k.Kind != "" && k.Kind != "campaign" && k.Kind != "challenge" {
			return "", errors.New("a kind is neither campaign nor challenge")
		}
		if k.Day != nil && (*k.Day < 0 || *k.Day > 1_000_000) {
			return "", errors.New("a day is out of range")
		}
		if k.Island != nil && (*k.Island < 0 || *k.Island > 99) {
			return "", errors.New("an island is out of range")
		}
		k.Title = cleanText(k.Title, 64)
	}
	if s.Kingdoms == nil {
		s.Kingdoms = []Kingdom{}
	}
	out, _ := json.Marshal(s)
	return string(out), nil
}

// derivedSummary is the summary the server reads from the archive's global
// save for an upload that sent none (savearchive/summary.go: the Android
// app's rules), stored as if the uploader had sent it; "" when the save
// gives none. It goes through the same checks as a sent one.
func derivedSummary(d *savearchive.Summary) string {
	if d == nil {
		return ""
	}
	s := Summary{Kingdoms: make([]Kingdom, 0, len(d.Kingdoms))}
	for _, k := range d.Kingdoms {
		s.Kingdoms = append(s.Kingdoms, Kingdom{Slot: k.Slot, Kind: k.Kind, Day: k.Day, Island: k.Island, Cheated: k.Cheated})
	}
	out, err := checkedSummary(s)
	if err != nil {
		return ""
	}
	return out
}

// revisionView is a revision as the API shows it.
func revisionView(r *store.Revision) map[string]any {
	if r == nil {
		return nil
	}
	v := map[string]any{"revision": r.Revision, "created": stamp(r.Created), "label": r.Label, "bytes": r.Size,
		"sha256": r.SHA256, "archive": json.RawMessage(r.Info), "summary": nil}
	if r.Summary != "" {
		v["summary"] = json.RawMessage(r.Summary)
	}
	return v
}

func revisionETag(rev int64) string { return `"` + strconv.FormatInt(rev, 10) + `"` }

// precondition reads If-Match: "<revision>" or If-None-Match: * (only where
// none is allowed). ok is false when an answer was written.
func precondition(w http.ResponseWriter, r *http.Request, allowNone bool) (store.Expect, bool) {
	im, inm := r.Header.Values("If-Match"), r.Header.Values("If-None-Match")
	switch {
	case len(im) == 1 && len(inm) == 0:
		v := strings.TrimSpace(im[0])
		if len(v) >= 3 && v[0] == '"' && v[len(v)-1] == '"' {
			if n, err := strconv.ParseInt(v[1:len(v)-1], 10, 64); err == nil && n > 0 && strconv.FormatInt(n, 10) == v[1:len(v)-1] {
				return store.Expect{Revision: n}, true
			}
		}
		fail(w, http.StatusBadRequest, "bad_precondition", `If-Match must be one revision in quotes, like "12"`)
		return store.Expect{}, false
	case allowNone && len(inm) == 1 && len(im) == 0 && strings.TrimSpace(inm[0]) == "*":
		return store.Expect{None: true}, true
	case len(im) == 0 && len(inm) == 0:
		msg := `send If-Match: "<revision>" with the revision this change starts from`
		if allowNone {
			msg += `, or If-None-Match: * when the cloud holds no save`
		}
		fail(w, http.StatusPreconditionRequired, "precondition_required", msg)
		return store.Expect{}, false
	}
	fail(w, http.StatusBadRequest, "bad_precondition", "send either If-Match or If-None-Match, once")
	return store.Expect{}, false
}

// conflict answers 412 with what the cloud holds now.
func (s *Server) saveError(w http.ResponseWriter, err error) {
	var c *store.Conflict
	if errors.As(err, &c) {
		if c.Current != nil {
			w.Header().Set("ETag", revisionETag(c.Current.Revision))
		}
		writeJSON(w, http.StatusPreconditionFailed, apiError{Error: "precondition_failed",
			Message: "the cloud save has changed since this copy was synced", Current: revisionView(c.Current)})
		return
	}
	if errors.Is(err, store.ErrNotFound) {
		fail(w, http.StatusNotFound, "not_found", "no such save")
		return
	}
	if errors.Is(err, store.ErrStorageFull) {
		w.Header().Set("Retry-After", "3600")
		fail(w, http.StatusInsufficientStorage, "storage_full", "the server's storage for saves is full; your saves stay where they are. Tell the server's admin")
		return
	}
	s.storeFailed(w, err)
}

func (s *Server) quota() store.Quota {
	return store.Quota{Account: s.cfg.SaveQuotaBytes, Total: s.cfg.SaveTotalBytes}
}

func (s *Server) listSaves(w http.ResponseWriter, r *http.Request) {
	set, err := s.store.Saves(r.Context(), caller(r).acc.ID)
	if err != nil {
		s.storeFailed(w, err)
		return
	}
	revs := make([]map[string]any, 0, len(set.Revisions))
	for i := range set.Revisions {
		revs = append(revs, revisionView(&set.Revisions[i]))
	}
	if set.Current != nil {
		w.Header().Set("ETag", revisionETag(set.Current.Revision))
	}
	writeJSON(w, http.StatusOK, map[string]any{"current": revisionView(set.Current), "revisions": revs})
}

// Save downloads running at once. A download holds its whole archive in
// memory until the client has read it, which can take until the 2-minute
// write deadline when the client stalls (the proxy passes a stall straight
// through, with buffering off). So the memory downloads hold is bounded by
// construction: at most maxDownloads archives of at most
// config.MaxSaveBytes (16 MiB) each, 64 MiB in all; at the default
// K2C_RELAY_SAVE_MAX_BYTES (4 MiB), 16 MiB. (A stored archive is never larger
// than the limit was when it was uploaded, and the limit never exceeds
// 16 MiB.)
const (
	maxDownloads           = 4
	maxDownloadsPerAccount = 2
)

// getSave sends the current archive, or a kept revision.
func (s *Server) getSave(w http.ResponseWriter, r *http.Request) {
	var rev int64
	if r.PathValue("rev") != "" {
		n, ok := pathID(r, "rev")
		if !ok {
			fail(w, http.StatusNotFound, "not_found", "no such revision")
			return
		}
		rev = n
	}
	id := caller(r).acc.ID
	if !s.downloads.enter(id) {
		busy(w)
		return
	}
	defer s.downloads.leave(id)
	meta, data, err := s.store.SaveData(r.Context(), id, rev)
	if err != nil {
		s.saveError(w, err)
		return
	}
	h := w.Header()
	h.Set("Content-Type", "application/zip")
	h.Set("Content-Disposition", `attachment; filename="kingdoms-r`+strconv.FormatInt(meta.Revision, 10)+`.k2csave"`)
	h.Set("ETag", revisionETag(meta.Revision))
	h.Set("K2C-Revision", strconv.FormatInt(meta.Revision, 10))
	h.Set("K2C-SHA256", meta.SHA256)
	h.Set("Content-Length", strconv.Itoa(len(data)))
	w.WriteHeader(http.StatusOK)
	if r.Method != http.MethodHead {
		_, _ = w.Write(data)
	}
}

// Uploads being received at once, and how long one archive check may take.
// An upload's body is held in memory from when it is read until it is
// stored, so uploads hold at most maxReceiving bodies of at most
// config.MaxSaveBytes (16 MiB) each, 128 MiB in all (32 MiB at the default
// 4 MiB limit); the two checks running at once add one unpacked file each
// (16 MiB at most) and the JSON reader's buffers.
const (
	maxReceiving           = 8
	maxReceivingPerAccount = 4
	checkTimeout           = 5 * time.Second
)

// readBody reads an upload of at most limit bytes. A body with a known
// length is read into a buffer of exactly that size.
func readBody(w http.ResponseWriter, r *http.Request, limit int64) ([]byte, error) {
	body := http.MaxBytesReader(w, r.Body, limit)
	if r.ContentLength < 0 {
		return io.ReadAll(body)
	}
	data := make([]byte, r.ContentLength)
	if _, err := io.ReadFull(body, data); err != nil {
		return nil, err
	}
	return data, nil
}

func (s *Server) putSave(w http.ResponseWriter, r *http.Request) {
	c := caller(r)
	want, ok := precondition(w, r, true)
	if !ok {
		return
	}
	summary, err := parseSummary(r.Header.Get(SummaryHeader))
	if err != nil {
		fail(w, http.StatusBadRequest, "bad_summary", err.Error())
		return
	}
	if !s.lim.uploadAccount.Allow(strconv.FormatInt(c.acc.ID, 10)) {
		throttled(w, 5*time.Minute, "too many uploads from this account; the saves stay where they are, try again later")
		return
	}
	limit := int64(s.cfg.SaveMaxBytes)
	if r.ContentLength > limit {
		fail(w, http.StatusRequestEntityTooLarge, "too_large", "the archive is larger than this server takes")
		return
	}
	// The body is read first, under a gate of its own that refuses rather
	// than waits; the archive check takes its slot only afterwards, so a
	// sender that stalls holds no check slot.
	if !s.receiving.enter(c.acc.ID) {
		busy(w)
		return
	}
	defer s.receiving.leave(c.acc.ID)
	data, err := readBody(w, r, limit)
	if err != nil {
		var mbe *http.MaxBytesError
		if errors.As(err, &mbe) {
			fail(w, http.StatusRequestEntityTooLarge, "too_large", "the archive is larger than this server takes")
		} else {
			fail(w, http.StatusBadRequest, "bad_request", "the upload could not be read")
		}
		return
	}
	// Two archive checks at a time: a check costs CPU and memory while the
	// files are unpacked and read.
	select {
	case s.uploads <- struct{}{}:
		defer func() { <-s.uploads }()
	case <-time.After(30 * time.Second):
		busy(w)
		return
	case <-r.Context().Done():
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), time.Duration(s.checkTimeout.Load()))
	info, err := savearchive.CheckContext(ctx, data, savearchive.ServerLimits(limit))
	cancel()
	if errors.Is(err, savearchive.ErrTooSlow) {
		s.log.Info("save_refused", "account", c.acc.Name, "reason", "the check took too long")
		fail(w, http.StatusUnprocessableEntity, "archive_too_slow",
			"checking this archive took too long; a save set of this game is checked in a moment")
		return
	}
	if err != nil {
		var refusal *savearchive.Error
		if errors.As(err, &refusal) {
			s.log.Info("save_refused", "account", c.acc.Name, "reason", refusal.Reason)
			fail(w, http.StatusUnprocessableEntity, "invalid_archive", refusal.Reason)
			return
		}
		s.storeFailed(w, err)
		return
	}
	infoJSON, _ := json.Marshal(info)
	if summary == "" {
		// None sent (the site's own "Load from a file" sends none): the
		// global save's own, read during the check. A sent one is kept as is.
		summary = derivedSummary(info.Summary)
	}
	sum := sha256.Sum256(data)
	rev, err := s.store.PutSave(r.Context(), c.acc.ID, want, store.NewRevision{
		Label: c.label(), SHA256: hex.EncodeToString(sum[:]), Info: string(infoJSON), Summary: summary, Data: data,
	}, s.quota())
	if err != nil {
		s.saveError(w, err)
		return
	}
	s.log.Info("save_uploaded", "account", c.acc.Name, "revision", rev.Revision, "bytes", rev.Size, "by", c.label())
	w.Header().Set("ETag", revisionETag(rev.Revision))
	writeJSON(w, http.StatusCreated, revisionView(&rev))
}

func (s *Server) restoreSave(w http.ResponseWriter, r *http.Request) {
	if !readJSON(w, r, &struct{}{}, smallBody, true) {
		return
	}
	c := caller(r)
	n, ok := pathID(r, "rev")
	if !ok {
		fail(w, http.StatusNotFound, "not_found", "no such revision")
		return
	}
	want, ok := precondition(w, r, false)
	if !ok {
		return
	}
	rev, err := s.store.RestoreSave(r.Context(), c.acc.ID, n, want, c.label(), s.quota())
	if err != nil {
		s.saveError(w, err)
		return
	}
	s.log.Info("save_restored", "account", c.acc.Name, "from", n, "revision", rev.Revision, "by", c.label())
	w.Header().Set("ETag", revisionETag(rev.Revision))
	writeJSON(w, http.StatusCreated, revisionView(&rev))
}

func (s *Server) deleteSaves(w http.ResponseWriter, r *http.Request) {
	if !readJSON(w, r, &struct{}{}, smallBody, true) {
		return
	}
	c := caller(r)
	want, ok := precondition(w, r, false)
	if !ok {
		return
	}
	if err := s.store.DeleteSaves(r.Context(), c.acc.ID, want); err != nil {
		s.saveError(w, err)
		return
	}
	s.log.Info("saves_deleted", "account", c.acc.Name, "by", c.label())
	w.WriteHeader(http.StatusNoContent)
}
