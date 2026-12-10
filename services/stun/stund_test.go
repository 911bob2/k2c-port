// SPDX-License-Identifier: AGPL-3.0-or-later

package main

import (
	"bytes"
	"encoding/binary"
	"net"
	"net/netip"
	"testing"
	"time"
)

var txid = [12]byte{1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12}

func ask() []byte { return request(make([]byte, headerLen), txid) }

func TestAnswerToIPv4(t *testing.T) {
	src := netip.MustParseAddrPort("203.0.113.7:54321")
	out := answer(make([]byte, maxResponse), ask(), src)
	if len(out) != 32 {
		t.Fatalf("answer is %d bytes, want 32", len(out))
	}
	// The bytes of RFC 8489 section 14.2, worked by hand for this address:
	// port 54321 = 0xD431, ^0x2112 = 0xF523; 203.0.113.7 = CB 00 71 07, ^21 12 A4 42 = EA 12 D5 45.
	want := []byte{0x01, 0x01, 0x00, 0x0C, 0x21, 0x12, 0xA4, 0x42,
		1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12,
		0x00, 0x20, 0x00, 0x08, 0x00, 0x01, 0xF5, 0x23, 0xEA, 0x12, 0xD5, 0x45}
	if !bytes.Equal(out, want) {
		t.Fatalf("answer\n got %x\nwant %x", out, want)
	}
	if got, ok := mapped(out, txid); !ok || got != src {
		t.Fatalf("read back %v, %v; want %v", got, ok, src)
	}
}

func TestAnswerToIPv6AndMappedIPv4(t *testing.T) {
	src := netip.MustParseAddrPort("[2001:db8:1:2::9]:40000")
	out := answer(make([]byte, maxResponse), ask(), src)
	if len(out) != 44 || out[25] != familyIPv6 {
		t.Fatalf("answer is %d bytes, family %d", len(out), out[25])
	}
	if got, ok := mapped(out, txid); !ok || got != src {
		t.Fatalf("read back %v, %v; want %v", got, ok, src)
	}
	// A dual-stack socket reports an IPv4 client as ::ffff:a.b.c.d; the client is told its IPv4 address.
	out = answer(make([]byte, maxResponse), ask(), netip.MustParseAddrPort("[::ffff:198.51.100.4]:5000"))
	if got, ok := mapped(out, txid); !ok || got != netip.MustParseAddrPort("198.51.100.4:5000") {
		t.Fatalf("read back %v, %v", got, ok)
	}
}

func TestRequestWithAttributesIsAnswered(t *testing.T) {
	// SOFTWARE "test" (4 bytes) and a FINGERPRINT-sized attribute, as browsers may send.
	packet := ask()
	packet = append(packet, 0x80, 0x22, 0x00, 0x04, 't', 'e', 's', 't', 0x80, 0x28, 0x00, 0x04, 0, 0, 0, 0)
	binary.BigEndian.PutUint16(packet[2:4], 16)
	if out := answer(make([]byte, maxResponse), packet, netip.MustParseAddrPort("203.0.113.7:54321")); len(out) != 32 {
		t.Fatalf("answer is %d bytes", len(out))
	}
}

func TestWhatIsNotAnswered(t *testing.T) {
	src := netip.MustParseAddrPort("203.0.113.7:54321")
	change := func(edit func(p []byte) []byte) []byte { return edit(ask()) }
	cases := map[string][]byte{
		"empty":                   {},
		"short":                   ask()[:19],
		"a response":              change(func(p []byte) []byte { p[0], p[1] = 0x01, 0x01; return p }),
		"an error response":       change(func(p []byte) []byte { p[0], p[1] = 0x01, 0x11; return p }),
		"an indication":           change(func(p []byte) []byte { p[0], p[1] = 0x00, 0x11; return p }),
		"another method":          change(func(p []byte) []byte { p[0], p[1] = 0x00, 0x03; return p }),
		"not STUN (top bits)":     change(func(p []byte) []byte { p[0] = 0x80; return p }),
		"no magic cookie":         change(func(p []byte) []byte { p[4] = 0; return p }),
		"length beyond the data":  change(func(p []byte) []byte { p[3] = 4; return p }),
		"data beyond the length":  change(func(p []byte) []byte { return append(p, 0, 0, 0, 0) }),
		"length not a multiple 4": change(func(p []byte) []byte { p[3] = 3; return append(p, 0, 0, 0) }),
		"oversized": change(func(p []byte) []byte {
			p = append(p, make([]byte, maxRequest)...)
			binary.BigEndian.PutUint16(p[2:4], maxRequest)
			return p
		}),
	}
	for name, packet := range cases {
		if out := answer(make([]byte, maxResponse), packet, src); out != nil {
			t.Errorf("%s: answered with %x", name, out)
		}
	}
	for _, from := range []string{"203.0.113.7:53", "203.0.113.7:123", "203.0.113.7:0", "203.0.113.7:1023"} {
		if out := answer(make([]byte, maxResponse), ask(), netip.MustParseAddrPort(from)); out != nil {
			t.Errorf("a request from %s (a system port) was answered", from)
		}
	}
}

