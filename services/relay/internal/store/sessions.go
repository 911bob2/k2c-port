// SPDX-License-Identifier: AGPL-3.0-or-later

package store

import (
	"context"
	"database/sql"
	"errors"
	"time"
)

// NewSession is what a new session records about where it was opened.
type NewSession struct {
	Hash  []byte // SHA-256 of the cookie's token
	Label string // browser and system
}

// Session is one row of sessions.
type Session struct {
	ID       int64
	Account  int64
	Created  time.Time
	LastUsed time.Time
	Expires  time.Time
	Label    string
}

const sessionCols = `id, account_id, created, last_used, expires, label`

func scanSession(r scanner) (Session, error) {
	var x Session
	var c, l, e int64
	if err := r.Scan(&x.ID, &x.Account, &c, &l, &e, &x.Label); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return x, ErrNotFound
		}
		return x, err
	}
	x.Created, x.LastUsed, x.Expires = time.Unix(c, 0), time.Unix(l, 0), time.Unix(e, 0)
	return x, nil
}

func sessionExpiry(created, now int64) int64 {
	return min(now+int64(SessionIdle/time.Second), created+int64(SessionMax/time.Second))
}

func insertSession(ctx context.Context, tx *sql.Tx, accountID int64, n NewSession, now int64) (Session, error) {
	res, err := tx.ExecContext(ctx, `INSERT INTO sessions (hash, account_id, created, last_used, expires, label)
		VALUES (?, ?, ?, ?, ?, ?)`, n.Hash, accountID, now, now, sessionExpiry(now, now), n.Label)
	if err != nil {
		return Session{}, err
	}
	id, _ := res.LastInsertId()
	return scanSession(tx.QueryRowContext(ctx, `SELECT `+sessionCols+` FROM sessions WHERE id = ?`, id))
}

// CreateSession opens a session for an account after a successful sign-in,
// but only if the account still has verifiedHash (the password hash the
// sign-in checked) and is enabled. Checking a password takes a while; a
// password change or a disable in that time makes this ErrNotFound, and the
// sign-in fails. The check and the insert are one transaction, which holds
// the write lock from its start (BEGIN IMMEDIATE).
func (s *Store) CreateSession(ctx context.Context, accountID int64, verifiedHash string, n NewSession) (Session, error) {
	var out Session
	err := s.tx(ctx, func(tx *sql.Tx) error {
		if err := stillValid(ctx, tx, accountID, verifiedHash); err != nil {
			return err
		}
		var err error
		out, err = insertSession(ctx, tx, accountID, n, s.now())
		return err
	})
	return out, err
}

// stillValid is ErrNotFound unless the account is enabled and has exactly
// the password hash given ("" for none).
func stillValid(ctx context.Context, tx *sql.Tx, accountID int64, passwordHash string) error {
	var n int
	if err := tx.QueryRowContext(ctx, `SELECT count(*) FROM accounts WHERE id = ? AND disabled = 0
		AND coalesce(password, '') = ?`, accountID, passwordHash).Scan(&n); err != nil {
		return err
	}
	if n != 1 {
		return ErrNotFound
	}
	return nil
}

// SessionByHash returns a live session and its account. An expired session,
// or one of a disabled account, is ErrNotFound. The session's last use is
// brought forward (at most once an hour); refreshed reports when that
// happened, so the caller can renew the cookie.
func (s *Store) SessionByHash(ctx context.Context, hash []byte) (sess Session, acc Account, refreshed bool, err error) {
	now := s.now()
	sess, err = scanSession(s.db.QueryRowContext(ctx, `SELECT `+sessionCols+` FROM sessions WHERE hash = ? AND expires > ?`, hash, now))
	if err != nil {
		return
	}
	acc, err = s.AccountByID(ctx, sess.Account)
	if err != nil {
		return
	}
	if acc.Disabled {
		err = ErrNotFound
		return
	}
	if now-sess.LastUsed.Unix() >= int64(touchEvery/time.Second) {
		e := sessionExpiry(sess.Created.Unix(), now)
		if _, err = s.db.ExecContext(ctx, `UPDATE sessions SET last_used = ?, expires = ? WHERE id = ?`, now, e, sess.ID); err != nil {
			return
		}
		sess.LastUsed, sess.Expires = time.Unix(now, 0), time.Unix(e, 0)
		refreshed = true
	}
	return
}

// Sessions lists an account's live sessions, newest use first.
func (s *Store) Sessions(ctx context.Context, accountID int64) ([]Session, error) {
	rows, err := s.db.QueryContext(ctx, `SELECT `+sessionCols+` FROM sessions WHERE account_id = ? AND expires > ?
		ORDER BY last_used DESC, id DESC`, accountID, s.now())
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []Session
	for rows.Next() {
		x, err := scanSession(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, x)
	}
	return out, rows.Err()
}

// EndSession ends one session of an account (ErrNotFound if the account has
// no such session).
func (s *Store) EndSession(ctx context.Context, accountID, id int64) error {
	res, err := s.db.ExecContext(ctx, `DELETE FROM sessions WHERE id = ? AND account_id = ?`, id, accountID)
	if err != nil {
		return err
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return ErrNotFound
	}
	return nil
}

// Device is one row of devices.
type Device struct {
	ID       int64
	Account  int64
	Name     string
	Created  time.Time
	LastUsed time.Time
}

