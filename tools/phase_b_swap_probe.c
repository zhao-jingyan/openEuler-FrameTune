/* 诊断专用：只给本 demo 的 GLX/EGL swap 调用计时，不改变参数或交换策略。 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdatomic.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#define CAPACITY 8192
struct event { int64_t begin, end; long tid; const char *api; };
static struct event events[CAPACITY];
static _Atomic unsigned used;
static void (*glx_next)(void *, unsigned long);
static unsigned (*egl_next)(void *, void *);

static int64_t now_ns(void) {
    struct timespec time;
    if (clock_gettime(CLOCK_MONOTONIC, &time))
        _exit(123);
    return (int64_t)time.tv_sec * 1000000000 + time.tv_nsec;
}

static void save_event(int64_t begin, int64_t end, const char *api) {
    unsigned idx = atomic_fetch_add_explicit(&used, 1, memory_order_relaxed);
    if (idx < CAPACITY)
        events[idx] = (struct event){begin, end, syscall(SYS_gettid), api};
}

static pthread_once_t glx_once = PTHREAD_ONCE_INIT;
static pthread_once_t egl_once = PTHREAD_ONCE_INIT;

static void *real_symbol(const char *library, const char *symbol) {
    void *fn = dlsym(RTLD_NEXT, symbol);
    if (!fn) {
        /* Qt 可把平台插件局部加载；这时从对应 loader 的句柄查找。 */
        void *handle = dlopen(library, RTLD_LAZY | RTLD_NOLOAD);
        if (handle)
            fn = dlsym(handle, symbol);
    }
    return fn;
}

static void load_glx(void) { glx_next = real_symbol("libGLX.so.0", "glXSwapBuffers"); }
static void load_egl(void) { egl_next = real_symbol("libEGL.so.1", "eglSwapBuffers"); }

void glXSwapBuffers(void *display, unsigned long drawable) {
    pthread_once(&glx_once, load_glx);
    if (!glx_next)
        _exit(124);
    int previous = errno;
    int64_t begin = now_ns();
    errno = previous;
    glx_next(display, drawable);
    int actual = errno;
    save_event(begin, now_ns(), "glXSwapBuffers");
    errno = actual;
}

unsigned eglSwapBuffers(void *display, void *surface) {
    pthread_once(&egl_once, load_egl);
    if (!egl_next)
        _exit(125);
    int previous = errno;
    int64_t begin = now_ns();
    errno = previous;
    unsigned ok = egl_next(display, surface);
    int actual = errno;
    save_event(begin, now_ns(), "eglSwapBuffers");
    errno = actual;
    return ok;
}

__attribute__((destructor)) static void dump(void) {
    /* 运行中不写热路径日志，退出时一次性导出。 */
    const char *path = getenv("FRAMETUNE_SWAP_TRACE");
    unsigned count = atomic_load_explicit(&used, memory_order_relaxed);
    if (!path)
        return;
    FILE *file = fopen(path, "wx");
    if (!file) {
        perror("FrameTune swap probe");
        return;
    }
    fprintf(file, "begin_ns,end_ns,tid,api\n");
    for (unsigned i = 0; i < count && i < CAPACITY; ++i) {
        const struct event *event = &events[i];
        fprintf(file, "%lld,%lld,%ld,%s\n", (long long)event->begin, (long long)event->end, event->tid, event->api);
    }
    if (count > CAPACITY)
        fprintf(file, "0,0,0,LOSS\n");
    fclose(file);
}
