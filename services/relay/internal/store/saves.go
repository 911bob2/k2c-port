// SPDX-License-Identifier: AGPL-3.0-or-later

package store

import (
	"context"
	"database/sql"
	"errors"
	"time"
)

// KeepRevisions is how many revisions of a save set are kept at most.
const KeepRevisions = 10

// Quota bounds the bytes of saves kept. Account is the most one account's
// kept revisions may hold together: past it the oldest revisions other than
// the current one are dropped (never the current one; the server takes no
// archive larger than this). Total is the most every account's saves may hold
// together: an upload past it is refused with ErrStorageFull. 0 means no
// bound.
type Quota struct {
	Account int64
	Total   int64
}

// Revision describes one stored copy of a save set (without its bytes).
type Revision struct {
	Revision int64
	Created  time.Time
	Label    string
	Size     int64
	SHA256   string
	Info     string // JSON
	Summary  string // JSON or ""
}

// SaveSet is an account's cloud save: the current revision (nil when there
// is none) and the kept revisions, newest first.
type SaveSet struct {
	Current   *Revision
	Revisions []Revision
}

// Conflict is returned (as an error wrapping ErrConflict) when the cloud is
// not at the revision the caller expected. Current is nil when the cloud
// holds no save.
type Conflict struct{ Current *Revision }

func (c *Conflict) Error() string { return ErrConflict.Error() }
func (c *Conflict) Unwrap() error { return ErrConflict }

// Expect is the precondition of a change: the revision the caller saw as
// current, or None for "the cloud holds no save".
type Expect struct {
	None     bool
	Revision int64
}

const revisionCols = `revision, created, label, size, sha256, info, coalesce(summary, '')`

func scanRevision(r scanner) (Revision, error) {
	var x Revision
	var c int64
	if err := r.Scan(&x.Revision, &c, &x.Label, &x.Size, &x.SHA256, &x.Info, &x.Summary); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return x, ErrNotFound
		}
		return x, err
	}
	x.Created = time.Unix(c, 0)
	return x, nil
}

type querier interface {
	QueryRowContext(ctx context.Context, query string, args ...any) *sql.Row
	QueryContext(ctx context.Context, query string, args ...any) (*sql.Rows, error)
}

func current(ctx context.Context, q querier, accountID int64) (*Revision, int64, error) {
	var cur sql.NullInt64
	var last int64
	err := q.QueryRowContext(ctx, `SELECT current, last_revision FROM save_sets WHERE account_id = ?`, accountID).Scan(&cur, &last)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, 0, nil
	}
	if err != nil || !cur.Valid {
		return nil, last, err
	}
	r, err := scanRevision(q.QueryRowContext(ctx, `SELECT `+revisionCols+` FROM save_revisions
		WHERE account_id = ? AND revision = ?`, accountID, cur.Int64))
	if err != nil {
		return nil, last, err
	}
	return &r, last, nil
}

// Saves returns an account's save set.
func (s *Store) Saves(ctx context.Context, accountID int64) (SaveSet, error) {
	var set SaveSet
	cur, _, err := current(ctx, s.db, accountID)
	if err != nil {
		return set, err
	}
	set.Current = cur
	rows, err := s.db.QueryContext(ctx, `SELECT `+revisionCols+` FROM save_revisions WHERE account_id = ?
		ORDER BY revision DESC`, accountID)
	if err != nil {
		return set, err
	}
	defer rows.Close()
	for rows.Next() {
		r, err := scanRevision(rows)
		if err != nil {
			return set, err
		}
		set.Revisions = append(set.Revisions, r)
	}
	return set, rows.Err()
}

// SaveData returns one revision with its bytes (0 = the current one).
func (s *Store) SaveData(ctx context.Context, accountID, revision int64) (Revision, []byte, error) {
	if revision == 0 {
		cur, _, err := current(ctx, s.db, accountID)
		if err != nil {
			return Revision{}, nil, err
		}
		if cur == nil {
			return Revision{}, nil, ErrNotFound
		}
		revision = cur.Revision
	}
	var data []byte
	r, err := scanRevisionData(s.db.QueryRowContext(ctx, `SELECT `+revisionCols+`, data FROM save_revisions
		WHERE account_id = ? AND revision = ?`, accountID, revision), &data)
	return r, data, err
}

func scanRevisionData(row *sql.Row, data *[]byte) (Revision, error) {
	var x Revision
	var c int64
	if err := row.Scan(&x.Revision, &c, &x.Label, &x.Size, &x.SHA256, &x.Info, &x.Summary, data); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return x, ErrNotFound
		}
		return x, err
	}
	x.Created = time.Unix(c, 0)
	return x, nil
}

func check(cur *Revision, want Expect) error {
	switch {
	case want.None && cur == nil:
		return nil
	case !want.None && cur != nil && cur.Revision == want.Revision:
		return nil
	}
	return &Conflict{Current: cur}
}

// NewRevision is an upload that passed the archive checks.
type NewRevision struct {
	Label   string
	SHA256  string
	Info    string
	Summary string // "" for none
	Data    []byte
}

