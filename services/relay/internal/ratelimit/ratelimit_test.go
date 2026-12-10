// SPDX-License-Identifier: AGPL-3.0-or-later

package ratelimit

import (
	"sync"
	"testing"
	"time"
)

type fakeClock struct{ t time.Time }

func (c *fakeClock) now() time.Time           { return c.t }
func (c *fakeClock) add(d time.Duration)      { c.t = c.t.Add(d) }
func newFake() (*fakeClock, func() time.Time) { c := &fakeClock{t: time.Unix(1e9, 0)}; return c, c.now }

func TestBurstThenRefill(t *testing.T) {
	clk, now := newFake()
	l := New(1, 3) // 1 token/s, burst 3
	l.Now = now
	for i := 0; i < 3; i++ {
		if !l.Allow("a") {
			t.Fatalf("token %d should be available", i)
		}
	}
	if l.Allow("a") {
		t.Fatal("4th token must be refused")
	}
	if !l.Allow("b") {
		t.Fatal("keys must be independent")
	}
	clk.add(999 * time.Millisecond)
	if l.Has("a") {
		t.Fatal("not refilled yet")
	}
	clk.add(time.Millisecond)
	if !l.Has("a") || !l.Allow("a") || l.Allow("a") {
		t.Fatal("exactly one token should have refilled")
	}
	clk.add(time.Hour)
	for i := 0; i < 3; i++ {
		l.Allow("a")
	}
	if l.Allow("a") {
		t.Fatal("refill must be capped at burst")
	}
}

func TestHasDoesNotConsume(t *testing.T) {
	_, now := newFake()
	l := New(1, 1)
	l.Now = now
	for i := 0; i < 5; i++ {
		if !l.Has("k") {
			t.Fatal("Has must not consume")
		}
	}
	l.Charge("k")
	if l.Has("k") {
		t.Fatal("Charge must consume")
	}
	l.Charge("k") // must not go negative
	if l.Has("k") {
		t.Fatal("still empty")
	}
}

func TestTakeAllOrNoneAndRefund(t *testing.T) {
	_, now := newFake()
	a, b := New(0.0001, 2), New(0.0001, 1)
	a.Now, b.Now = now, now
	if !Take(a.Slot("k"), b.Slot("k")) {
		t.Fatal("first take")
	}
	// b is empty: nothing is taken from a either.
	if Take(a.Slot("k"), b.Slot("k")) {
		t.Fatal("a take with an empty slot")
	}
	if !a.Has("k") || !a.Allow("k") || a.Has("k") {
		t.Fatal("the failed take kept a's token")
	}
	Refund(a.Slot("k"), b.Slot("k"))
	Refund(a.Slot("k"), b.Slot("k"))
	Refund(a.Slot("k"), b.Slot("k"))
	if !Take(a.Slot("k"), a.Slot("k")) || a.Has("k") {
		t.Fatal("refund must give back up to the burst, not more")
	}
	Refund(a.Slot("never seen")) // no bucket: nothing to give back
	if a.Len() != 1 {
		t.Fatalf("len %d", a.Len())
	}
}

func TestDisabled(t *testing.T) {
	for _, l := range []*Limiter{New(0, 10), New(10, 0)} {
		for i := 0; i < 1000; i++ {
			if !l.Allow("x") {
				t.Fatal("disabled limiter must allow everything")
			}
		}
	}
}

func TestSweep(t *testing.T) {
	clk, now := newFake()
	l := New(1, 2)
	l.Now = now
	l.Allow("a")
	l.Allow("b")
	l.Allow("b")
	if l.Len() != 2 {
		t.Fatalf("len = %d", l.Len())
	}
	clk.add(1500 * time.Millisecond) // a is full again, b has 1.5
	l.Sweep()
	if l.Len() != 1 {
		t.Fatalf("after sweep len = %d, want 1", l.Len())
	}
	clk.add(time.Second)
	l.Sweep()
	if l.Len() != 0 {
		t.Fatalf("after second sweep len = %d, want 0", l.Len())
	}
}

func TestConcurrent(t *testing.T) {
	l := New(0.0001, 100)
	var wg sync.WaitGroup
	var mu sync.Mutex
	allowed := 0
	for g := 0; g < 8; g++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := 0; i < 100; i++ {
				if l.Allow("k") {
					mu.Lock()
					allowed++
					mu.Unlock()
				}
			}
		}()
	}
	wg.Wait()
	if allowed != 100 {
		t.Fatalf("allowed %d, want exactly the burst of 100", allowed)
	}
}

// Debit goes below zero and says how long the debt takes to repay; a debt
// keeps the key from being swept.
func TestDebit(t *testing.T) {
	clk, now := newFake()
	l := New(1000, 4000) // 1000 bytes/s, burst 4000
	l.Now = now
	if w := l.Debit("a", 3000); w != 0 {
		t.Fatalf("within the burst: wait %v", w)
	}
	if w := l.Debit("a", 3000); w != 2*time.Second {
		t.Fatalf("2000 in debt: wait %v, want 2s", w)
	}
	l.Sweep()
	if l.Len() != 1 {
		t.Fatal("a key in debt was swept")
	}
	clk.add(2 * time.Second)
	if w := l.Debit("a", 500); w != 500*time.Millisecond {
		t.Fatalf("after repaying: wait %v, want 500ms", w)
	}
	clk.add(time.Hour)
	l.Sweep()
	if l.Len() != 0 {
		t.Fatal("a refilled key was kept")
	}
	if w := New(0, 0).Debit("a", 1e9); w != 0 {
		t.Fatalf("disabled limiter: wait %v", w)
	}
}