func TestAnswerNeverMuchLargerThanTheRequest(t *testing.T) {
	for _, from := range []string{"203.0.113.7:54321", "[2001:db8::1]:54321"} {
		out := answer(make([]byte, maxResponse), ask(), netip.MustParseAddrPort(from))
		if len(out) > maxResponse || float64(len(out))/float64(headerLen) > 2.2 {
			t.Errorf("%s: %d bytes for a %d byte request", from, len(out), headerLen)
		}
	}
}

func TestLimiterPerSource(t *testing.T) {
	now := time.Unix(1000, 0)
	l := newLimiter(5, 30, 2000, 1000, now)
	a, b := netip.MustParseAddr("203.0.113.7"), netip.MustParseAddr("203.0.113.8")
	for i := 0; i < 30; i++ {
		if !l.allow(a, now) {
			t.Fatalf("request %d of the burst was held back", i+1)
		}
	}
	if l.allow(a, now) {
		t.Fatal("request 31 at once was answered")
	}
	if !l.allow(b, now) {
		t.Fatal("another source was held back by the first one's use")
	}
	now = now.Add(time.Second)
	answered := 0
	for i := 0; i < 20; i++ {
		if l.allow(a, now) {
			answered++
		}
	}
	if answered != 5 {
		t.Fatalf("a second later %d were answered, want 5", answered)
	}
}

func TestLimiterTakesAnIPv6SubscriberAsOne(t *testing.T) {
	now := time.Unix(1000, 0)
	l := newLimiter(1, 2, 2000, 1000, now)
	if !l.allow(netip.MustParseAddr("2001:db8:1:2::a"), now) || !l.allow(netip.MustParseAddr("2001:db8:1:2:ffff::b"), now) {
		t.Fatal("the burst of two was held back")
	}
	if l.allow(netip.MustParseAddr("2001:db8:1:2::c"), now) {
		t.Fatal("a third address of the same /64 was answered")
	}
	if !l.allow(netip.MustParseAddr("2001:db8:1:3::a"), now) {
		t.Fatal("another /64 was held back")
	}
	// ::ffff:a.b.c.d is the IPv4 address, not an IPv6 network.
	if source(netip.MustParseAddr("::ffff:203.0.113.7")) != netip.MustParsePrefix("203.0.113.7/32") {
		t.Fatal("a mapped IPv4 address is not counted as that IPv4 address")
	}
}

func TestLimiterIsBoundedAndForgets(t *testing.T) {
	now := time.Unix(1000, 0)
	l := newLimiter(5, 30, 1e6, 100, now)
	for i := 0; i < 100; i++ {
		if !l.allow(netip.AddrFrom4([4]byte{10, 0, byte(i >> 8), byte(i)}), now) {
			t.Fatalf("source %d was held back", i)
		}
	}
	if l.allow(netip.MustParseAddr("192.0.2.1"), now) {
		t.Fatal("a source beyond the table's size was answered")
	}
	if len(l.sources) != 100 {
		t.Fatalf("%d sources remembered, want 100", len(l.sources))
	}
	now = now.Add(2 * time.Minute) // allowances are full again: all are forgotten
	if !l.allow(netip.MustParseAddr("192.0.2.1"), now) {
		t.Fatal("still full two minutes later")
	}
	if len(l.sources) != 1 {
		t.Fatalf("%d sources remembered after the sweep, want 1", len(l.sources))
	}
}

