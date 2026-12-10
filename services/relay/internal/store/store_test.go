// SPDX-License-Identifier: AGPL-3.0-or-later

package store

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"testing"
	"time"
)

var ctx = context.Background()

func h(s string) []byte { d := sha256.Sum256([]byte(s)); return d[:] }

func open(t *testing.T) (*Store, string) {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "data")
	s, err := Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { s.Close() })
	now := time.Unix(1_800_000_000, 0)
	s.Now = func() time.Time { return now }
	return s, dir
}

func registered(t *testing.T, s *Store, name string) Account {
	t.Helper()
	a, _, err := s.Register(ctx, name, "$hash$"+name, 0, NewSession{Hash: h("s-" + name), Label: "test"})
	if err != nil {
		t.Fatal(err)
	}
	return a
}

func TestOpenMigratesOnceAndKeepsTheFilePrivate(t *testing.T) {
	s, dir := open(t)
	registered(t, s, "alice")
	s.Close()
	s2, err := Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer s2.Close()
	if _, err := s2.AccountByName(ctx, "ALICE"); err != nil {
		t.Fatal("account lost or name compared with case:", err)
	}
	var mode string
	if err := s2.db.QueryRow(`PRAGMA journal_mode`).Scan(&mode); err != nil || mode != "wal" {
		t.Fatalf("journal mode %q %v", mode, err)
	}
	if runtime.GOOS != "windows" {
		fi, err := os.Stat(filepath.Join(dir, FileName))
		if err != nil || fi.Mode().Perm() != 0o600 {
			t.Fatalf("mode %v %v", fi.Mode(), err)
		}
	}
	if _, err := s2.db.Exec(`INSERT INTO schema_migrations (version, applied) VALUES (999, 0)`); err != nil {
		t.Fatal(err)
	}
	s2.Close()
	if _, err := Open(dir); err == nil {
		t.Fatal("a newer schema was accepted")
	}
}

func TestTheSchemaRefusesWhatItShouldNot(t *testing.T) {
	s, _ := open(t)
	if _, err := s.db.Exec(`INSERT INTO sessions (hash, account_id, created, last_used, expires, label) VALUES (x'00', 999, 0, 0, 0, '')`); err == nil {
		t.Fatal("a session of no account was stored")
	}
	for _, role := range []string{"owner", "player", "user", ""} {
		if _, err := s.db.Exec(`INSERT INTO accounts (name, role, created, created_by) VALUES ('x', ?, 0, 'admin')`, role); err == nil {
			t.Fatalf("role %q stored", role)
		}
	}
	// No column for an address, an e-mail or anything else about a person.
	for _, table := range []string{"accounts", "sessions", "devices"} {
		rows, err := s.db.Query(`SELECT name FROM pragma_table_info(?)`, table)
		if err != nil {
			t.Fatal(err)
		}
		for rows.Next() {
			var col string
			_ = rows.Scan(&col)
			for _, bad := range []string{"address", "ip", "mail", "agent", "phone"} {
				if col == bad || col == "e"+bad || col == "user_"+bad {
					t.Errorf("%s.%s", table, col)
				}
			}
		}
		rows.Close()
	}
}

func TestDeletedSavesAreOverwritten(t *testing.T) {
	s, dir := open(t)
	a := registered(t, s, "bea")
	secret := bytes.Repeat([]byte("SECRET-KINGDOM-"), 2000)
	if _, err := s.PutSave(ctx, a.ID, Expect{None: true}, NewRevision{Label: "x", SHA256: "x", Info: "{}", Data: secret}, Quota{}); err != nil {
		t.Fatal(err)
	}
	if err := s.DeleteAccount(ctx, a.ID, ""); err != nil {
		t.Fatal(err)
	}
	if _, err := s.db.Exec(`PRAGMA wal_checkpoint(TRUNCATE)`); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{FileName, FileName + "-wal"} {
		data, _ := os.ReadFile(filepath.Join(dir, name))
		if bytes.Contains(data, []byte("SECRET-KINGDOM-")) {
			t.Fatalf("%s still holds the deleted save's bytes", name)
		}
	}
}

func TestPurgeEndsWhatExpired(t *testing.T) {
	s, _ := open(t)
	a := registered(t, s, "cy")
	if _, err := s.SetLinkCode(ctx, a.ID, h("code")); err != nil {
		t.Fatal(err)
	}
	later := time.Unix(1_800_000_000, 0).Add(SessionIdle + time.Hour)
	s.Now = func() time.Time { return later }
	if err := s.Purge(ctx); err != nil {
		t.Fatal(err)
	}
	for _, table := range []string{"sessions", "link_codes"} {
		var n int
		_ = s.db.QueryRow(`SELECT count(*) FROM ` + table).Scan(&n)
		if n != 0 {
			t.Errorf("%s: %d rows after purge", table, n)
		}
	}
}

func TestRegistrationSetting(t *testing.T) {
	s, _ := open(t)
	if v, err := s.Registration(ctx); err != nil || v != "" {
		t.Fatalf("%q %v", v, err)
	}
	if err := s.SetRegistration(ctx, "maybe"); err == nil {
		t.Fatal("a value other than open or closed")
	}
	_ = s.SetRegistration(ctx, "closed")
	_ = s.SetRegistration(ctx, "open")
	if v, _ := s.Registration(ctx); v != "open" {
		t.Fatal(v)
	}
}

func TestRegisterRefusesPastTheMost(t *testing.T) {
	s, _ := open(t)
	registered(t, s, "one")
	if _, _, err := s.Register(ctx, "two", "x", 1, NewSession{Hash: h("two")}); !errors.Is(err, ErrFull) {
		t.Fatal(err)
	}
	if _, _, err := s.CreateAccount(ctx, "two", RoleExternal, ByAdmin, h("t"), 1); !errors.Is(err, ErrFull) {
		t.Fatal(err)
	}
	if _, _, err := s.Register(ctx, "ONE", "x", 0, NewSession{Hash: h("one2")}); !errors.Is(err, ErrExists) {
		t.Fatal(err)
	}
}

func TestBackupIsAConsistentCopy(t *testing.T) {
	s, dir := open(t)
	registered(t, s, "mia")
	out := filepath.Join(dir, "..", "backup.db")
	if err := s.Backup(ctx, out); err != nil {
		t.Fatal(err)
	}
	if err := s.Backup(ctx, out); err == nil {
		t.Fatal("a backup overwrote a file")
	}
	copyDir := filepath.Join(t.TempDir(), "restored")
	_ = os.MkdirAll(copyDir, 0o700)
	data, _ := os.ReadFile(out)
	_ = os.WriteFile(filepath.Join(copyDir, FileName), data, 0o600)
	s2, err := Open(copyDir)
	if err != nil {
		t.Fatal(err)
	}
	defer s2.Close()
	if _, err := s2.AccountByName(ctx, "mia"); err != nil {
		t.Fatal(err)
	}
}
