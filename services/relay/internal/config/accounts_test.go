// SPDX-License-Identifier: AGPL-3.0-or-later

package config

import (
	"strings"
	"testing"
)

func accountsOn(extra map[string]string) map[string]string {
	m := direct(map[string]string{"K2C_RELAY_DATA": "/data", "K2C_RELAY_ORIGIN": "https://k2c.example.org",
		"K2C_RELAY_WEB_ROOT": "/web", "K2C_RELAY_PLAY_HOST": "play.k2c.example.org"})
	for k, v := range extra {
		m[k] = v
	}
	return m
}

func TestAccountsAreOffWithoutADataFolder(t *testing.T) {
	c, err := FromEnv(env(direct(nil)))
	if err != nil || c.Accounts() {
		t.Fatalf("accounts on by default: %v %v", c.Accounts(), err)
	}
	// The accounts' other settings without a data folder are a mistake, not ignored.
	for _, name := range []string{"K2C_RELAY_ORIGIN", "K2C_RELAY_DEV", "K2C_RELAY_REGISTRATION"} {
		value := map[string]string{"K2C_RELAY_ORIGIN": "https://k2c.example.org", "K2C_RELAY_DEV": "1",
			"K2C_RELAY_REGISTRATION": "closed"}[name]
		if _, err := FromEnv(env(direct(map[string]string{name: value}))); err == nil || !strings.Contains(err.Error(), "K2C_RELAY_DATA") {
			t.Errorf("%s without K2C_RELAY_DATA: %v", name, err)
		}
	}
}

func TestAccountsOn(t *testing.T) {
	c, err := FromEnv(env(accountsOn(nil)))
	if err != nil || !c.Accounts() {
		t.Fatalf("%v %v", c.Accounts(), err)
	}
	if c.SaveMaxBytes != 4<<20 || c.SaveQuotaBytes != 16<<20 || c.SaveTotalBytes != 4<<30 || c.MaxAccounts != 5000 ||
		c.HashConcurrency != 2 || c.Registration != "" {
		t.Fatalf("defaults: %+v", c)
	}
	c, err = FromEnv(env(accountsOn(map[string]string{"K2C_RELAY_REGISTRATION": "closed", "K2C_RELAY_SAVE_TOTAL_BYTES": "0"})))
	if err != nil || c.Registration != "closed" || c.SaveTotalBytes != 0 {
		t.Fatalf("%+v %v", c, err)
	}
}

func TestAccountSettingsAreChecked(t *testing.T) {
	bad := map[string]map[string]string{
		"no origin":            {"K2C_RELAY_ORIGIN": ""},
		"http origin":          {"K2C_RELAY_ORIGIN": "http://k2c.example.org"},
		"origin with a path":   {"K2C_RELAY_ORIGIN": "https://k2c.example.org/"},
		"origin with a query":  {"K2C_RELAY_ORIGIN": "https://k2c.example.org?x"},
		"upper case origin":    {"K2C_RELAY_ORIGIN": "https://K2C.example.org"},
		"origin with a user":   {"K2C_RELAY_ORIGIN": "https://a@k2c.example.org"},
		"dev on a real host":   {"K2C_RELAY_ORIGIN": "http://k2c.example.org", "K2C_RELAY_DEV": "1"},
		"no web root":          {"K2C_RELAY_WEB_ROOT": ""},
		"registration typo":    {"K2C_RELAY_REGISTRATION": "opne"},
		"tiny saves":           {"K2C_RELAY_SAVE_MAX_BYTES": "100"},
		"huge saves":           {"K2C_RELAY_SAVE_MAX_BYTES": "33554432"},
		"quota below a save":   {"K2C_RELAY_SAVE_QUOTA_BYTES": "1024"},
		"total below a quota":  {"K2C_RELAY_SAVE_TOTAL_BYTES": "1024"},
		"no accounts allowed":  {"K2C_RELAY_MAX_ACCOUNTS": "0"},
		"no hashing":           {"K2C_RELAY_HASH_CONCURRENCY": "0"},
		"play host = the site": {"K2C_RELAY_PLAY_HOST": "k2c.example.org"},
		"site host elsewhere":  {"K2C_RELAY_SITE_HOST": "other.example.org"},
	}
	for name, extra := range bad {
		if _, err := FromEnv(env(accountsOn(extra))); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	for _, origin := range []string{"http://127.0.0.1:8080", "http://localhost:9000", "http://[::1]:80"} {
		if _, err := FromEnv(env(accountsOn(map[string]string{"K2C_RELAY_ORIGIN": origin, "K2C_RELAY_DEV": "1",
			"K2C_RELAY_PLAY_HOST": "play.localhost:9000"}))); err != nil {
			t.Errorf("%s with K2C_RELAY_DEV=1: %v", origin, err)
		}
	}
}