func TestLimiterForEveryoneTogether(t *testing.T) {
	now := time.Unix(1000, 0)
	l := newLimiter(5, 30, 10, 1000, now) // 10 a second for all, 20 at once
	answered := 0
	for i := 0; i < 100; i++ {
		if l.allow(netip.AddrFrom4([4]byte{10, 0, 0, byte(i)}), now) {
			answered++
		}
	}
	if answered != 20 {
		t.Fatalf("%d answered at once, want 20", answered)
	}
}

// start runs a server on a loopback port and returns its address.
func start(t *testing.T, perSecond, burst float64) (string, *counts) {
	t.Helper()
	conn, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	seen := &counts{}
	done := make(chan error, 1)
	go func() { done <- serve(conn, newLimiter(perSecond, burst, 2000, 1000, time.Now()), seen) }()
	t.Cleanup(func() {
		conn.Close()
		if err := <-done; err != nil {
			t.Errorf("serve ended with %v", err)
		}
	})
	return conn.LocalAddr().String(), seen
}

func TestServerOverTheNetwork(t *testing.T) {
	addr, seen := start(t, 5, 30)
	found, err := check(addr, 2*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	if found.Addr() != netip.MustParseAddr("127.0.0.1") || found.Port() < minSourcePort {
		t.Fatalf("seen as %v", found)
	}
	// Garbage and a response get no answer, and the server goes on.
	conn, err := net.Dial("udp", addr)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	for _, packet := range [][]byte{[]byte("hello"), answer(make([]byte, maxResponse), ask(), netip.MustParseAddrPort("203.0.113.7:54321"))} {
		conn.Write(packet)
	}
	conn.SetReadDeadline(time.Now().Add(300 * time.Millisecond))
	if n, err := conn.Read(make([]byte, 100)); err == nil {
		t.Fatalf("got %d bytes back for something that is not a request", n)
	}
	if _, err := check(addr, 2*time.Second); err != nil {
		t.Fatalf("after the garbage: %v", err)
	}
	if seen.answered.Load() != 2 || seen.ignored.Load() != 2 {
		t.Fatalf("answered %d, ignored %d; want 2 and 2", seen.answered.Load(), seen.ignored.Load())
	}
}

func TestServerHoldsAFloodBack(t *testing.T) {
	addr, seen := start(t, 1, 10)
	conn, err := net.Dial("udp", addr)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	for i := 0; i < 200; i++ {
		conn.Write(ask())
	}
	answers := 0
	for {
		conn.SetReadDeadline(time.Now().Add(400 * time.Millisecond))
		if _, err := conn.Read(make([]byte, 100)); err != nil {
			break
		}
		answers++
	}
	if answers < 10 || answers > 12 {
		t.Fatalf("%d answers to a flood of 200 from one source, want the burst of 10", answers)
	}
	if seen.limited.Load() < 150 {
		t.Fatalf("only %d counted as held back", seen.limited.Load())
	}
}

func TestLocalAddressForTheCheck(t *testing.T) {
	for listen, want := range map[string]string{":3478": "127.0.0.1:3478", "0.0.0.0:3478": "127.0.0.1:3478",
		"[::]:3478": "127.0.0.1:3478", "192.0.2.5:3478": "192.0.2.5:3478"} {
		if got := local(listen); got != want {
			t.Errorf("local(%q) = %q, want %q", listen, got, want)
		}
	}
}

func FuzzAnswer(f *testing.F) {
	f.Add(ask(), uint16(54321))
	f.Add([]byte{}, uint16(0))
	f.Add(append(ask(), 0x80, 0x22, 0x00, 0x04, 't', 'e', 's', 't'), uint16(1024))
	f.Fuzz(func(t *testing.T, packet []byte, port uint16) {
		for _, addr := range []string{"203.0.113.7", "2001:db8::1"} {
			out := answer(make([]byte, maxResponse), packet, netip.AddrPortFrom(netip.MustParseAddr(addr), port))
			if out == nil {
				continue
			}
			if len(out) > maxResponse || len(packet) < headerLen || port < minSourcePort {
				t.Fatalf("answered %d bytes to %d bytes from port %d", len(out), len(packet), port)
			}
			if !bytes.Equal(out[8:20], packet[8:20]) {
				t.Fatal("the transaction id was not returned")
			}
		}
	})
}
