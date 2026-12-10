// SPDX-License-Identifier: AGPL-3.0-or-later

// Package buildtest holds checks of the build itself. The image's build
// context is the repository root, whose checkout keeps private game files
// in ignored folders; the root .dockerignore must keep them out.
package buildtest

import (
	"bufio"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

type rule struct {
	re     *regexp.Regexp
	negate bool
}

// load reads a .dockerignore with Docker's rules: one pattern per line, #
// comments, a leading ! re-includes, paths are cleaned and relative to the
// context, * and ? stay within one path element, ** spans any number.
func load(t *testing.T, file string) []rule {
	t.Helper()
	f, err := os.Open(file)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	var rules []rule
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		r := rule{}
		if strings.HasPrefix(line, "!") {
			r.negate = true
			line = strings.TrimSpace(line[1:])
		}
		line = strings.TrimPrefix(path.Clean(filepath.ToSlash(line)), "/")
		var re strings.Builder
		re.WriteString("^")
		for i := 0; i < len(line); i++ {
			c := line[i]
			switch {
			case c == '*' && i+1 < len(line) && line[i+1] == '*':
				i++
				if i+1 < len(line) && line[i+1] == '/' {
					i++
					re.WriteString("(.*/)?")
				} else {
					re.WriteString(".*")
				}
			case c == '*':
				re.WriteString("[^/]*")
			case c == '?':
				re.WriteString("[^/]")
			default:
				re.WriteString(regexp.QuoteMeta(string(c)))
			}
		}
		re.WriteString("$")
		r.re = regexp.MustCompile(re.String())
		rules = append(rules, r)
	}
	return rules
}

// excluded applies the rules to a file: the last pattern that matches the
// file or one of its parent folders decides.
func excluded(rules []rule, file string) bool {
	parts := strings.Split(file, "/")
	out := false
	for _, r := range rules {
		for i := len(parts); i >= 1; i-- {
			if r.re.MatchString(strings.Join(parts[:i], "/")) {
				out = !r.negate
				break
			}
		}
	}
	return out
}

func TestTheBuildContextHoldsNoGameFiles(t *testing.T) {
	file := filepath.Join("..", "..", "..", ".dockerignore")
	if _, err := os.Stat(filepath.Join("..", "..", "..", "services", "relay", "go.mod")); err != nil {
		// Not in a checkout of the repository (the image's own build
		// stage holds services/relay/ only): there is no build context to check.
		t.Skip("not in a repository checkout")
	}
	rules := load(t, file)
	if len(rules) == 0 || rules[0].negate || rules[0].re.String() != "^[^/]*$" {
		t.Fatalf("%s must start by leaving everything out (*)", file)
	}
	for _, p := range []string{
		"game/KingdomTwoCrowns_Data/resources.assets", "game/x", "work/web/dist/code/k2c.wasm", "analysis/dump.txt",
		"tools/unity/Editor/Unity.exe", "port/mod/K2C.Mod/Net/Relay.cs", "port/mod/bin/K2C.Mod.dll", ".git/config", ".env",
		"k2c/saves.py", "tests/unit/test_saves.py", "port/android-shell/java/x.java", "README.md", "docs/decisions.md",
		"services/relay/site-files/big.bin", "services/relay/site-files/index.html",
		"services/relay/proxytest/files/big.apk",
		"services/relay/data/k2c.db", "services/relay/.env", "apps/site/.git/x", "dist/web/index.html",
		"services/relay/web/index.html", "services/relay/relay.key", "apps/site/.env",
		"k2c/webgame.py", "k2c/__pycache__/layout.cpython-314.pyc", "port/web-shell/lib/k2c_ws.jslib",
		"port/web-shell/page/.env", "apps/site/play/game/code/k2c.wasm.gz",
	} {
		if !excluded(rules, p) {
			t.Errorf("%s would be in the image's build context", p)
		}
	}
	for _, p := range []string{"services/relay/go.mod", "services/relay/internal/web/web.go",
		"services/relay/Dockerfile", "apps/site/design/tokens.css", "apps/site/fonts/Jacquard24-Regular.ttf",
		"apps/site/index.html", "apps/site/release.json", "apps/site/js/app.js",
		"port/web-shell/page/index.html", "port/web-shell/page/k2c-loader.js",
		"k2c/__init__.py", "k2c/layout.py", "k2c/sitebuild.py",
		"LICENSE"} {
		if excluded(rules, p) {
			t.Errorf("%s is left out of the build context", p)
		}
	}
}

func TestTheMatcherItself(t *testing.T) {
	dir := t.TempDir()
	file := filepath.Join(dir, ".dockerignore")
	_ = os.WriteFile(file, []byte("*\n!keep/\nkeep/**/*.tmp\n!keep/a/b.tmp\n"), 0o644)
	rules := load(t, file)
	for p, want := range map[string]bool{"x": true, "keep/y": false, "keep/z/w.tmp": true, "keep/w.tmp": true,
		"keep/a/b.tmp": false, "other/keep/y": true} {
		if excluded(rules, p) != want {
			t.Errorf("%s: excluded %v, want %v", p, !want, want)
		}
	}
}
