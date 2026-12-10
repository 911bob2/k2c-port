// SPDX-License-Identifier: AGPL-3.0-or-later

// Command relayctl is a small test client for the K2C relay.
//
//	relayctl host [flags]            open a room and print its join code
//	relayctl join -code CODE [flags] join a room
//
// Every event is printed to stdout as one JSON object per line with an
// "event" field, so scripts can follow along. Numbered binary test frames
// can be sent (-send), echoed (-echo) and checked for loss, corruption and
// reordering. See README.md for examples.
package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"net/url"
	"os"
	"os/signal"
	"sync"
	"time"

	"github.com/coder/websocket"
)

const (
	kindData byte = 1
	kindEcho byte = 2
	hdrLen        = 5 // kind + uint32 sequence number
)

type options struct {
	mode     string
	url      string
	app      string
	net      string
	code     string
	maxPeers int
	echo     bool
	send     int
	size     int
	interval time.Duration
	expect   int
	peers    int
	timeout  time.Duration
	quiet    bool
	host     string
	key      string
	patch    string
}

func main() {
	if len(os.Args) < 2 || (os.Args[1] != "host" && os.Args[1] != "join") {
		fmt.Fprintln(os.Stderr, "usage: relayctl host|join [flags]  (relayctl host -h for flags)")
		os.Exit(2)
	}
	o := options{mode: os.Args[1]}
	fs := flag.NewFlagSet(o.mode, flag.ExitOnError)
	fs.StringVar(&o.url, "url", "ws://127.0.0.1:8080/v1/ws", "relay WebSocket URL")
	fs.StringVar(&o.app, "app", "k2c", "application tag")
	fs.StringVar(&o.net, "net", "relayctl", "network-compatibility tag")
	fs.StringVar(&o.code, "code", "", "join code (join only)")
	fs.IntVar(&o.maxPeers, "max-peers", 3, "room size including host (host only)")
	fs.BoolVar(&o.echo, "echo", false, "echo every received data frame back to its sender")
	fs.IntVar(&o.send, "send", 0, "numbered data frames to send to each peer (host: each client that joins; client: the host)")
	fs.IntVar(&o.size, "size", 32, "payload size of test frames in bytes (min 5)")
	fs.DurationVar(&o.interval, "interval", 0, "pause between sent frames")
	fs.IntVar(&o.expect, "expect", 0, "data frames (total, all senders) to receive before done")
	fs.IntVar(&o.peers, "peers", 0, "clients that must join before done (host only)")
	fs.DurationVar(&o.timeout, "timeout", 30*time.Second, "give up after this long (0 = never)")
	fs.BoolVar(&o.quiet, "quiet", false, "do not print an event per received frame")
	fs.StringVar(&o.host, "host", "", "Host header to send, when it differs from the address")
	fs.StringVar(&o.key, "key", "", "the server's key, sent in the handshake (closed servers; also taken from a KEY@host address)")
	fs.StringVar(&o.patch, "patch", "", "patch version to announce in the handshake (a client that sends one is told the other side's on net_mismatch)")
	_ = fs.Parse(os.Args[2:])
	// The key may stand in front of the address, as players write it. It goes
	// into the handshake and is taken out of the address, so it is never sent
	// as HTTP credentials.
	if u, err := url.Parse(o.url); err == nil && u.User != nil {
		if o.key == "" {
			o.key = u.User.Username()
		}
		u.User = nil
		o.url = u.String()
	}
	if o.mode == "join" && o.code == "" {
		fmt.Fprintln(os.Stderr, "join: -code is required")
		os.Exit(2)
	}
	if o.size < hdrLen {
		o.size = hdrLen
	}
	os.Exit(run(o))
}

