// SPDX-License-Identifier: AGPL-3.0-or-later

package main

import (
	"net/netip"
	"time"
)

// A limiter decides which requests get an answer. A STUN answer goes to
// whatever address the request claims to come from, and that address can be
// forged, so an open STUN server can be pointed at a victim. The answer is
// barely larger than the request, and with these limits one address is sent
// a handful of small datagrams a second at most, whoever asks in its name.
//
// It is used from one goroutine and is not safe for more.
type limiter struct {
	perSecond float64 // answers a second to one source, sustained
	burst     float64 // answers to one source at once
	sources   map[netip.Prefix]*bucket
	maxKnown  int // sources remembered; beyond this, new ones wait
	total     bucket
	totalRate float64
	totalMax  float64
	swept     time.Time
}

type bucket struct {
	tokens float64
	seen   time.Time
}

func newLimiter(perSecond, burst, totalPerSecond float64, maxKnown int, now time.Time) *limiter {
	return &limiter{
		perSecond: perSecond, burst: burst,
		sources: make(map[netip.Prefix]*bucket), maxKnown: maxKnown,
		total:     bucket{tokens: 2 * totalPerSecond, seen: now},
		totalRate: totalPerSecond, totalMax: 2 * totalPerSecond,
		swept: now,
	}
}

// source is what counts as one asker: an IPv4 address, or an IPv6 /64 (one
// subscriber has all of it).
func source(addr netip.Addr) netip.Prefix {
	addr = addr.Unmap()
	bits := 32
	if addr.Is6() {
		bits = 64
	}
	prefix, _ := addr.Prefix(bits)
	return prefix
}

func (b *bucket) take(now time.Time, rate, most float64) bool {
	if elapsed := now.Sub(b.seen).Seconds(); elapsed > 0 {
		b.tokens = min(most, b.tokens+elapsed*rate)
		b.seen = now
	}
	if b.tokens < 1 {
		return false
	}
	b.tokens--
	return true
}

// allow reports whether a request from addr is answered now.
func (l *limiter) allow(addr netip.Addr, now time.Time) bool {
	if now.Sub(l.swept) >= time.Minute {
		l.sweep(now)
	}
	key := source(addr)
	b := l.sources[key]
	if b == nil {
		if len(l.sources) >= l.maxKnown {
			return false // full of other askers; a place frees within a minute
		}
		b = &bucket{tokens: l.burst, seen: now}
		l.sources[key] = b
	}
	if !b.take(now, l.perSecond, l.burst) {
		return false
	}
	return l.total.take(now, l.totalRate, l.totalMax)
}

// sweep forgets sources whose allowance is full again.
func (l *limiter) sweep(now time.Time) {
	refill := time.Duration(l.burst / l.perSecond * float64(time.Second))
	for key, b := range l.sources {
		if now.Sub(b.seen) >= refill {
			delete(l.sources, key)
		}
	}
	l.swept = now
}
