// SPDX-License-Identifier: AGPL-3.0-or-later

package main

import (
	"bytes"
	"path/filepath"
	"strings"
	"testing"

	"k2c/relay/internal/config"
)

func accountsConfig(t *testing.T) config.Config {
	t.Helper()
	dir := t.TempDir()
	c := config.Default()
	c.AccountsData = filepath.Join(dir, "data")
	c.Origin = "https://k2c.example.org"
	c.WebRoot = dir
	c.TrustProxy, c.TrustProxySet = true, true
	return c
}

func command(t *testing.T, cfg config.Config, args ...string) (int, string, string) {
	t.Helper()
	var out, errOut bytes.Buffer
	code := runCommand(cfg, args, &out, &errOut)
	return code, out.String(), errOut.String()
}

func TestAccountCommands(t *testing.T) {
	cfg := accountsConfig(t)
	code, out, _ := command(t, cfg, "account", "bootstrap", "Root")
	if code != 0 || !strings.Contains(out, "https://k2c.example.org/set-password.html#") {
		t.Fatalf("%d %q", code, out)
	}
	token := out[strings.Index(out, "#")+1 : strings.LastIndex(out, "\n")]
	if len(token) != 43 {
		t.Fatalf("token %q", token)
	}
	if code, _, errOut := command(t, cfg, "account", "bootstrap", "second"); code == 0 || !strings.Contains(errOut, "admin exists") {
		t.Fatalf("a second bootstrap: %d %q", code, errOut)
	}
	code, out, _ = command(t, cfg, "account", "list")
	if code != 0 || !strings.Contains(out, "Root") || !strings.Contains(out, "admin") || !strings.Contains(out, "waiting") {
		t.Fatalf("%d %q", code, out)
	}
	if code, out, _ := command(t, cfg, "account", "reset", "root"); code != 0 || !strings.Contains(out, "set-password.html#") {
		t.Fatalf("%d %q", code, out)
	}
	// The last enabled admin cannot be disabled, also from the command.
	if code, _, errOut := command(t, cfg, "account", "disable", "root"); code == 0 || !strings.Contains(errOut, "last enabled admin") {
		t.Fatalf("%d %q", code, errOut)
	}
	if code, _, errOut := command(t, cfg, "account", "reset", "nobody"); code == 0 || !strings.Contains(errOut, "no such account") {
		t.Fatalf("%d %q", code, errOut)
	}
	backup := filepath.Join(t.TempDir(), "copy.db")
	if code, out, _ := command(t, cfg, "backup", backup); code != 0 || !strings.Contains(out, backup) {
		t.Fatalf("%d %q", code, out)
	}
	for _, args := range [][]string{{"account"}, {"account", "list", "x"}, {"account", "bootstrap"}, {"nothing"}} {
		if code, _, errOut := command(t, cfg, args...); code != 2 || !strings.Contains(errOut, "usage") {
			t.Errorf("%v: %d %q", args, code, errOut)
		}
	}
}

func TestCommandsNeedAccounts(t *testing.T) {
	cfg := config.Default()
	if code, _, errOut := command(t, cfg, "account", "list"); code != 2 || !strings.Contains(errOut, "K2C_RELAY_DATA") {
		t.Fatalf("%d %q", code, errOut)
	}
}
