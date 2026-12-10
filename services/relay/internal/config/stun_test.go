// SPDX-License-Identifier: AGPL-3.0-or-later

package config

import "testing"

func TestStunList(t *testing.T) {
	c, err := FromEnv(env(direct(map[string]string{"K2C_RELAY_STUN": " stun:stun.example.org:3478 , stun:192.0.2.7 ,"})))
	if err != nil {
		t.Fatal(err)
	}
	if len(c.Stun) != 2 || c.Stun[0] != "stun:stun.example.org:3478" || c.Stun[1] != "stun:192.0.2.7" {
		t.Fatalf("stun = %q", c.Stun)
	}
	if c, err := FromEnv(env(direct(nil))); err != nil || len(c.Stun) != 0 {
		t.Fatalf("default stun = %q, %v", c.Stun, err)
	}
}

func TestStunRefused(t *testing.T) {
	for _, value := range []string{
		"turn:turn.example.org:3478",
		"stuns:stun.example.org",
		"stun.example.org:3478",
		"stun:",
		"stun:[2001:db8::1]:3478",
		"stun:2001:db8::1",
		"stun:host:0",
		"stun:host:65536",
		"stun:host:03478",
		"stun:host:34x",
		"stun:host/path",
		"stun:user@host",
		"stun:host?transport=udp",
		"stun:1.2.3",
		"stun:-bad-.example",
		"stun:a,stun:b,stun:c",
	} {
		if _, err := FromEnv(env(direct(map[string]string{"K2C_RELAY_STUN": value}))); err == nil {
			t.Errorf("K2C_RELAY_STUN=%q accepted", value)
		}
	}
}
