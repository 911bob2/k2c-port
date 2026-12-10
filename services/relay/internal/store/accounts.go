// SPDX-License-Identifier: AGPL-3.0-or-later

package store

import (
	"context"
	"database/sql"
	"errors"
	"time"
)

// Lifetimes.
const (
	SessionIdle  = 30 * 24 * time.Hour  // a session ends this long after its last use
	SessionMax   = 180 * 24 * time.Hour // ... and this long after sign-in at the latest
	DeviceIdle   = 180 * 24 * time.Hour // a device link ends this long after its last use
	LinkLifetime = 72 * time.Hour       // one-time links to set a password
	CodeLifetime = 10 * time.Minute     // link codes for the game and the Play page
	touchEvery   = time.Hour            // last use is written at most this often
)

// Roles (docs/services/accounts.md "Roles"): an admin manages the
// accounts and has cloud saves; an external user has cloud saves. No role
// gets game files: the server has none.
const (
	RoleAdmin    = "admin"
	RoleExternal = "external-user"
)

// ValidRole reports whether r is one of the two roles.
func ValidRole(r string) bool { return r == RoleAdmin || r == RoleExternal }

// Who made an account.
const (
	ByRegistration = "registration"
	ByAdmin        = "admin"
	ByCommand      = "command"
)

// Account is one row of accounts.
type Account struct {
	ID          int64
	Name        string
	Role        string
	HasPassword bool
	Password    string // PHC string; empty until set
	Disabled    bool
	Created     time.Time
	Changed     time.Time // zero until a password was set
	CreatedBy   string
}

const accountCols = `id, name, role, coalesce(password, ''), disabled, created, coalesce(changed, 0), created_by`

type scanner interface{ Scan(...any) error }

func scanAccount(r scanner) (Account, error) {
	var a Account
	var disabled int
	var created, changed int64
	if err := r.Scan(&a.ID, &a.Name, &a.Role, &a.Password, &disabled, &created, &changed, &a.CreatedBy); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return a, ErrNotFound
		}
		return a, err
	}
	a.Disabled = disabled != 0
	a.HasPassword = a.Password != ""
	a.Created = time.Unix(created, 0)
	if changed != 0 {
		a.Changed = time.Unix(changed, 0)
	}
	return a, nil
}

// AccountByName finds an account; names compare without regard to case.
func (s *Store) AccountByName(ctx context.Context, name string) (Account, error) {
	return scanAccount(s.db.QueryRowContext(ctx, `SELECT `+accountCols+` FROM accounts WHERE name = ?`, name))
}

// AccountByID finds an account by its number.
func (s *Store) AccountByID(ctx context.Context, id int64) (Account, error) {
	return scanAccount(s.db.QueryRowContext(ctx, `SELECT `+accountCols+` FROM accounts WHERE id = ?`, id))
}

// AccountRow is an account as the Users page lists it: the account and what
// it holds.
type AccountRow struct {
	Account
	Sessions  int       // live browser sessions
	Devices   int       // linked games and Play pages
	Revisions int       // kept save revisions
	SaveBytes int64     // their bytes together
	LastUsed  time.Time // the latest last use of a session or device (to the hour); zero if none
}

