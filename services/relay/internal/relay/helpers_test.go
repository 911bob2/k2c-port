// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/coder/websocket"

	"k2c/relay/internal/config"
)

// testServer is a real relay listening on a random loopback port.
type testServer struct {
	t     *testing.T
	srv   *Server
	wsURL string
	base  string
	logs  *syncBuffer
	done  chan error
}

type syncBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (s *syncBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p)
}

func (s *syncBuffer) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

// startServer starts a relay with test-friendly defaults (connection rate
// limits off) adjusted by mut. It installs a goroutine-leak check that runs
// after the server has been shut down at the end of the test.
func startServer(t *testing.T, mut func(*config.Config)) *testServer {
	t.Helper()
	return startServerWith(t, mut)
}

// startServerWith is startServer with options for New.
func startServerWith(t *testing.T, mut func(*config.Config), opts ...Option) *testServer {
	t.Helper()
	checkLeaks(t)
	cfg := config.Default()
	cfg.Addr = "127.0.0.1:0"
	cfg.ConnRatePerMin = 0
	cfg.MaxConnsPerIP = 10000
	cfg.MaxRoomsPerIP = 10000 // every test client is 127.0.0.1
	cfg.JoinFailBurst = 1000
	cfg.JoinFailGlobalBurst = 1000
	cfg.HostRatePerHour = 0 // tests open far more rooms than a person does
	if mut != nil {
		mut(&cfg)
	}
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	logs := &syncBuffer{}
	srv := New(cfg, slog.New(slog.NewJSONHandler(logs, &slog.HandlerOptions{Level: slog.LevelDebug})), "test", opts...)
	ts := &testServer{
		t:     t,
		srv:   srv,
		wsURL: "ws://" + ln.Addr().String() + "/v1/ws",
		base:  "http://" + ln.Addr().String(),
		logs:  logs,
		done:  make(chan error, 1),
	}
	go func() { ts.done <- srv.Serve(ln) }()
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		if err := srv.Shutdown(ctx); err != nil {
			t.Errorf("shutdown: %v", err)
		}
		select {
		case err := <-ts.done:
			if !IsServerClosed(err) {
				t.Errorf("serve returned %v", err)
			}
		case <-time.After(5 * time.Second):
			t.Error("Serve did not return after Shutdown")
		}
		if t.Failed() {
			t.Logf("server log:\n%s", logs.String())
		}
	})
	return ts
}

// checkLeaks fails the test if goroutines started during it are still
// alive once all cleanups (registered later, hence run earlier) are done.
func checkLeaks(t *testing.T) {
	t.Helper()
	http.DefaultTransport.(*http.Transport).CloseIdleConnections()
	before := runtime.NumGoroutine()
	t.Cleanup(func() {
		deadline := time.Now().Add(10 * time.Second)
		for {
			http.DefaultTransport.(*http.Transport).CloseIdleConnections()
			n := runtime.NumGoroutine()
			if n <= before {
				return
			}
			if time.Now().After(deadline) {
				buf := make([]byte, 1<<20)
				buf = buf[:runtime.Stack(buf, true)]
				t.Errorf("goroutine leak: %d before, %d after\n%s", before, n, buf)
				return
			}
			time.Sleep(20 * time.Millisecond)
		}
	})
}

func (ts *testServer) getJSON(path string) map[string]any {
	ts.t.Helper()
	resp, err := http.Get(ts.base + path)
	if err != nil {
		ts.t.Fatal(err)
	}
	defer resp.Body.Close()
	var m map[string]any
	if err := json.NewDecoder(resp.Body).Decode(&m); err != nil {
		ts.t.Fatal(err)
	}
	return m
}

