// SPDX-License-Identifier: AGPL-3.0-or-later
//
// k2cdotnet: starts a .NET program whose folder is a self-contained .NET folder.
//
//     libk2cdotnet.so <app.dll> [arguments...]
//     <folder>/<name> [arguments...]          through a link to this program, with <name>.dll beside the link
//
// Microsoft's own starter (apphost) wants the program's files beside itself. In an app the
// starter must lie in the native library directory, which holds nothing but lib*.so, while the
// assemblies and the runtime lie in the app's private storage. So this starter takes the path of
// the program's main assembly, loads libhostfxr.so from the same folder and hands over the way
// apphost does (hostfxr_main_startupinfo: host path, the folder as the runtime's root, the
// assembly).
//
// hostfxr treats the folder as self-contained when it holds <app>.deps.json, or when the current
// directory holds no <app>.runtimeconfig.json: do not start a tool that has no .deps.json with
// its own folder as the current directory.
//
// Exit code 127: the program could not be started.
#include <dlfcn.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef int (*hostfxr_main_startupinfo_fn)(int argc, const char **argv, const char *host_path,
                                           const char *dotnet_root, const char *app_path);

int main(int argc, char **argv) {
    // Started through a link called <folder>/<name> with <folder>/<name>.dll beside it, it is that
    // program's own starter, as apphost would be: the arguments are all the program's.
    char named[PATH_MAX + 8];
    int by_name = 0;
    const char *self = strrchr(argv[0], '/');
    if (self != NULL && strstr(self, ".so") == NULL) {
        snprintf(named, sizeof named, "%s.dll", argv[0]);
        by_name = access(named, R_OK) == 0;
    }
    if (!by_name && argc < 2) {
        fprintf(stderr, "usage: k2cdotnet <app.dll> [arguments...]\n");
        return 127;
    }
    char app[PATH_MAX];
    if (realpath(by_name ? named : argv[1], app) == NULL) {
        fprintf(stderr, "k2cdotnet: %s: not found\n", by_name ? named : argv[1]);
        return 127;
    }
    char root[PATH_MAX];
    snprintf(root, sizeof root, "%s", app);
    char *slash = strrchr(root, '/');
    if (slash == NULL || slash == root) {
        fprintf(stderr, "k2cdotnet: %s has no folder\n", app);
        return 127;
    }
    *slash = '\0';
    char host[PATH_MAX];
    ssize_t length = readlink("/proc/self/exe", host, sizeof host - 1);
    if (length <= 0) {
        snprintf(host, sizeof host, "%s", argv[0]);
    } else {
        host[length] = '\0';
    }
    char fxr[PATH_MAX + 16];
    snprintf(fxr, sizeof fxr, "%s/libhostfxr.so", root);
    void *library = dlopen(fxr, RTLD_NOW | RTLD_GLOBAL);
    if (library == NULL) {
        fprintf(stderr, "k2cdotnet: %s\n", dlerror());
        return 127;
    }
    hostfxr_main_startupinfo_fn start = (hostfxr_main_startupinfo_fn) dlsym(library, "hostfxr_main_startupinfo");
    if (start == NULL) {
        fprintf(stderr, "k2cdotnet: %s has no hostfxr_main_startupinfo\n", fxr);
        return 127;
    }
    // The program sees: argv[0] the starter, then its own arguments.
    if (by_name) {
        argv[0] = host;
        return start(argc, (const char **) argv, host, root, app);
    }
    argv[1] = host;
    return start(argc - 1, (const char **) (argv + 1), host, root, app);
}
