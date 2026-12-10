// SPDX-License-Identifier: AGPL-3.0-or-later

// Command stund is a STUN server for WebRTC clients: it tells a client which
// address and port its datagrams arrive from, so two clients behind NATs can
// find a direct path to each other. It does nothing else. It relays no data
// (it is not a TURN server), keeps no accounts and no state between
// requests, and does not know which application asked, so any number of
// applications can share one.
//
// Configuration (environment):
//
//	STUN_LISTEN          address to listen on, UDP (default ":3478")
//	STUN_PER_SOURCE      answers a second to one source, sustained (default 5)
//	STUN_BURST           answers to one source at once (default 30)
//	STUN_TOTAL           answers a second to everyone together (default 2000)
//	STUN_STATS_MINUTES   minutes between a line of counts in the log; 0 = none (default 60)
//
// "stund -check" asks the server on this machine and exits 0 when it answers
// (the container's health check).
package main

import (
	"crypto/rand"
	"errors"
	"fmt"
	"log"
	"net"
	"net/netip"
	"os"
	"os/signal"
	"strconv"
	"sync/atomic"
	"syscall"
	"time"
)

var version = "dev"

// maxKnownSources bounds the limiter's memory (about 15 MB when full).
const maxKnownSources = 100_000

type config struct {
	listen       string
	perSource    float64
	burst        float64
	total        float64
	statsMinutes float64
}

func number(name string, fallback, least float64) (float64, error) {
	text := os.Getenv(name)
	if text == "" {
		return fallback, nil
	}
	value, err := strconv.ParseFloat(text, 64)
	if err != nil || value < least || value > 1e6 {
		return 0, fmt.Errorf("%s=%q is not a number from %g to 1000000", name, text, least)
	}
	return value, nil
}

func load() (config, error) {
	c := config{listen: os.Getenv("STUN_LISTEN")}
	if c.listen == "" {
		c.listen = ":3478"
	}
	var err error
	if c.perSource, err = number("STUN_PER_SOURCE", 5, 0.1); err != nil {
		return c, err
	}
	if c.burst, err = number("STUN_BURST", 30, 1); err != nil {
		return c, err
	}
	if c.total, err = number("STUN_TOTAL", 2000, 1); err != nil {
		return c, err
	}
	if c.statsMinutes, err = number("STUN_STATS_MINUTES", 60, 0); err != nil {
		return c, err
	}
	return c, nil
}

// counts of what arrived, for the log. No address is ever logged.
type counts struct {
	answered, limited, ignored atomic.Uint64
}

// serve answers Binding Requests on conn until it is closed.
func serve(conn *net.UDPConn, limit *limiter, seen *counts) error {
	packet := make([]byte, maxRequest+1)
	reply := make([]byte, maxResponse)
	failures := 0
	for {
		n, src, err := conn.ReadFromUDPAddrPort(packet)
		if err != nil {
			if errors.Is(err, net.ErrClosed) {
				return nil
			}
			// One failed read (an ICMP error for an earlier answer can
			// surface here) is nothing; a socket that only fails is.
			if failures++; failures > 100 {
				return err
			}
			time.Sleep(10 * time.Millisecond)
			continue
		}
		failures = 0
		out := answer(reply, packet[:n], src)
		if out == nil {
			seen.ignored.Add(1)
			continue
		}
		if !limit.allow(src.Addr(), time.Now()) {
			seen.limited.Add(1)
			continue
		}
		if _, err := conn.WriteToUDPAddrPort(out, src); err == nil {
			seen.answered.Add(1)
		}
	}
}

// check asks the server at addr for this machine's address and returns it.
func check(addr string, wait time.Duration) (netip.AddrPort, error) {
	var none netip.AddrPort
	conn, err := net.Dial("udp", addr)
	if err != nil {
		return none, err
	}
	defer conn.Close()
	var transaction [12]byte
	if _, err := rand.Read(transaction[:]); err != nil {
		return none, err
	}
	if err := conn.SetDeadline(time.Now().Add(wait)); err != nil {
		return none, err
	}
	if _, err := conn.Write(request(make([]byte, headerLen), transaction)); err != nil {
		return none, err
	}
	reply := make([]byte, maxRequest)
	n, err := conn.Read(reply)
	if err != nil {
		return none, err
	}
	found, ok := mapped(reply[:n], transaction)
	if !ok {
		return none, errors.New("the answer is not a Binding Success Response with an address")
	}
	return found, nil
}

// local turns a listen address into one to ask on this machine.
func local(listen string) string {
	host, port, err := net.SplitHostPort(listen)
	if err != nil {
		return listen
	}
	if host == "" || host == "0.0.0.0" || host == "::" {
		host = "127.0.0.1"
	}
	return net.JoinHostPort(host, port)
}

func main() {
	log.SetFlags(log.LUTC | log.Ldate | log.Ltime)
	c, err := load()
	if err != nil {
		log.Fatalf("stund: %v", err)
	}
	if len(os.Args) > 1 {
		switch os.Args[1] {
		case "-check":
			target := local(c.listen)
			if len(os.Args) > 2 {
				target = os.Args[2]
			}
			found, err := check(target, 3*time.Second)
			if err != nil {
				fmt.Fprintf(os.Stderr, "stund: no answer from %s: %v\n", target, err)
				os.Exit(1)
			}
			fmt.Printf("%s answers; this machine is seen as %s\n", target, found)
			return
		case "-version":
			fmt.Println(version)
			return
		default:
			fmt.Fprintln(os.Stderr, "usage: stund [-check [host:port] | -version]")
			os.Exit(2)
		}
	}

	address, err := net.ResolveUDPAddr("udp", c.listen)
	if err != nil {
		log.Fatalf("stund: STUN_LISTEN=%q: %v", c.listen, err)
	}
	conn, err := net.ListenUDP("udp", address)
	if err != nil {
		log.Fatalf("stund: %v", err)
	}
	log.Printf("stund %s: answering STUN Binding Requests on udp %s (one source: %g a second, %g at once; all: %g a second)",
		version, conn.LocalAddr(), c.perSource, c.burst, c.total)

	seen := &counts{}
	stop := make(chan os.Signal, 1)
	signal.Notify(stop, syscall.SIGTERM, os.Interrupt)
	done := make(chan error, 1)
	go func() {
		done <- serve(conn, newLimiter(c.perSource, c.burst, c.total, maxKnownSources, time.Now()), seen)
	}()

	var tick <-chan time.Time
	if c.statsMinutes > 0 {
		ticker := time.NewTicker(time.Duration(c.statsMinutes * float64(time.Minute)))
		defer ticker.Stop()
		tick = ticker.C
	}
	for {
		select {
		case <-tick:
			log.Printf("stund: so far %d answered, %d held back by the limits, %d not Binding Requests",
				seen.answered.Load(), seen.limited.Load(), seen.ignored.Load())
		case <-stop:
			conn.Close()
			<-done
			log.Printf("stund: stopped (%d answered, %d held back, %d not Binding Requests)",
				seen.answered.Load(), seen.limited.Load(), seen.ignored.Load())
			return
		case err := <-done:
			log.Fatalf("stund: stopped reading: %v", err)
		}
	}
}
