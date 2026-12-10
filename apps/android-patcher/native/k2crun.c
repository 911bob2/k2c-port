// SPDX-License-Identifier: AGPL-3.0-or-later
//
// k2crun: the launcher every pipeline tool is started through.
//
//     libk2crun.so <tool> [arguments...]
//
// It does three small things and then becomes the tool (execv, same process id):
//   1. asks the kernel to kill this process when the patcher's process dies, so that a tool
//      never outlives the app that started it (a compiler left running would eat the phone's
//      memory with nobody waiting for it);
//   2. prints "@pid <n>" as its first line, so the engine knows which process to watch for
//      memory use and to stop on cancel;
//   3. runs the tool.
//
// Exit code 127: the tool could not be started.
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/prctl.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: k2crun <tool> [arguments...]\n");
        return 127;
    }
    pid_t parent = getppid();
    prctl(PR_SET_PDEATHSIG, SIGKILL);
    if (getppid() != parent) {   // the patcher died between fork and prctl
        return 127;
    }
    printf("@pid %d\n", (int) getpid());
    fflush(stdout);
    execvp(argv[1], argv + 1);   // a bare name (dalvikvm) is looked up on PATH
    fprintf(stderr, "k2crun: cannot start %s: %s\n", argv[1], strerror(errno));
    return 127;
}
