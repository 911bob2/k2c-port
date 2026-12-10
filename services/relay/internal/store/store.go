// SPDX-License-Identifier: AGPL-3.0-or-later

// Package store keeps the optional accounts (docs/services/accounts.md): accounts,
// sessions, linked devices, one-time links, link codes, one setting and the
// cloud saves, in one SQLite file in the data folder (modernc.org/sqlite: pure
// Go, so the static build stays). WAL journal, foreign keys on, secure delete
// on (a deleted save or account is overwritten, not left in free pages),
// parameterised statements only, schema migrations recorded in a table, file
// mode 0600.
//
// Secrets are never stored: session cookies, device tokens, one-time links and
// link codes are kept as SHA-256 hashes; passwords as argon2id hashes
// (internal/password). Nothing else about a person is kept: no e-mail, no
// address, no analytics.
package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	_ "modernc.org/sqlite" // registers the "sqlite" driver
)

// FileName is the database's name inside the data folder.
const FileName = "k2c-accounts.db"

// Errors the callers map to answers.
var (
	ErrNotFound = errors.New("not found")
	ErrExists   = errors.New("already exists")
	// ErrConflict means the cloud save is not at the revision the caller
	// named; Conflict carries what it is at.
	ErrConflict = errors.New("revision conflict")
	// ErrFull refuses a new account when the server holds its most.
	ErrFull = errors.New("the server holds as many accounts as it takes")
	// ErrStorageFull refuses a save when every account's saves together
	// would pass the server's limit.
	ErrStorageFull = errors.New("the server's save storage is full")
	// ErrLastAdmin refuses to disable, demote or delete the last enabled
	// admin: nobody could manage the accounts any more.
	ErrLastAdmin = errors.New("the last enabled admin cannot be disabled, demoted or deleted")
	// ErrAdminExists refuses the bootstrap command once an admin exists.
	ErrAdminExists = errors.New("an admin account exists already")
	// ErrDisabled refuses an action on a disabled account (enable it first).
	ErrDisabled = errors.New("the account is disabled")
)

// Store is the database. Safe for concurrent use.
type Store struct {
	db *sql.DB
	// Now is the clock; tests replace it.
	Now func() time.Time
}

// Open opens (creating if needed) the database in dir and brings its schema
// up to date. dir is created with mode 0700, the file with 0600.
func Open(dir string) (*Store, error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	path := filepath.Join(dir, FileName)
	f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE, 0o600)
	if err != nil {
		return nil, err
	}
	_ = f.Close()
	_ = os.Chmod(path, 0o600)
	// Every connection gets these pragmas. _txlock=immediate makes each
	// transaction take the write lock at BEGIN, so two read-then-write
	// transactions (two uploads from one revision) serialise instead of
	// failing with a lock upgrade. temp_store=MEMORY: the container's root
	// file system is read-only, so SQLite must not need a temporary file.
	q := url.Values{}
	for _, p := range []string{"foreign_keys(1)", "journal_mode(WAL)", "busy_timeout(10000)", "synchronous(NORMAL)",
		"trusted_schema(0)", "secure_delete(1)", "temp_store(MEMORY)"} {
		q.Add("_pragma", p)
	}
	q.Set("_txlock", "immediate")
	db, err := sql.Open("sqlite", "file:"+filepath.ToSlash(path)+"?"+q.Encode())
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(8)
	s := &Store{db: db, Now: time.Now}
	if err := s.migrate(context.Background()); err != nil {
		_ = db.Close()
		return nil, err
	}
	var fk, sd int
	if err := db.QueryRow("PRAGMA foreign_keys").Scan(&fk); err != nil || fk != 1 {
		_ = db.Close()
		return nil, fmt.Errorf("foreign keys are not on")
	}
	if err := db.QueryRow("PRAGMA secure_delete").Scan(&sd); err != nil || sd != 1 {
		_ = db.Close()
		return nil, fmt.Errorf("secure delete is not on")
	}
	return s, nil
}

// DBForTest exposes the database handle to other packages' tests, which
// check what is (not) stored.
func (s *Store) DBForTest() *sql.DB { return s.db }

// Close closes the database.
func (s *Store) Close() error { return s.db.Close() }

func (s *Store) now() int64 { return s.Now().Unix() }