// waitFor polls cond until true or fails after timeout.
func waitFor(t *testing.T, what string, timeout time.Duration, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatalf("timed out waiting for %s", what)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// wsClient is a test WebSocket client.
type wsClient struct {
	t    *testing.T
	c    *websocket.Conn
	resp *http.Response
}

type dialOpt func(*websocket.DialOptions)

func withHeader(k, v string) dialOpt {
	return func(o *websocket.DialOptions) {
		if o.HTTPHeader == nil {
			o.HTTPHeader = http.Header{}
		}
		o.HTTPHeader.Set(k, v)
	}
}

func (ts *testServer) dialErr(opts ...dialOpt) (*wsClient, error) {
	o := &websocket.DialOptions{}
	for _, f := range opts {
		f(o)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	c, resp, err := websocket.Dial(ctx, ts.wsURL, o)
	if err != nil {
		return &wsClient{t: ts.t, resp: resp}, err
	}
	c.SetReadLimit(1 << 20)
	ts.t.Cleanup(func() { c.CloseNow() })
	return &wsClient{t: ts.t, c: c, resp: resp}, nil
}

func (ts *testServer) dial(opts ...dialOpt) *wsClient {
	ts.t.Helper()
	c, err := ts.dialErr(opts...)
	if err != nil {
		ts.t.Fatalf("dial: %v", err)
	}
	return c
}

func (c *wsClient) sendJSON(v any) {
	c.t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		c.t.Fatal(err)
	}
	c.sendText(string(b))
}

func (c *wsClient) sendText(s string) {
	c.t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := c.c.Write(ctx, websocket.MessageText, []byte(s)); err != nil {
		c.t.Fatalf("write: %v", err)
	}
}

func (c *wsClient) sendBin(dst byte, payload []byte) error {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return c.c.Write(ctx, websocket.MessageBinary, append([]byte{dst}, payload...))
}

func (c *wsClient) read() (websocket.MessageType, []byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return c.c.Read(ctx)
}

// readOp reads the next frame, which must be a JSON text frame with the given op.
func (c *wsClient) readOp(op string) map[string]any {
	c.t.Helper()
	typ, b, err := c.read()
	if err != nil {
		c.t.Fatalf("waiting for %q: %v", op, err)
	}
	if typ != websocket.MessageText {
		c.t.Fatalf("waiting for %q: got binary frame %q", op, b)
	}
	var m map[string]any
	if err := json.Unmarshal(b, &m); err != nil {
		c.t.Fatalf("bad JSON %q: %v", b, err)
	}
	if m["op"] != op {
		c.t.Fatalf("got %s, want op %q", b, op)
	}
	return m
}

// readBin reads the next frame, which must be binary.
func (c *wsClient) readBin() (byte, []byte) {
	c.t.Helper()
	typ, b, err := c.read()
	if err != nil {
		c.t.Fatalf("waiting for binary: %v", err)
	}
	if typ != websocket.MessageBinary || len(b) < 1 {
		c.t.Fatalf("got %v frame %q, want binary", typ, b)
	}
	return b[0], b[1:]
}

// expectError reads an error op with the given code followed by a close.
func (c *wsClient) expectError(code string, closeCode websocket.StatusCode) {
	c.t.Helper()
	m := c.readOp("error")
	if m["code"] != code {
		c.t.Fatalf("error code %v, want %s (%v)", m["code"], code, m["message"])
	}
	c.expectClose(closeCode, code)
}

// expectClose reads until the connection closes and checks the close frame.
func (c *wsClient) expectClose(code websocket.StatusCode, reason string) {
	c.t.Helper()
	for {
		_, b, err := c.read()
		if err == nil {
			c.t.Fatalf("expected close %d, got frame %q", code, b)
		}
		var ce websocket.CloseError
		if !errors.As(err, &ce) {
			c.t.Fatalf("expected close %d, got %v", code, err)
		}
		if ce.Code != code || (reason != "" && ce.Reason != reason) {
			c.t.Fatalf("close %d %q, want %d %q", ce.Code, ce.Reason, code, reason)
		}
		return
	}
}

// barrier sends an app-level ping and expects the very next frame to be
// the pong: proves nothing else was queued for this client before it.
func (c *wsClient) barrier() {
	c.t.Helper()
	c.sendJSON(map[string]any{"op": "ping", "t": 42})
	m := c.readOp("pong")
	if m["t"] != 42.0 {
		c.t.Fatalf("pong t = %v", m["t"])
	}
}

func hostMsg(extra ...any) map[string]any {
	m := map[string]any{"op": "host", "proto": 1, "app": "k2c", "net": "net1"}
	for i := 0; i+1 < len(extra); i += 2 {
		m[extra[i].(string)] = extra[i+1]
	}
	return m
}

func joinMsg(code string, extra ...any) map[string]any {
	m := map[string]any{"op": "join", "proto": 1, "app": "k2c", "net": "net1", "code": code}
	for i := 0; i+1 < len(extra); i += 2 {
		m[extra[i].(string)] = extra[i+1]
	}
	return m
}

// host opens a room and returns the host client and its join code.
func (ts *testServer) host(extra ...any) (*wsClient, string) {
	ts.t.Helper()
	h := ts.dial()
	h.sendJSON(hostMsg(extra...))
	m := h.readOp("hosted")
	if m["peer"] != 0.0 {
		ts.t.Fatalf("hosted: %v", m)
	}
	return h, m["code"].(string)
}

// join joins code and returns the client and its peer id. host, if not
// nil, must receive peer_joined.
func (ts *testServer) join(host *wsClient, code string) (*wsClient, int) {
	ts.t.Helper()
	c := ts.dial()
	c.sendJSON(joinMsg(code))
	m := c.readOp("joined")
	id := int(m["peer"].(float64))
	if host != nil {
		pj := host.readOp("peer_joined")
		if int(pj["peer"].(float64)) != id {
			ts.t.Fatalf("peer_joined %v, joined id %d", pj, id)
		}
	}
	return c, id
}

func seqPayload(stream, seq, size int) []byte {
	p := make([]byte, size)
	copy(p, fmt.Sprintf("%04d:%08d:", stream, seq))
	for i := 14; i < size; i++ {
		p[i] = byte(seq + i)
	}
	return p
}

func checkSeqPayload(t *testing.T, p []byte, stream, seq int) {
	t.Helper()
	want := seqPayload(stream, seq, len(p))
	if !bytes.Equal(p, want) {
		head := p
		if len(head) > 14 {
			head = head[:14]
		}
		t.Fatalf("stream %d: got frame %q..., want seq %d", stream, head, seq)
	}
}

func hasLogLine(logs, msg string) bool {
	return strings.Contains(logs, `"msg":"`+msg+`"`)
}