// Accounts lists every account by name, with what it holds.
func (s *Store) Accounts(ctx context.Context) ([]AccountRow, error) {
	now := s.now()
	rows, err := s.db.QueryContext(ctx, `SELECT a.id, a.name, a.role, coalesce(a.password, ''), a.disabled, a.created, coalesce(a.changed, 0), a.created_by,
		(SELECT count(*) FROM sessions WHERE account_id = a.id AND expires > ?),
		(SELECT count(*) FROM devices WHERE account_id = a.id),
		(SELECT count(*) FROM save_revisions WHERE account_id = a.id),
		(SELECT coalesce(sum(size), 0) FROM save_revisions WHERE account_id = a.id),
		max(coalesce((SELECT max(last_used) FROM sessions WHERE account_id = a.id), 0),
		    coalesce((SELECT max(last_used) FROM devices WHERE account_id = a.id), 0))
		FROM accounts a ORDER BY a.name`, now)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []AccountRow
	for rows.Next() {
		var r AccountRow
		var disabled int
		var created, changed, last int64
		if err := rows.Scan(&r.ID, &r.Name, &r.Role, &r.Password, &disabled, &created, &changed, &r.CreatedBy,
			&r.Sessions, &r.Devices, &r.Revisions, &r.SaveBytes, &last); err != nil {
			return nil, err
		}
		r.Disabled = disabled != 0
		r.HasPassword = r.Password != ""
		r.Password = "" // a list never carries hashes
		r.Created = time.Unix(created, 0)
		if changed != 0 {
			r.Changed = time.Unix(changed, 0)
		}
		if last != 0 {
			r.LastUsed = time.Unix(last, 0)
		}
		out = append(out, r)
	}
	return out, rows.Err()
}

// AccountRowByID is one row of Accounts.
func (s *Store) AccountRowByID(ctx context.Context, id int64) (AccountRow, error) {
	list, err := s.Accounts(ctx)
	if err != nil {
		return AccountRow{}, err
	}
	for _, r := range list {
		if r.ID == id {
			return r, nil
		}
	}
	return AccountRow{}, ErrNotFound
}

// CountAccounts counts every account.
func (s *Store) CountAccounts(ctx context.Context) (int, error) {
	var n int
	err := s.db.QueryRowContext(ctx, `SELECT count(*) FROM accounts`).Scan(&n)
	return n, err
}

func countIn(ctx context.Context, tx *sql.Tx) (int, error) {
	var n int
	err := tx.QueryRowContext(ctx, `SELECT count(*) FROM accounts`).Scan(&n)
	return n, err
}

// Register makes an external user with a password and opens its first
// session, in one transaction: a visitor's own registration. maxAccounts > 0
// refuses an account past that many (ErrFull). A taken name is ErrExists.
func (s *Store) Register(ctx context.Context, name, passwordHash string, maxAccounts int, sess NewSession) (Account, Session, error) {
	now := s.now()
	var acc Account
	var out Session
	err := s.tx(ctx, func(tx *sql.Tx) error {
		if maxAccounts > 0 {
			n, err := countIn(ctx, tx)
			if err != nil {
				return err
			}
			if n >= maxAccounts {
				return ErrFull
			}
		}
		res, err := tx.ExecContext(ctx, `INSERT INTO accounts (name, role, password, created, changed, created_by)
			VALUES (?, ?, ?, ?, ?, ?)`, name, RoleExternal, passwordHash, now, now, ByRegistration)
		if isUnique(err) {
			return ErrExists
		}
		if err != nil {
			return err
		}
		id, _ := res.LastInsertId()
		if acc, err = scanAccount(tx.QueryRowContext(ctx, `SELECT `+accountCols+` FROM accounts WHERE id = ?`, id)); err != nil {
			return err
		}
		out, err = insertSession(ctx, tx, id, sess, now)
		return err
	})
	return acc, out, err
}

// CreateAccount makes an account without a password and a one-time link to
// set it (an admin's "Create", or the bootstrap command). The person sets
// their own password through the link, so no password passes through anyone
// else's hands.
func (s *Store) CreateAccount(ctx context.Context, name, role, by string, tokenHash []byte, maxAccounts int) (Account, time.Time, error) {
	now := s.now()
	expires := now + int64(LinkLifetime/time.Second)
	var acc Account
	err := s.tx(ctx, func(tx *sql.Tx) error {
		if maxAccounts > 0 {
			n, err := countIn(ctx, tx)
			if err != nil {
				return err
			}
			if n >= maxAccounts {
				return ErrFull
			}
		}
		if by == ByCommand {
			var admins int
			if err := tx.QueryRowContext(ctx, `SELECT count(*) FROM accounts WHERE role = 'admin'`).Scan(&admins); err != nil {
				return err
			}
			if admins > 0 {
				return ErrAdminExists
			}
		}
		res, err := tx.ExecContext(ctx, `INSERT INTO accounts (name, role, created, created_by) VALUES (?, ?, ?, ?)`,
			name, role, now, by)
		if isUnique(err) {
			return ErrExists
		}
		if err != nil {
			return err
		}
		id, _ := res.LastInsertId()
		if acc, err = scanAccount(tx.QueryRowContext(ctx, `SELECT `+accountCols+` FROM accounts WHERE id = ?`, id)); err != nil {
			return err
		}
		return putLink(ctx, tx, id, "setup", tokenHash, now, expires)
	})
	return acc, time.Unix(expires, 0), err
}