// migrations are applied in order; each runs once, in a transaction, and is
// recorded in schema_migrations. Never edit one that has shipped: add one.
var migrations = []string{
	// 1: the first schema.
	`
CREATE TABLE accounts (
	id         INTEGER PRIMARY KEY,
	name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
	role       TEXT NOT NULL CHECK (role IN ('admin', 'external-user')),
	password   TEXT,               -- PHC string; NULL until set through a one-time link
	disabled   INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1)),
	created    INTEGER NOT NULL,
	changed    INTEGER,            -- when the password was last set
	created_by TEXT NOT NULL CHECK (created_by IN ('registration', 'admin', 'command'))
) STRICT;

CREATE TABLE links (               -- one-time links to set a password: one use, a few days
	hash       BLOB PRIMARY KEY,   -- SHA-256 of the token
	account_id INTEGER NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
	kind       TEXT NOT NULL CHECK (kind IN ('setup', 'reset')),
	created    INTEGER NOT NULL,
	expires    INTEGER NOT NULL
) STRICT;
CREATE INDEX links_account ON links (account_id);

CREATE TABLE sessions (            -- signed-in browsers on the site
	id         INTEGER PRIMARY KEY,
	hash       BLOB NOT NULL UNIQUE,
	account_id INTEGER NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
	created    INTEGER NOT NULL,
	last_used  INTEGER NOT NULL,   -- written at most once an hour
	expires    INTEGER NOT NULL,   -- min(last use + 30 days, created + 180 days)
	label      TEXT NOT NULL       -- browser and system, such as "Chrome on Windows"
) STRICT;
CREATE INDEX sessions_account ON sessions (account_id);

CREATE TABLE devices (             -- linked games and Play pages: tokens for the saves only
	id         INTEGER PRIMARY KEY,
	hash       BLOB NOT NULL UNIQUE,
	account_id INTEGER NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
	name       TEXT NOT NULL,
	created    INTEGER NOT NULL,
	last_used  INTEGER NOT NULL
) STRICT;
CREATE INDEX devices_account ON devices (account_id);

CREATE TABLE link_codes (          -- one active code per account
	account_id INTEGER PRIMARY KEY REFERENCES accounts (id) ON DELETE CASCADE,
	hash       BLOB NOT NULL UNIQUE,
	created    INTEGER NOT NULL,
	expires    INTEGER NOT NULL
) STRICT;

CREATE TABLE save_sets (
	account_id    INTEGER PRIMARY KEY REFERENCES accounts (id) ON DELETE CASCADE,
	last_revision INTEGER NOT NULL,  -- never goes down, even after a delete
	current       INTEGER            -- NULL: no cloud save
) STRICT;

CREATE TABLE save_revisions (
	account_id INTEGER NOT NULL REFERENCES save_sets (account_id) ON DELETE CASCADE,
	revision   INTEGER NOT NULL,
	created    INTEGER NOT NULL,
	label      TEXT NOT NULL,        -- the device or browser that uploaded it
	size       INTEGER NOT NULL,
	sha256     TEXT NOT NULL,
	info       TEXT NOT NULL,        -- JSON: what the archive says about itself
	summary    TEXT,                 -- JSON: the uploader's summary, checked, or NULL
	data       BLOB NOT NULL,
	PRIMARY KEY (account_id, revision)
) STRICT;

CREATE TABLE settings (            -- the server's own switches, changed on the Users page
	key   TEXT PRIMARY KEY,
	value TEXT NOT NULL
) STRICT;
`,
}

func (s *Store) migrate(ctx context.Context) error {
	if _, err := s.db.ExecContext(ctx, `CREATE TABLE IF NOT EXISTS schema_migrations (
		version INTEGER PRIMARY KEY, applied INTEGER NOT NULL) STRICT`); err != nil {
		return err
	}
	for i, m := range migrations {
		version := i + 1
		err := s.tx(ctx, func(tx *sql.Tx) error {
			var n int
			if err := tx.QueryRowContext(ctx, `SELECT count(*) FROM schema_migrations WHERE version = ?`, version).Scan(&n); err != nil {
				return err
			}
			if n > 0 {
				return nil
			}
			if _, err := tx.ExecContext(ctx, m); err != nil {
				return fmt.Errorf("migration %d: %w", version, err)
			}
			_, err := tx.ExecContext(ctx, `INSERT INTO schema_migrations (version, applied) VALUES (?, ?)`, version, s.now())
			return err
		})
		if err != nil {
			return err
		}
	}
	var newest int
	if err := s.db.QueryRowContext(ctx, `SELECT coalesce(max(version), 0) FROM schema_migrations`).Scan(&newest); err != nil {
		return err
	}
	if newest > len(migrations) {
		return fmt.Errorf("the database has schema version %d; this program knows %d (it is older than the data)",
			newest, len(migrations))
	}
	return nil
}

// tx runs f in a transaction (BEGIN IMMEDIATE) and commits when it returns nil.
func (s *Store) tx(ctx context.Context, f func(*sql.Tx) error) error {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	if err := f(tx); err != nil {
		_ = tx.Rollback()
		return err
	}
	return tx.Commit()
}

// Backup writes a consistent copy of the database to path (VACUUM INTO),
// while the server keeps running. path must not exist yet.
func (s *Store) Backup(ctx context.Context, path string) error {
	if _, err := os.Stat(path); err == nil {
		return fmt.Errorf("%s exists already", path)
	}
	if _, err := s.db.ExecContext(ctx, `VACUUM INTO ?`, path); err != nil {
		return err
	}
	return os.Chmod(path, 0o600)
}

// Purge removes expired sessions, links and link codes, and devices unused
// for DeviceIdle. Run it now and then.
func (s *Store) Purge(ctx context.Context) error {
	now := s.now()
	return s.tx(ctx, func(tx *sql.Tx) error {
		for _, q := range []string{
			`DELETE FROM sessions WHERE expires <= ?`,
			`DELETE FROM links WHERE expires <= ?`,
			`DELETE FROM link_codes WHERE expires <= ?`,
		} {
			if _, err := tx.ExecContext(ctx, q, now); err != nil {
				return err
			}
		}
		_, err := tx.ExecContext(ctx, `DELETE FROM devices WHERE last_used <= ?`, now-int64(DeviceIdle/time.Second))
		return err
	})
}

// Registration is the server's registration switch as stored: "open" or
// "closed" ("" when never set: open).
func (s *Store) Registration(ctx context.Context) (string, error) {
	var v string
	err := s.db.QueryRowContext(ctx, `SELECT value FROM settings WHERE key = 'registration'`).Scan(&v)
	if errors.Is(err, sql.ErrNoRows) {
		return "", nil
	}
	return v, err
}

// SetRegistration stores the registration switch ("open" or "closed").
func (s *Store) SetRegistration(ctx context.Context, value string) error {
	if value != "open" && value != "closed" {
		return fmt.Errorf("registration is open or closed, not %q", value)
	}
	_, err := s.db.ExecContext(ctx, `INSERT INTO settings (key, value) VALUES ('registration', ?)
		ON CONFLICT (key) DO UPDATE SET value = excluded.value`, value)
	return err
}

func isUnique(err error) bool {
	return err != nil && strings.Contains(err.Error(), "UNIQUE constraint failed")
}
