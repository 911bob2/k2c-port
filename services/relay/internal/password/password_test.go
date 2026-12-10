// SPDX-License-Identifier: AGPL-3.0-or-later

package password

import (
	"context"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

var fast = Params{MemoryKiB: 64, Passes: 1, Lanes: 1}

func TestHashAndVerify(t *testing.T) {
	h, err := New(fast, 2)
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	enc, err := h.Hash(ctx, "correct horse battery staple")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(enc, "$argon2id$v=19$m=64,t=1,p=1$") {
		t.Fatalf("encoding %q", enc)
	}
	ok, stale, err := h.Verify(ctx, "correct horse battery staple", enc)
	if !ok || stale || err != nil {
		t.Fatalf("verify: %v %v %v", ok, stale, err)
	}
	if ok, _, _ := h.Verify(ctx, "correct horse battery stapl", enc); ok {
		t.Fatal("a wrong password matched")
	}
	enc2, _ := h.Hash(ctx, "correct horse battery staple")
	if enc2 == enc {
		t.Fatal("two hashes of one password are equal (no salt?)")
	}
	h2, _ := New(Params{MemoryKiB: 128, Passes: 1, Lanes: 1}, 1)
	if ok, stale, _ := h2.Verify(ctx, "correct horse battery staple", enc); !ok || !stale {
		t.Fatalf("other parameters: ok %v stale %v", ok, stale)
	}
	if err := h.Dummy(ctx, "anything at all here"); err != nil {
		t.Fatal(err)
	}
}

func TestDefaultMeetsTheMinimum(t *testing.T) {
	if Default.MemoryKiB < Minimum.MemoryKiB || Default.Passes < Minimum.Passes || Default.Lanes < 1 {
		t.Fatalf("default %+v is below %+v", Default, Minimum)
	}
}

func TestMalformedHashes(t *testing.T) {
	h, _ := New(fast, 1)
	for _, enc := range []string{"", "plain", "$argon2i$v=19$m=64,t=1,p=1$c2FsdHNhbHQ$aGFzaGhhc2hoYXNoaGFzaA",
		"$argon2id$v=16$m=64,t=1,p=1$c2FsdHNhbHQ$aGFzaGhhc2hoYXNoaGFzaA",
		"$argon2id$v=19$m=99999999,t=1,p=1$c2FsdHNhbHQ$aGFzaGhhc2hoYXNoaGFzaA",
		"$argon2id$v=19$m=64,t=100,p=1$c2FsdHNhbHQ$aGFzaGhhc2hoYXNoaGFzaA",
		"$argon2id$v=19$m=64,t=1,p=0$c2FsdHNhbHQ$aGFzaGhhc2hoYXNoaGFzaA",
		"$argon2id$v=19$m=064,t=1,p=1$c2FsdHNhbHQ$aGFzaGhhc2hoYXNoaGFzaA",
		"$argon2id$v=19$m=64,t=1,p=1$!!$aGFzaGhhc2hoYXNoaGFzaA",
		"$argon2id$v=19$m=64,t=1,p=1$c2FsdHNhbHQ$aGFz"} {
		if ok, _, err := h.Verify(context.Background(), "x", enc); ok || err == nil {
			t.Errorf("%q: ok %v err %v", enc, ok, err)
		}
	}
}

func TestRules(t *testing.T) {
	cases := map[string]bool{
		"short":                              false,
		strings.Repeat("a", 14):              false,
		strings.Repeat("a", 15):              true,
		strings.Repeat("é", 15):              true, // characters, not bytes
		strings.Repeat("a", 128):             true,
		strings.Repeat("a", 129):             false,
		"fifteen chars\x00ok":                false,
		"no rules here, only length!":        true,
		"\xff\xfe" + strings.Repeat("a", 20): false,
	}
	for pw, want := range cases {
		if got := Check(pw, "someone") == ""; got != want {
			t.Errorf("Check(%q) ok = %v, want %v", pw, got, want)
		}
	}
	if Check("TheAccountName12", "theaccountname12") == "" {
		t.Error("the account name was accepted as its password")
	}
}

func TestConcurrencyIsBounded(t *testing.T) {
	h, _ := New(Params{MemoryKiB: 4096, Passes: 2, Lanes: 1}, 2)
	var running, peak atomic.Int32
	var wg sync.WaitGroup
	// Observe the slot channel's fill level while hashes run.
	stop := make(chan struct{})
	go func() {
		for {
			select {
			case <-stop:
				return
			default:
				n := int32(len(h.slots))
				running.Store(n)
				if n > peak.Load() {
					peak.Store(n)
				}
			}
		}
	}()
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, _ = h.Hash(context.Background(), "some password of length")
		}()
	}
	wg.Wait()
	close(stop)
	if peak.Load() > 2 {
		t.Fatalf("%d hashes ran at once", peak.Load())
	}
	// A full Hasher answers ErrBusy once the context ends.
	h.slots <- struct{}{}
	h.slots <- struct{}{}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	if _, err := h.Hash(ctx, "some password of length"); err != ErrBusy {
		t.Fatalf("err %v, want ErrBusy", err)
	}
}