// ResetAccount is an admin's password reset: the password is removed (the
// old one stops working at once), every session, device link and link code
// ends, and a one-time link to set a new password replaces any earlier link.
// A disabled account is ErrDisabled.
func (s *Store) ResetAccount(ctx context.Context, accountID int64, tokenHash []byte) (Account, time.Time, error) {
	now := s.now()
	expires := now + int64(LinkLifetime/time.Second)
	var acc Account
	err := s.tx(ctx, func(tx *sql.Tx) error {
		a, err := scanAccount(tx.QueryRowContext(ctx, `SELECT `+accountCols+` FROM accounts WHERE id = ?`, accountID))
		if err != nil {
			return err
		}
		if a.Disabled {
			return ErrDisabled
		}
		kind := "reset"
		if !a.HasPassword && a.Changed.IsZero() {
			kind = "setup"
		}
		if _, err := tx.ExecContext(ctx, `UPDATE accounts SET password = NULL WHERE id = ?`, accountID); err != nil {
			return err
		}
		if err := endAll(ctx, tx, accountID, 0); err != nil {
			return err
		}
		a.Password, a.HasPassword = "", false
		acc = a
		return putLink(ctx, tx, accountID, kind, tokenHash, now, expires)
	})
	return acc, time.Unix(expires, 0), err
}

func putLink(ctx context.Context, tx *sql.Tx, accountID int64, kind string, hash []byte, now, expires int64) error {
	if _, err := tx.ExecContext(ctx, `DELETE FROM links WHERE account_id = ?`, accountID); err != nil {
		return err
	}
	_, err := tx.ExecContext(ctx, `INSERT INTO links (hash, account_id, kind, created, expires) VALUES (?, ?, ?, ?, ?)`,
		hash, accountID, kind, now, expires)
	return err
}

// LinkInfo describes a live one-time link.
type LinkInfo struct {
	Account Account
	Kind    string
	Expires time.Time
}

// Link looks up a live link by its token hash (expired, used and unknown
// links are all ErrNotFound). A disabled account's links are not live.
func (s *Store) Link(ctx context.Context, tokenHash []byte) (LinkInfo, error) {
	var li LinkInfo
	var id, expires int64
	err := s.db.QueryRowContext(ctx, `SELECT l.account_id, l.kind, l.expires FROM links l
		JOIN accounts a ON a.id = l.account_id
		WHERE l.hash = ? AND l.expires > ? AND a.disabled = 0`, tokenHash, s.now()).Scan(&id, &li.Kind, &expires)
	if errors.Is(err, sql.ErrNoRows) {
		return li, ErrNotFound
	}
	if err != nil {
		return li, err
	}
	li.Expires = time.Unix(expires, 0)
	li.Account, err = s.AccountByID(ctx, id)
	return li, err
}