type client struct {
	o    options
	conn *websocket.Conn
	ctx  context.Context

	outMu sync.Mutex // serialises stdout lines

	mu         sync.Mutex
	self       int
	joined     int            // host: clients seen joining
	sent       int            // data frames sent (all peers)
	toSend     int            // data frames we intend to send in total
	echoes     int            // echo replies received for our frames
	received   int            // data frames received
	nextData   map[int]uint32 // per source: next expected data seq
	nextEcho   map[int]uint32 // per source: next expected echo seq
	outOfOrder int
	corrupt    int
	finished   bool
	done       chan struct{}
}

func (c *client) emit(v map[string]any) {
	b, _ := json.Marshal(v)
	c.outMu.Lock()
	os.Stdout.Write(append(b, '\n'))
	c.outMu.Unlock()
}

func run(o options) int {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	if o.timeout > 0 {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, o.timeout)
		defer cancel()
	}
	c := &client{o: o, ctx: ctx, nextData: map[int]uint32{}, nextEcho: map[int]uint32{}, done: make(chan struct{})}

	dctx, dcancel := context.WithTimeout(ctx, 10*time.Second)
	conn, resp, err := websocket.Dial(dctx, o.url, &websocket.DialOptions{Host: o.host})
	dcancel()
	if err != nil {
		ev := map[string]any{"event": "error", "error": err.Error()}
		if resp != nil {
			ev["status"] = resp.StatusCode
		}
		c.emit(ev)
		return 1
	}
	c.conn = conn
	conn.SetReadLimit(16 << 20)
	defer conn.CloseNow()
	c.emit(map[string]any{"event": "connected", "url": o.url})

	var hello map[string]any
	if o.mode == "host" {
		hello = map[string]any{"op": "host", "proto": 1, "app": o.app, "net": o.net, "max_peers": o.maxPeers}
	} else {
		hello = map[string]any{"op": "join", "proto": 1, "app": o.app, "net": o.net, "code": o.code}
	}
	if o.key != "" {
		hello["key"] = o.key
	}
	if o.patch != "" {
		hello["patch"] = o.patch
	}
	if err := conn.Write(ctx, websocket.MessageText, mustJSON(hello)); err != nil {
		c.emit(map[string]any{"event": "error", "error": err.Error()})
		return 1
	}

	readErr := make(chan error, 1)
	go func() { readErr <- c.readLoop() }()

	select {
	case <-c.done:
		conn.Close(websocket.StatusNormalClosure, "done")
		<-readErr
		c.summary(true)
		return 0
	case err := <-readErr:
		ok := c.isFinished()
		var ce websocket.CloseError
		if errors.As(err, &ce) {
			c.emit(map[string]any{"event": "closed", "code": int(ce.Code), "reason": ce.Reason})
		} else if err != nil {
			c.emit(map[string]any{"event": "closed", "error": err.Error()})
		}
		c.summary(ok || !c.hasGoal())
		if ok || !c.hasGoal() {
			return 0
		}
		return 1
	case <-ctx.Done():
		c.emit(map[string]any{"event": "timeout"})
		conn.Close(websocket.StatusNormalClosure, "timeout")
		c.summary(false)
		return 1
	}
}

func (c *client) hasGoal() bool { return c.o.send > 0 || c.o.expect > 0 || c.o.peers > 0 }

func (c *client) isFinished() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.finished
}

func (c *client) summary(ok bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.emit(map[string]any{"event": "summary", "ok": ok, "peer": c.self, "joined": c.joined,
		"sent": c.sent, "echoes": c.echoes, "received": c.received,
		"out_of_order": c.outOfOrder, "corrupt": c.corrupt})
}

// checkDone must be called with c.mu held.
func (c *client) checkDone() {
	if c.finished || !c.hasGoal() {
		return
	}
	if c.o.mode == "host" && c.joined < c.o.peers {
		return
	}
	if c.echoes < c.toSend || c.received < c.o.expect {
		return
	}
	if c.o.send > 0 && c.toSend == 0 {
		return // nobody to send to yet
	}
	c.finished = true
	close(c.done)
}

