// SPDX-License-Identifier: AGPL-3.0-or-later

// Package ratelimit implements small, lock-protected token buckets keyed by
// an arbitrary string (normally a client IP).
package ratelimit

import (
	"sync"
	"time"
)

type bucket struct {
	tokens float64
	last   time.Time
}

// Limiter is a set of token buckets, one per key. Each bucket holds at most
// burst tokens and refills at rate tokens per second. A Limiter with a
// non-positive rate or burst is disabled and allows everything.
// It is safe for concurrent use.
type Limiter struct {
	rate  float64
	burst float64

	mu      sync.Mutex
	buckets map[string]*bucket

	// Now is the clock; tests may replace it before first use.
	Now func() time.Time
}

// New returns a Limiter refilling ratePerSec tokens per second up to burst.
func New(ratePerSec float64, burst int) *Limiter {
	return &Limiter{
		rate:    ratePerSec,
		burst:   float64(burst),
		buckets: make(map[string]*bucket),
		Now:     time.Now,
	}
}

// Enabled reports whether the limiter restricts anything.
func (l *Limiter) Enabled() bool { return l != nil && l.rate > 0 && l.burst > 0 }

// refill returns the bucket for key with tokens brought up to date.
// l.mu must be held.
func (l *Limiter) refill(key string) *bucket {
	now := l.Now()
	b, ok := l.buckets[key]
	if !ok {
		b = &bucket{tokens: l.burst, last: now}
		l.buckets[key] = b
		return b
	}
	if el := now.Sub(b.last).Seconds(); el > 0 {
		b.tokens += el * l.rate
		if b.tokens > l.burst {
			b.tokens = l.burst
		}
	}
	b.last = now
	return b
}

// Allow consumes one token for key and reports whether one was available.
func (l *Limiter) Allow(key string) bool {
	if !l.Enabled() {
		return true
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	b := l.refill(key)
	if b.tokens < 1 {
		return false
	}
	b.tokens--
	return true
}

// Has reports whether key currently has at least one token, without
// consuming it. Used to refuse a request up front while only charging for
// requests that turn out to fail.
func (l *Limiter) Has(key string) bool {
	if !l.Enabled() {
		return true
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.refill(key).tokens >= 1
}

// Full reports whether key has its whole burst, i.e. nothing was charged to it
// recently (a key never seen is full). Does not consume anything.
func (l *Limiter) Full(key string) bool {
	if !l.Enabled() {
		return true
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if _, ok := l.buckets[key]; !ok {
		return true
	}
	return l.refill(key).tokens >= l.burst
}

// Debit takes n tokens from key's bucket even when it does not hold them (the
// bucket may go below zero) and returns how long the bucket needs to come back
// to zero: 0 when it still holds tokens. It is the limiter of a caller that
// slows down instead of refusing; a disabled limiter returns 0.
func (l *Limiter) Debit(key string, n float64) time.Duration {
	if !l.Enabled() {
		return 0
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	b := l.refill(key)
	b.tokens -= n
	if b.tokens >= 0 {
		return 0
	}
	return time.Duration(-b.tokens / l.rate * float64(time.Second))
}

// Charge consumes one token for key if available (it never goes negative).
func (l *Limiter) Charge(key string) { l.Allow(key) }

// Refund gives back one token taken from key (up to the burst).
func (l *Limiter) Refund(key string) {
	if !l.Enabled() {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if b, ok := l.buckets[key]; ok {
		b.tokens = min(b.tokens+1, l.burst)
	}
}

// Slot names one key of one limiter, for Take and Refund.
type Slot struct {
	l   *Limiter
	key string
}

// Slot returns the slot of key in l.
func (l *Limiter) Slot(key string) Slot { return Slot{l, key} }

// Take consumes one token from every slot, or none when any of them is
// empty, and reports which. A throttle that counts failures takes before it
// checks and gives back (Refund) when the attempt succeeds: checking first
// and charging afterwards lets every request that arrives during one check
// through.
func Take(slots ...Slot) bool {
	for i, s := range slots {
		if !s.l.Allow(s.key) {
			Refund(slots[:i]...)
			return false
		}
	}
	return true
}

// Refund gives back what Take took.
func Refund(slots ...Slot) {
	for _, s := range slots {
		s.l.Refund(s.key)
	}
}

// Sweep drops buckets that have refilled completely; they are
// indistinguishable from fresh ones. Call periodically to bound memory.
func (l *Limiter) Sweep() {
	if !l.Enabled() {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	now := l.Now()
	for k, b := range l.buckets {
		if b.tokens+now.Sub(b.last).Seconds()*l.rate >= l.burst {
			delete(l.buckets, k)
		}
	}
}

// Len returns the number of tracked keys (for tests and metrics).
func (l *Limiter) Len() int {
	l.mu.Lock()
	defer l.mu.Unlock()
	return len(l.buckets)
}