// RedeemLink uses a link once: it sets the password, ends every session,
// device link and link code of the account, and opens a new session. Of two
// concurrent redemptions of one link, exactly one succeeds; the other gets
// ErrNotFound. seenPassword is the account's password hash when the link was
// looked up ("" for none): if the password changed since, the link is not
// used and the result is ErrNotFound.
func (s *Store) RedeemLink(ctx context.Context, tokenHash []byte, seenPassword, passwordHash string, sess NewSession) (Account, Session, error) {
	now := s.now()
	var acc Account
	var out Session
	err := s.tx(ctx, func(tx *sql.Tx) error {
		var id int64
		var kind string
		err := tx.QueryRowContext(ctx, `DELETE FROM links WHERE hash = ? AND expires > ?
			AND account_id IN (SELECT id FROM accounts WHERE disabled = 0 AND coalesce(password, '') = ?)
			RETURNING account_id, kind`, tokenHash, now, seenPassword).Scan(&id, &kind)
		if errors.Is(err, sql.ErrNoRows) {
			return ErrNotFound
		}
		if err != nil {
			return err
		}
		if _, err := tx.ExecContext(ctx, `UPDATE accounts SET password = ?, changed = ? WHERE id = ?`, passwordHash, now, id); err != nil {
			return err
		}
		if err := endAll(ctx, tx, id, 0); err != nil {
			return err
		}
		acc, err = scanAccount(tx.QueryRowContext(ctx, `SELECT `+accountCols+` FROM accounts WHERE id = ?`, id))
		if err != nil {
			return err
		}
		out, err = insertSession(ctx, tx, id, sess, now)
		return err
	})
	return acc, out, err
}

// endAll ends every session (except keep, when not 0), every device link
// and the link code of an account.
func endAll(ctx context.Context, tx *sql.Tx, accountID, keep int64) error {
	if _, err := tx.ExecContext(ctx, `DELETE FROM sessions WHERE account_id = ? AND id <> ?`, accountID, keep); err != nil {
		return err
	}
	if _, err := tx.ExecContext(ctx, `DELETE FROM devices WHERE account_id = ?`, accountID); err != nil {
		return err
	}
	_, err := tx.ExecContext(ctx, `DELETE FROM link_codes WHERE account_id = ?`, accountID)
	return err
}

// SetPassword stores a new password hash and ends every other session,
// every device link and the link code (a password change). It changes only
// an enabled account that still has oldHash, the hash the caller checked the
// current password against; otherwise it is ErrNotFound and nothing changes.
// The session kept gets a new token (keepHash), so a copy of the old cookie
// stops working too. Pending one-time links end.
func (s *Store) SetPassword(ctx context.Context, accountID int64, oldHash, passwordHash string, keepSession int64, keepHash []byte) error {
	now := s.now()
	return s.tx(ctx, func(tx *sql.Tx) error {
		res, err := tx.ExecContext(ctx, `UPDATE accounts SET password = ?, changed = ? WHERE id = ? AND disabled = 0
			AND coalesce(password, '') = ?`, passwordHash, now, accountID, oldHash)
		if err != nil {
			return err
		}
		if n, _ := res.RowsAffected(); n == 0 {
			return ErrNotFound
		}
		if keepSession != 0 {
			res, err := tx.ExecContext(ctx, `UPDATE sessions SET hash = ? WHERE id = ? AND account_id = ? AND expires > ?`,
				keepHash, keepSession, accountID, now)
			if err != nil {
				return err
			}
			if n, _ := res.RowsAffected(); n == 0 {
				return ErrNotFound
			}
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM links WHERE account_id = ?`, accountID); err != nil {
			return err
		}
		return endAll(ctx, tx, accountID, keepSession)
	})
}

// lastAdmin is ErrLastAdmin when the account is an enabled admin and no
// other enabled admin exists (inside the transaction that would change it).
func lastAdmin(ctx context.Context, tx *sql.Tx, accountID int64) error {
	var target, others int
	err := tx.QueryRowContext(ctx, `SELECT
		(SELECT count(*) FROM accounts WHERE id = ? AND role = 'admin' AND disabled = 0),
		(SELECT count(*) FROM accounts WHERE id <> ? AND role = 'admin' AND disabled = 0)`,
		accountID, accountID).Scan(&target, &others)
	if err != nil {
		return err
	}
	if target == 1 && others == 0 {
		return ErrLastAdmin
	}
	return nil
}

// RehashPassword replaces a hash made with older parameters, if the
// password is still the one that was checked.
func (s *Store) RehashPassword(ctx context.Context, accountID int64, oldHash, newHash string) error {
	_, err := s.db.ExecContext(ctx, `UPDATE accounts SET password = ? WHERE id = ? AND password = ?`, newHash, accountID, oldHash)
	return err
}

// SetDisabled disables or enables an account. Disabling ends every session,
// device link, link code and pending link at once. The last enabled admin
// cannot be disabled (ErrLastAdmin).
func (s *Store) SetDisabled(ctx context.Context, accountID int64, disabled bool) error {
	return s.tx(ctx, func(tx *sql.Tx) error {
		v := 0
		if disabled {
			v = 1
			if err := lastAdmin(ctx, tx, accountID); err != nil {
				return err
			}
		}
		res, err := tx.ExecContext(ctx, `UPDATE accounts SET disabled = ? WHERE id = ?`, v, accountID)
		if err != nil {
			return err
		}
		if n, _ := res.RowsAffected(); n == 0 {
			return ErrNotFound
		}
		if !disabled {
			return nil
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM links WHERE account_id = ?`, accountID); err != nil {
			return err
		}
		return endAll(ctx, tx, accountID, 0)
	})
}