const deviceCols = `id, account_id, name, created, last_used`

func scanDevice(r scanner) (Device, error) {
	var d Device
	var c, l int64
	if err := r.Scan(&d.ID, &d.Account, &d.Name, &c, &l); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return d, ErrNotFound
		}
		return d, err
	}
	d.Created, d.LastUsed = time.Unix(c, 0), time.Unix(l, 0)
	return d, nil
}

// SetLinkCode stores the hash of a new link code for an account, replacing
// any code it had (one active code per account).
func (s *Store) SetLinkCode(ctx context.Context, accountID int64, hash []byte) (time.Time, error) {
	now := s.now()
	expires := now + int64(CodeLifetime/time.Second)
	err := s.tx(ctx, func(tx *sql.Tx) error {
		_, err := tx.ExecContext(ctx, `INSERT INTO link_codes (account_id, hash, created, expires) VALUES (?, ?, ?, ?)
			ON CONFLICT (account_id) DO UPDATE SET hash = excluded.hash, created = excluded.created, expires = excluded.expires`,
			accountID, hash, now, expires)
		if isUnique(err) {
			return ErrExists // the same code is live for another account; the caller draws again
		}
		return err
	})
	return time.Unix(expires, 0), err
}

// CancelLinkCode removes an account's link code.
func (s *Store) CancelLinkCode(ctx context.Context, accountID int64) error {
	_, err := s.db.ExecContext(ctx, `DELETE FROM link_codes WHERE account_id = ?`, accountID)
	return err
}

// RedeemLinkCode uses a link code once and links a device to its account.
// Unknown, used and expired codes, and codes of a disabled account, are
// ErrNotFound.
func (s *Store) RedeemLinkCode(ctx context.Context, codeHash, deviceHash []byte, deviceName string) (Account, Device, error) {
	now := s.now()
	var acc Account
	var dev Device
	err := s.tx(ctx, func(tx *sql.Tx) error {
		var id int64
		err := tx.QueryRowContext(ctx, `DELETE FROM link_codes WHERE hash = ? AND expires > ?
			AND account_id IN (SELECT id FROM accounts WHERE disabled = 0)
			RETURNING account_id`, codeHash, now).Scan(&id)
		if errors.Is(err, sql.ErrNoRows) {
			return ErrNotFound
		}
		if err != nil {
			return err
		}
		res, err := tx.ExecContext(ctx, `INSERT INTO devices (hash, account_id, name, created, last_used) VALUES (?, ?, ?, ?, ?)`,
			deviceHash, id, deviceName, now, now)
		if err != nil {
			return err
		}
		devID, _ := res.LastInsertId()
		if dev, err = scanDevice(tx.QueryRowContext(ctx, `SELECT `+deviceCols+` FROM devices WHERE id = ?`, devID)); err != nil {
			return err
		}
		acc, err = scanAccount(tx.QueryRowContext(ctx, `SELECT `+accountCols+` FROM accounts WHERE id = ?`, id))
		return err
	})
	return acc, dev, err
}

// DeviceByHash returns a linked device and its account; a disabled account's
// devices are ErrNotFound. Last use is written at most once an hour.
func (s *Store) DeviceByHash(ctx context.Context, hash []byte) (Device, Account, error) {
	now := s.now()
	d, err := scanDevice(s.db.QueryRowContext(ctx, `SELECT `+deviceCols+` FROM devices WHERE hash = ? AND last_used > ?`,
		hash, now-int64(DeviceIdle/time.Second)))
	if err != nil {
		return d, Account{}, err
	}
	acc, err := s.AccountByID(ctx, d.Account)
	if err != nil {
		return d, acc, err
	}
	if acc.Disabled {
		return d, acc, ErrNotFound
	}
	if now-d.LastUsed.Unix() >= int64(touchEvery/time.Second) {
		if _, err := s.db.ExecContext(ctx, `UPDATE devices SET last_used = ? WHERE id = ?`, now, d.ID); err != nil {
			return d, acc, err
		}
		d.LastUsed = time.Unix(now, 0)
	}
	return d, acc, nil
}

// Devices lists an account's linked devices, newest use first.
func (s *Store) Devices(ctx context.Context, accountID int64) ([]Device, error) {
	rows, err := s.db.QueryContext(ctx, `SELECT `+deviceCols+` FROM devices WHERE account_id = ? ORDER BY last_used DESC, id DESC`, accountID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []Device
	for rows.Next() {
		d, err := scanDevice(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, d)
	}
	return out, rows.Err()
}

// EndDevice unlinks one device of an account.
func (s *Store) EndDevice(ctx context.Context, accountID, id int64) error {
	res, err := s.db.ExecContext(ctx, `DELETE FROM devices WHERE id = ? AND account_id = ?`, id, accountID)
	if err != nil {
		return err
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return ErrNotFound
	}
	return nil
}

// EndDeviceByID unlinks a device by its own token (the device signing itself
// out); ErrNotFound when it is gone already.
func (s *Store) EndDeviceByID(ctx context.Context, id int64) error {
	res, err := s.db.ExecContext(ctx, `DELETE FROM devices WHERE id = ?`, id)
	if err != nil {
		return err
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return ErrNotFound
	}
	return nil
}
