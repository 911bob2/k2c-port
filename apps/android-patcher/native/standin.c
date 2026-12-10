// SPDX-License-Identifier: AGPL-3.0-or-later
//
// standin: a stand-in for the real pipeline tools, so the patcher app can be tested end to end
// before the compiler tools exist on the device. It speaks the same protocol on stdout:
//
//     @progress <done> <total> <text>
//
// Options (all optional):
//     --stage <id>          name used in log lines and for the failure switch
//     --items <n>           number of items to report; 0 means one long step without counts
//     --seconds <s>         how long the stage takes at speed 1
//     --memory-mb <m>       memory to allocate and touch (shows up as the stage's peak memory)
//     --text <t>            text of the progress lines
//     --names 1             each item's line also names a made-up file, of varying length (the
//                           real stages name the file they are on; the screens must not jump)
//     --out-file <path>     file to write at the end
//     --out-mb <m>          its size (0: an empty file, a mark that the stage ran; folders above it are made)
//
// Environment:
//     K2C_FAKE_SPEED        multiplies every duration (0.1 = ten times faster)
//     K2C_RESUME_DONE       items already done by an earlier, interrupted run of this stage
//     K2C_FAKE_FAIL_STAGE   stage id that fails
//     K2C_FAKE_FAIL_AT      item at which it fails (default: half way)
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/stat.h>
#include <unistd.h>

static void nap(double seconds) {
    if (seconds <= 0) return;
    struct timespec t;
    t.tv_sec = (time_t) seconds;
    t.tv_nsec = (long) ((seconds - (double) t.tv_sec) * 1e9);
    while (nanosleep(&t, &t) != 0 && errno == EINTR) {}
}

// The folders above a file, like mkdir -p (a stand-in stage's output may be the first thing in its folder).
static void make_parents(const char *path) {
    char buffer[4096];
    size_t length = strlen(path);
    if (length >= sizeof buffer) return;
    memcpy(buffer, path, length + 1);
    for (char *at = buffer + 1; *at; at++) {
        if (*at == '/') {
            *at = 0;
            mkdir(buffer, 0700);
            *at = '/';
        }
    }
}

// Made-up file names of very different lengths: nothing of the game's.
static const char *const NAMES[] = {
    "a.bin", "tile_0042.png", "music/theme_night_long_version_final.ogg", "x.dat",
    "sprites/characters/monarch_on_horse_walk_cycle_left.png", "ui.atlas", "sound/coin.wav",
    "shaders/very_long_shader_variant_name_for_the_water_reflection_pass.bin", "b.txt",
};

static const char *env_or(const char *name, const char *fallback) {
    const char *value = getenv(name);
    return value && *value ? value : fallback;
}

int main(int argc, char **argv) {
    const char *stage = "stage", *text = "working", *out_file = NULL;
    long items = 10, memory_mb = 0, out_mb = 1, names = 0;
    double seconds = 5;
    for (int i = 1; i + 1 < argc; i += 2) {
        const char *key = argv[i], *value = argv[i + 1];
        if (!strcmp(key, "--stage")) stage = value;
        else if (!strcmp(key, "--items")) items = atol(value);
        else if (!strcmp(key, "--seconds")) seconds = atof(value);
        else if (!strcmp(key, "--memory-mb")) memory_mb = atol(value);
        else if (!strcmp(key, "--text")) text = value;
        else if (!strcmp(key, "--out-file")) out_file = value;
        else if (!strcmp(key, "--out-mb")) out_mb = atol(value);
        else if (!strcmp(key, "--names")) names = atol(value);
        else { fprintf(stderr, "standin: unknown option %s\n", key); return 2; }
    }
    double speed = atof(env_or("K2C_FAKE_SPEED", "1"));
    if (speed <= 0) speed = 1;
    seconds *= speed;
    long start = atol(env_or("K2C_RESUME_DONE", "0"));
    if (start < 0 || start > items) start = 0;
    int fails = !strcmp(env_or("K2C_FAKE_FAIL_STAGE", ""), stage);
    long fail_at = atol(env_or("K2C_FAKE_FAIL_AT", "-1"));
    if (fail_at < 0) fail_at = items / 2;

    setvbuf(stdout, NULL, _IOLBF, 0);
    printf("standin: stage %s, %ld items from %ld, %.1f s, %ld MB, jobs %s\n", stage, items, start, seconds,
           memory_mb, env_or("K2C_JOBS", "?"));

    char *block = NULL;
    if (memory_mb > 0) {
        size_t size = (size_t) memory_mb << 20;
        block = malloc(size);
        if (!block) { fprintf(stderr, "standin: cannot allocate %ld MB\n", memory_mb); return 4; }
        memset(block, 0x5a, size);   // touch every page, so it counts as used memory
    }

    if (items <= 0) {
        printf("@progress 0 0 %s\n", text);
        if (fails) { nap(seconds / 2); fprintf(stderr, "standin: stage %s failed on purpose\n", stage); return 3; }
        nap(seconds);                // one long, silent step
        printf("@progress 1 1 %s\n", text);
    } else {
        double each = seconds / (double) items;
        printf("@progress %ld %ld %s\n", start, items, text);
        for (long i = start + 1; i <= items; i++) {
            nap(each);
            if (fails && i >= fail_at) {
                fprintf(stderr, "standin: stage %s failed on purpose at item %ld\n", stage, i);
                return 3;
            }
            if (names) printf("@progress %ld %ld %s %s\n", i, items, text, NAMES[i % (long) (sizeof NAMES / sizeof NAMES[0])]);
            else printf("@progress %ld %ld %s\n", i, items, text);
            if (i % 50 == 0) printf("standin: %s item %ld of %ld\n", stage, i, items);
        }
    }

    if (out_file) {
        make_parents(out_file);
        FILE *out = fopen(out_file, "wb");
        if (!out) { fprintf(stderr, "standin: cannot write %s: %s\n", out_file, strerror(errno)); return 5; }
        char chunk[65536];
        memset(chunk, 0, sizeof chunk);
        for (long written = 0; written < out_mb * 16; written++) fwrite(chunk, 1, sizeof chunk, out);
        fclose(out);
        printf("standin: wrote %s (%ld MB)\n", out_file, out_mb);
    }
    if (block) free(block);
    printf("standin: stage %s done\n", stage);
    return 0;
}
