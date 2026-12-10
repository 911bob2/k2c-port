// SPDX-License-Identifier: AGPL-3.0-or-later
//
// fileheap: a malloc whose heap is a file, preloaded into one tool of the browser build.
//
//     LD_PRELOAD=libfileheap.so K2C_HEAP_FILE=<file> K2C_HEAP_MB=<largest size> <tool> ...
//
// Two steps of the browser build need more memory than any phone has: the compile of il2cpp's
// invoker table and wasm-opt (docs/patchers/phone-patcher-web.md). An app cannot add swap. So
// the heap is one shared mapping of a sparse file in the app's storage, handed out by Doug Lea's
// malloc as an "mspace": the kernel writes the heap's pages to the file and drops them from
// memory when it is short, as it does for any file it has mapped. Android's own allocator also
// stops a tool early ("Can't populate more pages for size class"); this one has no such limit.
//
// Without K2C_HEAP_FILE the C library's allocator is used. Not built into the APK: the build
// compiles this file on the device (k2c/phoneweb.py, build_fileheap) together with dlmalloc.c
// from Emscripten's sources in Unity's parts (public domain; -I names its folder).
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#define ONLY_MSPACES 1
#define MSPACES 1
#define USE_LOCKS 1
#define HAVE_MMAP 0
#define HAVE_MORECORE 0
#define NO_MALLINFO 1
#define NO_MALLOC_STATS 1
#define MALLOC_ALIGNMENT ((size_t)16U)
#define MALLOC_FAILURE_ACTION errno = ENOMEM;
#include "dlmalloc.c"

static void *(*real_malloc)(size_t);
static void (*real_free)(void *);
static void *(*real_calloc)(size_t, size_t);
static void *(*real_realloc)(void *, size_t);
static void *(*real_memalign)(size_t, size_t);
static size_t (*real_usable)(const void *);

static mspace heap;
static char *heap_base;
static size_t heap_size;
static volatile int state;                 // 0 not started, 2 ready
static pthread_mutex_t start_lock = PTHREAD_MUTEX_INITIALIZER;
static volatile int starting_flag;
static pthread_t starter;
// No thread-local storage here: its first use allocates, which would come back into malloc.
#define starting (starting_flag && pthread_equal(starter, pthread_self()))

// While the allocator starts (dlsym and getenv may allocate) memory comes from here. Each
// block has its size in the 16 bytes before it, so that realloc knows how much to copy.
static _Alignas(16) char boot[1 << 16];
static size_t boot_used;

static int in_heap(const void *p) {
    return heap_base && (const char *) p >= heap_base && (const char *) p < heap_base + heap_size;
}

static int in_boot(const void *p) {
    return (const char *) p >= boot && (const char *) p < boot + sizeof boot;
}

static void *boot_alloc(size_t n) {
    size_t at = (boot_used + 15) & ~(size_t) 15;
    if (n > sizeof boot || at + 16 + n > sizeof boot) {
        return NULL;
    }
    boot_used = at + 16 + n;
    memcpy(boot + at, &n, sizeof n);
    return boot + at + 16;
}

static size_t boot_size(const void *p) {
    size_t n;
    memcpy(&n, (const char *) p - 16, sizeof n);
    return n;
}

static void say(const char *text) {
    ssize_t ignored = write(2, text, strlen(text));
    (void) ignored;
}

static void start(void) {
    if (state == 2) {
        return;
    }
    pthread_mutex_lock(&start_lock);
    if (state != 2) {
        starter = pthread_self();
        starting_flag = 1;
        real_malloc = dlsym(RTLD_NEXT, "malloc");
        real_free = dlsym(RTLD_NEXT, "free");
        real_calloc = dlsym(RTLD_NEXT, "calloc");
        real_realloc = dlsym(RTLD_NEXT, "realloc");
        real_memalign = dlsym(RTLD_NEXT, "memalign");
        real_usable = dlsym(RTLD_NEXT, "malloc_usable_size");
        const char *path = getenv("K2C_HEAP_FILE");
        const char *mb = getenv("K2C_HEAP_MB");
        if (path && *path) {
            size_t size = (size_t) (mb ? strtoull(mb, NULL, 10) : 8192) << 20;
            int fd = open(path, O_RDWR | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
            if (fd >= 0 && ftruncate(fd, (off_t) size) == 0) {
                void *base = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_NORESERVE, fd, 0);
                if (base != MAP_FAILED) {
                    heap = create_mspace_with_base(base, size, 1);
                    if (heap) {
                        heap_base = base;
                        heap_size = size;
                    }
                }
            }
            if (fd >= 0) {
                close(fd);
            }
            if (!heap) {
                say("fileheap: the heap file could not be set up; using the usual allocator\n");
            }
        }
        starting_flag = 0;
        state = 2;
    }
    pthread_mutex_unlock(&start_lock);
}

void *malloc(size_t n) {
    if (starting) {
        return boot_alloc(n);
    }
    start();
    return heap ? mspace_malloc(heap, n) : real_malloc(n);
}

void free(void *p) {
    if (!p || in_boot(p)) {
        return;
    }
    if (in_heap(p)) {
        mspace_free(heap, p);
        return;
    }
    if (state != 2) {
        return;
    }
    real_free(p);
}

void *calloc(size_t a, size_t b) {
    if (b && a > SIZE_MAX / b) {
        errno = ENOMEM;
        return NULL;
    }
    if (starting) {
        void *p = boot_alloc(a * b);
        if (p) {
            memset(p, 0, a * b);
        }
        return p;
    }
    start();
    return heap ? mspace_calloc(heap, a, b) : real_calloc(a, b);
}

void *realloc(void *p, size_t n) {
    if (!p) {
        return malloc(n);
    }
    start();
    if (in_heap(p)) {
        return mspace_realloc(heap, p, n);
    }
    if (in_boot(p)) {
        void *q = malloc(n);
        size_t old = boot_size(p);
        if (q) {
            memcpy(q, p, old < n ? old : n);
        }
        return q;
    }
    if (!heap) {
        return real_realloc(p, n);
    }
    size_t old = real_usable(p);
    void *q = mspace_malloc(heap, n);
    if (q) {
        memcpy(q, p, old < n ? old : n);
        real_free(p);
    }
    return q;
}

void *memalign(size_t align, size_t n) {
    start();
    return heap ? mspace_memalign(heap, align, n) : real_memalign(align, n);
}

int posix_memalign(void **out, size_t align, size_t n) {
    void *p = memalign(align < sizeof(void *) ? sizeof(void *) : align, n);
    if (!p) {
        return ENOMEM;
    }
    *out = p;
    return 0;
}

void *aligned_alloc(size_t align, size_t n) {
    return memalign(align, n);
}

void *valloc(size_t n) {
    return memalign(4096, n);
}

size_t malloc_usable_size(const void *p) {
    if (!p) {
        return 0;
    }
    if (in_heap(p)) {
        return mspace_usable_size(p);
    }
    if (in_boot(p)) {
        return boot_size(p);
    }
    start();
    return real_usable(p);
}