func (c *client) readLoop() error {
	for {
		typ, b, err := c.conn.Read(c.ctx)
		if err != nil {
			return err
		}
		if typ == websocket.MessageText {
			c.handleControl(b)
			continue
		}
		c.handleData(b)
	}
}

func (c *client) handleControl(b []byte) {
	c.emit(map[string]any{"event": "control", "msg": json.RawMessage(b)})
	var m struct {
		Op   string `json:"op"`
		Peer int    `json:"peer"`
	}
	if json.Unmarshal(b, &m) != nil {
		return
	}
	switch m.Op {
	case "hosted":
		c.mu.Lock()
		c.self = 0
		c.checkDone()
		c.mu.Unlock()
	case "joined":
		c.mu.Lock()
		c.self = m.Peer
		if c.o.send > 0 {
			c.toSend += c.o.send
		}
		c.checkDone()
		c.mu.Unlock()
		if c.o.send > 0 {
			go c.sender(0)
		}
	case "peer_joined":
		c.mu.Lock()
		c.joined++
		if c.o.send > 0 {
			c.toSend += c.o.send
		}
		c.checkDone()
		c.mu.Unlock()
		if c.o.send > 0 {
			go c.sender(m.Peer)
		}
	}
}

func (c *client) sender(to int) {
	buf := make([]byte, 1+c.o.size)
	for i := 0; i < c.o.send; i++ {
		buf[0] = byte(to)
		fill(buf[1:], kindData, uint32(i))
		if err := c.conn.Write(c.ctx, websocket.MessageBinary, buf); err != nil {
			return
		}
		c.mu.Lock()
		c.sent++
		c.mu.Unlock()
		if c.o.interval > 0 {
			select {
			case <-time.After(c.o.interval):
			case <-c.ctx.Done():
				return
			}
		}
	}
	c.emit(map[string]any{"event": "send_done", "to": to, "count": c.o.send})
}

func (c *client) handleData(b []byte) {
	if len(b) < 1+hdrLen {
		c.emit(map[string]any{"event": "data", "from": -1, "error": "short frame", "len": len(b)})
		return
	}
	from := int(b[0])
	p := b[1:]
	kind := p[0]
	seq := binary.BigEndian.Uint32(p[1:5])
	ok := verify(p, kind, seq)

	// Echo before counting, so that "done" (which closes the connection)
	// can never overtake the echo of the last frame.
	if c.o.echo && kind == kindData {
		reply := make([]byte, len(b))
		reply[0] = byte(from)
		copy(reply[1:], p)
		reply[1] = kindEcho
		_ = c.conn.Write(c.ctx, websocket.MessageBinary, reply)
	}

	c.mu.Lock()
	if !ok {
		c.corrupt++
	}
	var next map[int]uint32
	kindName := "data"
	if kind == kindEcho {
		next = c.nextEcho
		kindName = "echo"
		c.echoes++
	} else {
		next = c.nextData
		c.received++
	}
	if seq != next[from] {
		c.outOfOrder++
	}
	next[from] = seq + 1
	c.checkDone()
	c.mu.Unlock()

	if !c.o.quiet {
		c.emit(map[string]any{"event": "data", "from": from, "kind": kindName, "seq": seq, "len": len(p), "ok": ok})
	}
}

// fill writes a test payload: kind, big-endian seq, then a pattern derived
// from seq so corruption is detectable.
func fill(p []byte, kind byte, seq uint32) {
	p[0] = kind
	binary.BigEndian.PutUint32(p[1:5], seq)
	for i := hdrLen; i < len(p); i++ {
		p[i] = byte(seq) + byte(i)
	}
}

func verify(p []byte, kind byte, seq uint32) bool {
	if kind != kindData && kind != kindEcho {
		return false
	}
	for i := hdrLen; i < len(p); i++ {
		if p[i] != byte(seq)+byte(i) {
			return false
		}
	}
	return true
}

func mustJSON(v any) []byte {
	b, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	return b
}
