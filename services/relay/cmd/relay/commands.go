// SPDX-License-Identifier: AGPL-3.0-or-later

package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"text/tabwriter"
	"time"

	"k2c/relay/internal/accounts"
	"k2c/relay/internal/config"
	"k2c/relay/internal/store"
)

const usage = `usage (with accounts on: K2C_RELAY_DATA and K2C_RELAY_ORIGIN set):
  relay account bootstrap NAME   make the first admin and print its one-time link to set a password
                                 (refused once an admin exists)
  relay account list             list the accounts
  relay account reset NAME       print a one-time link to set a new password; the old one stops working
                                 and every session and linked device of the account ends
  relay account disable NAME     stop an account at once (its sessions and devices end)
  relay account enable NAME      let it sign in again
  relay backup FILE              write a consistent copy of the database to FILE (a new file)
`

// runCommand runs an account or backup command and returns the exit code.
// Links are printed to out and nowhere else; they are not logged.
func runCommand(cfg config.Config, args []string, out, errOut io.Writer) int {
	if !cfg.Accounts() {
		fmt.Fprint(errOut, "the relay takes commands only with accounts on: run it with the server's settings "+
			"(K2C_RELAY_DATA, K2C_RELAY_ORIGIN; docs/services/accounts.md)\n")
		return 2
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	fail := func(err error) int {
		switch {
		case errors.Is(err, store.ErrNotFound):
			err = errors.New("no such account")
		case errors.Is(err, store.ErrExists):
			err = errors.New("an account with this name exists already")
		case errors.Is(err, store.ErrAdminExists):
			err = errors.New("an admin exists already; bootstrap makes only the first one (to get back in, use: relay account reset NAME)")
		}
		fmt.Fprintln(errOut, "error:", err)
		return 1
	}
	if len(args) == 2 && args[0] == "backup" {
		st, err := store.Open(cfg.AccountsData)
		if err != nil {
			return fail(err)
		}
		defer st.Close()
		if err := st.Backup(ctx, args[1]); err != nil {
			return fail(err)
		}
		fmt.Fprintln(out, "backup written to", args[1])
		return 0
	}
	if len(args) < 2 || args[0] != "account" {
		fmt.Fprint(errOut, usage)
		return 2
	}
	needName := args[1] != "list"
	if (needName && len(args) != 3) || (!needName && len(args) != 2) {
		fmt.Fprint(errOut, usage)
		return 2
	}
	name := ""
	if needName {
		name = args[2]
	}
	st, err := store.Open(cfg.AccountsData)
	if err != nil {
		return fail(err)
	}
	defer st.Close()
	switch args[1] {
	case "bootstrap":
		link, expires, err := accounts.Bootstrap(ctx, st, cfg.Origin, name, cfg.MaxAccounts)
		if err != nil {
			return fail(err)
		}
		fmt.Fprintf(out, "Admin %s made. Open this link within %s (until %s) and set the password; it works once:\n%s\n",
			name, store.LinkLifetime, expires.UTC().Format(time.RFC3339), link)
	case "reset":
		link, expires, err := accounts.ResetByName(ctx, st, cfg.Origin, name)
		if errors.Is(err, store.ErrDisabled) {
			return fail(fmt.Errorf("%s is disabled; enable it first", name))
		}
		if err != nil {
			return fail(err)
		}
		fmt.Fprintf(out, "Password of %s removed. Its one-time link to set a new one, valid until %s:\n%s\n", name,
			expires.UTC().Format(time.RFC3339), link)
	case "disable", "enable":
		acc, err := st.AccountByName(ctx, name)
		if err != nil {
			return fail(err)
		}
		if err := st.SetDisabled(ctx, acc.ID, args[1] == "disable"); err != nil {
			return fail(err)
		}
		fmt.Fprintf(out, "%s is %sd\n", acc.Name, args[1])
	case "list":
		list, err := accounts.ListUsers(ctx, st)
		if err != nil {
			return fail(err)
		}
		tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
		fmt.Fprintln(tw, "NAME\tROLE\tSTATE\tCREATED\tSAVES")
		for _, a := range list {
			fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%d bytes in %d revisions\n", a.Name, a.Role, a.State, a.Created, a.SaveBytes, a.Revisions)
		}
		_ = tw.Flush()
	default:
		fmt.Fprint(errOut, usage)
		return 2
	}
	return 0
}
