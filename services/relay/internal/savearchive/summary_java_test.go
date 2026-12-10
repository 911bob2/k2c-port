// SPDX-License-Identifier: AGPL-3.0-or-later

package savearchive

import (
	"bufio"
	"bytes"
	"fmt"
	"math/rand"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// summaryDriver runs SaveSummary.json on each file of a folder, as the
// global save of a save set, and prints "<file name> <summary>" per line.
const summaryDriver = `// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.File;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.HashMap;
import java.util.Map;

public final class SummaryCross {
    public static void main(String[] args) throws Exception {
        File[] files = new File(args[0]).listFiles();
        Arrays.sort(files);
        StringBuilder out = new StringBuilder();
        for (File f : files) {
            Map<String, byte[]> set = new HashMap<>();
            set.put(SaveArchive.GLOBAL_NAME, Files.readAllBytes(f.toPath()));
            out.append(f.getName()).append(' ').append(SaveSummary.json(set)).append('\n');
        }
        System.out.print(out);
    }
}
`

// TestSummaryAgainstTheJavaCode runs the Android app's SaveSummary.java (on
// a desktop JVM, as tests/integration/test_cloud_java.py does) and this
// package on the same global saves: every case of summaryCases, the 8 MiB
// limit, and generated documents. Skipped without a JDK on PATH.
func TestSummaryAgainstTheJavaCode(t *testing.T) {
	if testing.Short() {
		t.Skip("starts a JVM")
	}
	javac, errc := exec.LookPath("javac")
	java, errj := exec.LookPath("java")
	if errc != nil || errj != nil {
		t.Skip("no JDK on PATH")
	}
	sources, _ := filepath.Abs(filepath.Join("..", "..", "..", "..", "port", "android-shell", "java"))
	if _, err := os.Stat(filepath.Join(sources, "org", "k2c", "port", "SaveSummary.java")); err != nil {
		t.Skip("port/android-shell/java is not in this checkout")
	}
	work := t.TempDir()
	driver := filepath.Join(work, "src", "org", "k2c", "port", "SummaryCross.java")
	classes, inputs := filepath.Join(work, "classes"), filepath.Join(work, "in")
	for _, dir := range []string{filepath.Dir(driver), classes, inputs} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(driver, []byte(summaryDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	out, err := exec.Command(javac, "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn", "-encoding", "UTF-8",
		"-sourcepath", sources, "-d", classes, driver).CombinedOutput()
	if err != nil {
		t.Fatalf("javac: %v\n%s", err, out)
	}

	// Each input with what this package gives for it.
	want := map[string]string{}
	label := map[string]string{}
	n := 0
	add := func(name string, raw []byte, expect string) {
		file := fmt.Sprintf("c%04d", n)
		n++
		if err := os.WriteFile(filepath.Join(inputs, file), raw, 0o644); err != nil {
			t.Fatal(err)
		}
		want[file], label[file] = expect, name
	}
	for _, c := range summaryCases() {
		if c.want == "refused" {
			continue // the server reads nothing from a refused file
		}
		raw := gz([]byte(c.global))
		if c.name == "a plain file" {
			raw = []byte(c.global)
		}
		got := summaryOf(t, raw)
		if c.javaGives != "" {
			got = c.javaGives // a known difference; the Java side is checked to still have it
		}
		add(c.name, raw, got)
	}
	pad := func(n int) []byte {
		return []byte(`{"campaigns": [{"totalGameDays": 4}], "pad": "` + strings.Repeat("a", n) + `"}`)
	}
	base := len(pad(0))
	for _, extra := range []int{0, 1} {
		raw := gz(pad(summaryParseBytes - base + extra))
		add(fmt.Sprintf("8 MiB + %d", extra), raw, summaryOf(t, raw))
	}
	r := rand.New(rand.NewSource(1035))
	for i := 0; i < 400; i++ {
		doc := []byte(randomGlobal(r))
		add("generated: "+string(doc), gz(doc), summaryOf(t, gz(doc)))
	}

	cmd := exec.Command(java, "-Xmx256m", "-cp", classes, "org.k2c.port.SummaryCross", inputs)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	stdout, err := cmd.Output()
	if err != nil {
		t.Fatalf("java: %v\n%s", err, stderr.Bytes())
	}
	seen := 0
	lines := bufio.NewScanner(bytes.NewReader(stdout))
	lines.Buffer(make([]byte, 64<<10), 1<<20)
	for lines.Scan() {
		file, javaSays, _ := strings.Cut(strings.TrimRight(lines.Text(), "\r"), " ")
		expect, ok := want[file]
		if !ok {
			t.Fatalf("unexpected line %.200q", lines.Text())
		}
		seen++
		if javaSays == expect {
			continue
		}
		t.Errorf("%.300s:\n java %.400s\n   go %.400s", label[file], javaSays, expect)
	}
	if seen != len(want) {
		t.Fatalf("the Java side answered %d of %d inputs", seen, len(want))
	}
	t.Logf("%d inputs compared, all equal", seen)
}
