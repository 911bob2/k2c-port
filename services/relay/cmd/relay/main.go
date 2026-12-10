// SPDX-License-Identifier: AGPL-3.0-or-later

// Command relay runs the K2C rendezvous-and-relay service.
//
// Configuration is read from K2C_RELAY_* environment variables (see
// README.md). Flags:
//
//	-healthcheck  GET /healthz on the local listener and exit 0 if healthy
//	              (used by the Docker HEALTHCHECK; no curl needed)
//	-version      print the version and exit
//
// With accounts on (K2C_RELAY_DATA), commands for the server's operator
// (commands.go; docs/services/accounts.md, "Commands"):
//
//	relay account bootstrap NAME   the first admin and its one-time link
//	relay account list | reset NAME | disable NAME | enable NAME
//	relay backup FILE
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"k2c/relay/internal/accounts"
	"k2c/relay/internal/config"
	"k2c/relay/internal/password"
	"k2c/relay/internal/relay"
	"k2c/relay/internal/store"
	"k2c/relay/internal/web"
)

// version is set at build time: -ldflags "-X main.version=1.2.3".
var version = "dev"

func main() {
	healthcheck := flag.Bool("healthcheck", false, "probe /healthz on the local listener and exit 0 if healthy")
	showVersion := flag.Bool("version", false, "print version and exit")
	flag.Parse()

	if *showVersion {
		fmt.Println(version)
		return
	}

	if *healthcheck {
		// Only the listen address matters here: the probe must not fail
		// because of a setting the running server has long accepted (or
		// read a key file it does not need).
		addr := strings.TrimSpace(os.Getenv("K2C_RELAY_ADDR"))
		if addr == "" {
			addr = config.Default().Addr
		}
		os.Exit(runHealthcheck(addr))
	}

	cfg, err := config.FromEnv(os.Getenv)
	if err != nil {
		fmt.Fprintln(os.Stderr, "configuration error:", err)
		os.Exit(2)
	}
	if args := flag.Args(); len(args) > 0 {
		// The account commands (docs/services/accounts.md, "Commands"), with
		// the settings of the running server.
		os.Exit(runCommand(cfg, args, os.Stdout, os.Stderr))
	}

	log := slog.New(slog.NewJSONHandler(os.Stdout, &slog.HandlerOptions{Level: cfg.LogLevel}))
	if err := run(cfg, log); err != nil {
		log.Error("fatal", "error", err.Error())
		os.Exit(1)
	}
}

func run(cfg config.Config, log *slog.Logger) error {
	var opts []relay.Option
	var api *accounts.Server
	if cfg.WebRoot != "" {
		siteHost := cfg.SiteHost
		if cfg.Accounts() && siteHost == "" && cfg.PlayHost != "" {
			// The Play host's menu leads to the site's own host.
			if u, err := url.Parse(cfg.Origin); err == nil {
				siteHost = u.Host
			}
		}
		site, err := web.New(cfg.WebRoot, cfg.Metrics, cfg.WebCSP, cfg.PlayHost, siteHost)
		if err != nil {
			return err
		}
		defer site.Close()
		if cfg.Accounts() {
			st, err := store.Open(cfg.AccountsData)
			if err != nil {
				return fmt.Errorf("K2C_RELAY_DATA: %w", err)
			}
			defer st.Close()
			hasher, err := password.New(password.Default, cfg.HashConcurrency)
			if err != nil {
				return err
			}
			_, statErr := os.Stat(filepath.Join(cfg.WebRoot, "play", "index.html"))
			api, err = accounts.New(cfg, st, hasher, log, statErr == nil)
			if err != nil {
				return err
			}
			defer api.Close()
			site.SetAPI(api.Handler())
		}
		opts = append(opts, relay.WithHandler(site.Wrap))
		if _, err := os.Stat(filepath.Join(cfg.WebRoot, "play", "index.html")); err == nil {
			opts = append(opts, relay.WithPlayPage())
		}
	}
	ln, err := net.Listen("tcp", cfg.Addr)
	if err != nil {
		return err
	}
	srv := relay.New(cfg, log, version, opts...)
	if api != nil {
		api.AttachRelay(srv)
		api.Start()
	}
	// The key itself is never logged, only whether there is one.
	log.Info("listening", "addr", ln.Addr().String(), "version", version, "open", cfg.Key == "", "public", cfg.Public,
		"web_root", cfg.WebRoot != "", "play_host", cfg.PlayHost, "site_host", cfg.SiteHost, "trust_proxy", cfg.TrustProxy, "trusted_proxies", strings.Join(cfg.TrustedProxies, ","),
		"max_rooms", cfg.MaxRooms, "max_payload", cfg.MaxPayload, "idle_ttl", cfg.IdleTTL.String(),
		"room_max_age", cfg.RoomMaxAge.String(), "accounts", cfg.Accounts(), "registration_pinned_closed", cfg.Registration == "closed")

	errc := make(chan error, 1)
	go func() { errc <- srv.Serve(ln) }()

	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGTERM, os.Interrupt)
	defer signal.Stop(sig)

	select {
	case err := <-errc:
		return err
	case s := <-sig:
		log.Info("signal", "signal", s.String())
	}
	ctx, cancel := context.WithTimeout(context.Background(), cfg.ShutdownTimeout)
	defer cancel()
	if err := srv.Shutdown(ctx); err != nil && !errors.Is(err, context.DeadlineExceeded) {
		return err
	}
	if err := <-errc; err != nil && !relay.IsServerClosed(err) {
		return err
	}
	return nil
}

// runHealthcheck performs GET /healthz against the local listener.
func runHealthcheck(addr string) int {
	host, port, err := net.SplitHostPort(addr)
	if err != nil {
		fmt.Fprintln(os.Stderr, "healthcheck: bad K2C_RELAY_ADDR:", err)
		return 1
	}
	switch host {
	case "", "0.0.0.0", "::", "[::]":
		host = "127.0.0.1"
	}
	client := &http.Client{Timeout: 3 * time.Second}
	resp, err := client.Get("http://" + net.JoinHostPort(host, port) + "/healthz")
	if err != nil {
		fmt.Fprintln(os.Stderr, "healthcheck:", err)
		return 1
	}
	defer resp.Body.Close()
	var body struct {
		Status  string `json:"status"`
		Service string `json:"service"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&body); err != nil || resp.StatusCode != http.StatusOK || body.Status != "ok" ||
		body.Service != relay.ServiceName {
		fmt.Fprintf(os.Stderr, "healthcheck: unhealthy (HTTP %d, status %q, service %q)\n", resp.StatusCode, body.Status, body.Service)
		return 1
	}
	return 0
}