// SetRole changes an account's role and ends its sessions and device links
// (a role change signs the account out everywhere). Making the
// last enabled admin an external user is ErrLastAdmin.
func (s *Store) SetRole(ctx context.Context, accountID int64, role string) error {
	if !ValidRole(role) {
		return errors.New("the role is admin or external-user")
	}
	return s.tx(ctx, func(tx *sql.Tx) error {
		a, err := scanAccount(tx.QueryRowContext(ctx, `SELECT `+accountCols+` FROM accounts WHERE id = ?`, accountID))
		if err != nil {
			return err
		}
		if a.Role == role {
			return nil
		}
		if role != RoleAdmin {
			if err := lastAdmin(ctx, tx, accountID); err != nil {
				return err
			}
		}
		if _, err := tx.ExecContext(ctx, `UPDATE accounts SET role = ? WHERE id = ?`, role, accountID); err != nil {
			return err
		}
		return endAll(ctx, tx, accountID, 0)
	})
}

// EndEverywhere ends every session, device link and link code of an
// account (an admin's "Sign out everywhere").
func (s *Store) EndEverywhere(ctx context.Context, accountID int64) error {
	return s.tx(ctx, func(tx *sql.Tx) error {
		var n int
		if err := tx.QueryRowContext(ctx, `SELECT count(*) FROM accounts WHERE id = ?`, accountID).Scan(&n); err != nil {
			return err
		}
		if n == 0 {
			return ErrNotFound
		}
		return endAll(ctx, tx, accountID, 0)
	})
}

// DeleteAccount removes an account and everything it holds: sessions,
// devices, links, link codes and every save revision (the foreign keys
// cascade; secure delete overwrites the freed pages). The last enabled admin
// cannot be deleted (ErrLastAdmin). verifiedHash, when not empty, must still
// be the account's password hash (a person deleting their own account after
// typing the password); otherwise the result is ErrNotFound.
func (s *Store) DeleteAccount(ctx context.Context, accountID int64, verifiedHash string) error {
	return s.tx(ctx, func(tx *sql.Tx) error {
		if err := lastAdmin(ctx, tx, accountID); err != nil {
			return err
		}
		q, args := `DELETE FROM accounts WHERE id = ?`, []any{accountID}
		if verifiedHash != "" {
			q += ` AND password = ? AND disabled = 0`
			args = append(args, verifiedHash)
		}
		res, err := tx.ExecContext(ctx, q, args...)
		if err != nil {
			return err
		}
		if n, _ := res.RowsAffected(); n == 0 {
			return ErrNotFound
		}
		return nil
	})
}

// EnabledAdmins counts the admin accounts that can sign in.
func (s *Store) EnabledAdmins(ctx context.Context) (int, error) {
	var n int
	err := s.db.QueryRowContext(ctx, `SELECT count(*) FROM accounts WHERE role = 'admin' AND disabled = 0`).Scan(&n)
	return n, err
}