// PutSave stores a new revision if the cloud is at want, keeps the newest
// KeepRevisions and returns the new one. Two uploads from one revision:
// exactly one succeeds, the other gets a *Conflict.
func (s *Store) PutSave(ctx context.Context, accountID int64, want Expect, n NewRevision, quota Quota) (Revision, error) {
	var out Revision
	err := s.tx(ctx, func(tx *sql.Tx) error {
		cur, last, err := current(ctx, tx, accountID)
		if err != nil {
			return err
		}
		if err := check(cur, want); err != nil {
			return err
		}
		out, err = addRevision(ctx, tx, accountID, last, s.now(), n, quota)
		return err
	})
	return out, err
}

func addRevision(ctx context.Context, tx *sql.Tx, accountID, last, now int64, n NewRevision, quota Quota) (Revision, error) {
	rev := last + 1
	if _, err := tx.ExecContext(ctx, `INSERT INTO save_sets (account_id, last_revision, current) VALUES (?, ?, ?)
		ON CONFLICT (account_id) DO UPDATE SET last_revision = excluded.last_revision, current = excluded.current`,
		accountID, rev, rev); err != nil {
		return Revision{}, err
	}
	var summary any
	if n.Summary != "" {
		summary = n.Summary
	}
	if _, err := tx.ExecContext(ctx, `INSERT INTO save_revisions (account_id, revision, created, label, size, sha256, info, summary, data)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`, accountID, rev, now, n.Label, len(n.Data), n.SHA256, n.Info, summary, n.Data); err != nil {
		return Revision{}, err
	}
	if _, err := tx.ExecContext(ctx, `DELETE FROM save_revisions WHERE account_id = ? AND revision <= ?`,
		accountID, rev-KeepRevisions); err != nil {
		return Revision{}, err
	}
	if quota.Account > 0 {
		// The oldest go first until the account's revisions fit; the new
		// one stays whatever its size.
		for {
			var used int64
			if err := tx.QueryRowContext(ctx, `SELECT coalesce(sum(size), 0) FROM save_revisions WHERE account_id = ?`,
				accountID).Scan(&used); err != nil {
				return Revision{}, err
			}
			if used <= quota.Account {
				break
			}
			res, err := tx.ExecContext(ctx, `DELETE FROM save_revisions WHERE account_id = ? AND revision =
				(SELECT min(revision) FROM save_revisions WHERE account_id = ? AND revision <> ?)`, accountID, accountID, rev)
			if err != nil {
				return Revision{}, err
			}
			if n, _ := res.RowsAffected(); n == 0 {
				break
			}
		}
	}
	if quota.Total > 0 {
		var all int64
		if err := tx.QueryRowContext(ctx, `SELECT coalesce(sum(size), 0) FROM save_revisions`).Scan(&all); err != nil {
			return Revision{}, err
		}
		if all > quota.Total {
			return Revision{}, ErrStorageFull
		}
	}
	return scanRevision(tx.QueryRowContext(ctx, `SELECT `+revisionCols+` FROM save_revisions WHERE account_id = ? AND revision = ?`,
		accountID, rev))
}

// RestoreSave makes a kept revision current again, as a new revision with
// the same bytes, if the cloud is at want.
func (s *Store) RestoreSave(ctx context.Context, accountID, revision int64, want Expect, label string, quota Quota) (Revision, error) {
	var out Revision
	err := s.tx(ctx, func(tx *sql.Tx) error {
		cur, last, err := current(ctx, tx, accountID)
		if err != nil {
			return err
		}
		if err := check(cur, want); err != nil {
			return err
		}
		var data []byte
		old, err := scanRevisionData(tx.QueryRowContext(ctx, `SELECT `+revisionCols+`, data FROM save_revisions
			WHERE account_id = ? AND revision = ?`, accountID, revision), &data)
		if err != nil {
			return err
		}
		out, err = addRevision(ctx, tx, accountID, last, s.now(), NewRevision{
			Label: label, SHA256: old.SHA256, Info: old.Info, Summary: old.Summary, Data: data,
		}, quota)
		return err
	})
	return out, err
}

// DeleteSaves removes every revision of an account's save set if the cloud
// is at want. Revision numbers carry on from where they were afterwards, so
// a number never names two different saves.
func (s *Store) DeleteSaves(ctx context.Context, accountID int64, want Expect) error {
	return s.tx(ctx, func(tx *sql.Tx) error {
		cur, _, err := current(ctx, tx, accountID)
		if err != nil {
			return err
		}
		if err := check(cur, want); err != nil {
			return err
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM save_revisions WHERE account_id = ?`, accountID); err != nil {
			return err
		}
		_, err = tx.ExecContext(ctx, `UPDATE save_sets SET current = NULL WHERE account_id = ?`, accountID)
		return err
	})
}

// Usage is what one account's saves hold.
type Usage struct {
	Revisions int
	Bytes     int64
}

// SaveUsage counts an account's kept revisions and their bytes.
func (s *Store) SaveUsage(ctx context.Context, accountID int64) (Usage, error) {
	var u Usage
	err := s.db.QueryRowContext(ctx, `SELECT count(*), coalesce(sum(size), 0) FROM save_revisions WHERE account_id = ?`,
		accountID).Scan(&u.Revisions, &u.Bytes)
	return u, err
}
