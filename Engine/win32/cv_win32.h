/* Force-included (-include) when building the engine for Windows, for the handful of calls
 * mingw does not provide. Nothing here is referenced on Apple platforms, so the iOS and macOS
 * builds are untouched.
 */
#ifndef CV_WIN32_H
#define CV_WIN32_H

#include <fcntl.h>
#include <io.h>
#include <setjmp.h>
#include <stddef.h>
#include <string.h>
#include <sys/types.h>

/* Darwin spells the one-argument forms `_setjmp` and `_longjmp`, which is what the recompiled
 * code uses; on Windows x64 `_setjmp` also takes a frame address, and mingw's own `setjmp`
 * macro expands to that two-argument form. Both spellings therefore reach here, so the macro
 * dispatches on how many arguments it was given:
 *
 *   one argument  — from the recompiled code: go through mingw's `setjmp`, which picks the
 *                   right frame for the target. The `_setjmp` inside that expansion is left
 *                   alone, because a macro is not expanded within its own replacement, so it
 *                   reaches the real function.
 *   two arguments — from mingw's `setjmp`: call the real function, parenthesised so the name
 *                   is not taken for another macro invocation.
 */
#define CV_SETJMP_SELECT(_1, _2, NAME, ...) NAME
#define CV_SETJMP_ONE(buf) setjmp(buf)
#define CV_SETJMP_TWO(buf, frame) (_setjmp)((buf), (frame))
#define _setjmp(...) \
    CV_SETJMP_SELECT(__VA_ARGS__, CV_SETJMP_TWO, CV_SETJMP_ONE)(__VA_ARGS__)
#define _longjmp(buf, val) longjmp((buf), (val))

/* Every file the engine touches is binary. Windows opens in text mode unless told otherwise,
 * which turns CR LF pairs into LF and makes a voice's data read short, so the flag is added
 * here rather than at each call site. The guest's own `fopen` calls already pass "rb". */
#define open(path, ...) _open((path), __VA_ARGS__ | _O_BINARY)

static inline int getpagesize(void) { return 4096; }

/* Positional read. The engine only ever reads, and never from two threads at once on the same
 * descriptor, so seeking and reading is equivalent. */
static inline ssize_t pread(int fd, void *buf, size_t count, off_t off) {
    if (_lseeki64(fd, (long long)off, 0 /* SEEK_SET */) < 0) return -1;
    return (ssize_t)_read(fd, buf, (unsigned)count);
}

static inline size_t strlcpy(char *dst, const char *src, size_t size) {
    size_t len = strlen(src);
    if (size) {
        size_t n = len < size - 1 ? len : size - 1;
        memcpy(dst, src, n);
        dst[n] = 0;
    }
    return len;
}

static inline size_t strlcat(char *dst, const char *src, size_t size) {
    size_t used = strnlen(dst, size);
    size_t len = strlen(src);
    if (used < size) {
        size_t room = size - used - 1;
        size_t n = len < room ? len : room;
        memcpy(dst + used, src, n);
        dst[used + n] = 0;
    }
    return used + len;
}

#endif
