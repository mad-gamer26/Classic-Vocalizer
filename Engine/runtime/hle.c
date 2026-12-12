/*
 * Host implementations of the iOS 4 libSystem / CoreFoundation imports used by
 * the Vocalizer engine and voiced's platform layer.
 *
 * Calling convention (iOS armv7): word args in r0-r3 then stack; 64-bit values
 * occupy two words (4-byte aligned); return in r0 (r1 for the high word).
 */
#include "vm.h"

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

void vm_longjmp(CPU *c);

#define ARG(i) garg(c, (i))
#define RET(v) (c->r[0] = (uint32_t)(v))
#define VMOF(c) ((c)->vm)
#define P(a) ((char *)gptr(c->vm, (a)))

static void fatal(CPU *c, const char *why) { vm_trap(c, c->r[14], why); }

/* ------------------------------------------------------------ guest strings */

static uint32_t gstrlen(CPU *c, uint32_t a) {
    uint32_t n = 0;
    while (ld8(c->mem, a + n)) n++;
    return n;
}

/* host copy of a guest C string (caller frees) */
static char *hstr(CPU *c, uint32_t a) {
    uint32_t n = gstrlen(c, a);
    char *s = malloc(n + 1);
    for (uint32_t i = 0; i < n; i++) s[i] = (char)ld8(c->mem, a + i);
    s[n] = 0;
    return s;
}

/* ------------------------------------------------------------------- memory */

static void H_malloc(CPU *c) { RET(vm_malloc(c->vm, ARG(0))); }
static void H_calloc(CPU *c) {
    uint64_t n = (uint64_t)ARG(0) * ARG(1);
    if (n > 0x7fffffff) { RET(0); return; }
    uint32_t a = vm_malloc(c->vm, (uint32_t)n);
    if (a) memset(gptr(c->vm, a), 0, (size_t)n);
    RET(a);
}
static void H_free(CPU *c) { vm_free(c->vm, ARG(0)); }
static void H_malloc_size(CPU *c) { RET(vm_malloc_size(c->vm, ARG(0))); }
static void H_realloc(CPU *c) {
    uint32_t p = ARG(0), n = ARG(1);
    if (!p) { RET(vm_malloc(c->vm, n)); return; }
    uint32_t old = vm_malloc_size(c->vm, p);
    if (n <= old) { RET(p); return; }
    uint32_t a = vm_malloc(c->vm, n);
    if (a) {
        memcpy(gptr(c->vm, a), gptr(c->vm, p), old);
        vm_free(c->vm, p);
    }
    RET(a);
}

static void H_memcpy(CPU *c) { memmove(P(ARG(0)), P(ARG(1)), ARG(2)); RET(ARG(0)); }
static void H_memset(CPU *c) { memset(P(ARG(0)), (int)ARG(1), ARG(2)); RET(ARG(0)); }
static void H_memcmp(CPU *c) { RET(memcmp(P(ARG(0)), P(ARG(1)), ARG(2))); }
static void H_memchr(CPU *c) {
    char *s = P(ARG(0));
    char *r = memchr(s, (int)ARG(1), ARG(2));
    RET(r ? ARG(0) + (uint32_t)(r - s) : 0);
}
static void H_strlen(CPU *c) { RET(strlen(P(ARG(0)))); }
static void H_strcmp(CPU *c) { RET(strcmp(P(ARG(0)), P(ARG(1)))); }
static void H_strncmp(CPU *c) { RET(strncmp(P(ARG(0)), P(ARG(1)), ARG(2))); }
static void H_strcpy(CPU *c) { memmove(P(ARG(0)), P(ARG(1)), strlen(P(ARG(1))) + 1); RET(ARG(0)); }
static void H_strncpy(CPU *c) { strncpy(P(ARG(0)), P(ARG(1)), ARG(2)); RET(ARG(0)); }
static void H_strlcpy(CPU *c) { RET(strlcpy(P(ARG(0)), P(ARG(1)), ARG(2))); }
static void H_strlcat(CPU *c) { RET(strlcat(P(ARG(0)), P(ARG(1)), ARG(2))); }
static void H_strcat(CPU *c) { strcat(P(ARG(0)), P(ARG(1))); RET(ARG(0)); }
static void H_strncat(CPU *c) { strncat(P(ARG(0)), P(ARG(1)), ARG(2)); RET(ARG(0)); }
static void H_strchr(CPU *c) {
    char *s = P(ARG(0));
    char *r = strchr(s, (int)(ARG(1) & 0xff));
    RET(r ? ARG(0) + (uint32_t)(r - s) : 0);
}
static void H_strrchr(CPU *c) {
    char *s = P(ARG(0));
    char *r = strrchr(s, (int)(ARG(1) & 0xff));
    RET(r ? ARG(0) + (uint32_t)(r - s) : 0);
}
static void H_strstr(CPU *c) {
    char *s = P(ARG(0));
    char *r = strstr(s, P(ARG(1)));
    RET(r ? ARG(0) + (uint32_t)(r - s) : 0);
}
static void H_strpbrk(CPU *c) {
    char *s = P(ARG(0));
    char *r = strpbrk(s, P(ARG(1)));
    RET(r ? ARG(0) + (uint32_t)(r - s) : 0);
}
static void H_strspn(CPU *c) { RET(strspn(P(ARG(0)), P(ARG(1)))); }
static void H_strtol(CPU *c) {
    char *s = P(ARG(0)), *end;
    long v = strtol(s, &end, (int)ARG(2));
    if (v > INT32_MAX) v = INT32_MAX;
    if (v < INT32_MIN) v = INT32_MIN;
    if (ARG(1)) st32(c->mem, ARG(1), ARG(0) + (uint32_t)(end - s));
    RET((int32_t)v);
}
static void H_strtoul(CPU *c) {
    char *s = P(ARG(0)), *end;
    unsigned long v = strtoul(s, &end, (int)ARG(2));
    if (v > UINT32_MAX) v = UINT32_MAX;
    if (ARG(1)) st32(c->mem, ARG(1), ARG(0) + (uint32_t)(end - s));
    RET(v);
}
static void H_atoi(CPU *c) { RET(atoi(P(ARG(0)))); }
static void H_tolower(CPU *c) { uint32_t ch = ARG(0); RET(ch < 128 ? (uint32_t)tolower((int)ch) : ch); }
static void H_toupper(CPU *c) { uint32_t ch = ARG(0); RET(ch < 128 ? (uint32_t)toupper((int)ch) : ch); }

/* ------------------------------------------------------------------- arith */

static void H_divsi3(CPU *c) {
    int32_t a = (int32_t)ARG(0), b = (int32_t)ARG(1);
    RET(b == 0 ? 0 : (b == -1 ? (uint32_t)(-(int64_t)a) : (uint32_t)(a / b)));
}
static void H_modsi3(CPU *c) {
    int32_t a = (int32_t)ARG(0), b = (int32_t)ARG(1);
    RET(b == 0 || b == -1 ? 0 : (uint32_t)(a % b));
}
static void H_udivsi3(CPU *c) { uint32_t b = ARG(1); RET(b ? ARG(0) / b : 0); }
/* compiler-rt's combined forms: quotient returned, remainder through the third argument */
/* 64-bit helpers: the pairs arrive in r0:r1 and r2:r3 and come back in r0:r1 */
static uint64_t arg64(CPU *c, int i) { return (uint64_t)ARG(i) | ((uint64_t)ARG(i + 1) << 32); }
static void ret64(CPU *c, uint64_t v) { c->r[0] = (uint32_t)v; c->r[1] = (uint32_t)(v >> 32); }
static void H_divdi3(CPU *c) {
    int64_t a = (int64_t)arg64(c, 0), b = (int64_t)arg64(c, 2);
    ret64(c, (uint64_t)(b == 0 ? 0 : (b == -1 && a == INT64_MIN ? a : a / b)));
}
static void H_moddi3(CPU *c) {
    int64_t a = (int64_t)arg64(c, 0), b = (int64_t)arg64(c, 2);
    ret64(c, (uint64_t)(b == 0 || (b == -1 && a == INT64_MIN) ? 0 : a % b));
}
static void H_udivdi3(CPU *c) {
    uint64_t a = arg64(c, 0), b = arg64(c, 2);
    ret64(c, b ? a / b : 0);
}
static void H_umoddi3(CPU *c) {
    uint64_t a = arg64(c, 0), b = arg64(c, 2);
    ret64(c, b ? a % b : 0);
}

static void H_divmodsi4(CPU *c) {
    int32_t a = (int32_t)ARG(0), b = (int32_t)ARG(1);
    int32_t q = (b == 0 || (b == -1 && a == INT32_MIN)) ? 0 : a / b;
    int32_t r = (b == 0 || (b == -1 && a == INT32_MIN)) ? 0 : a % b;
    if (ARG(2)) st32(c->mem, ARG(2), (uint32_t)r);
    RET((uint32_t)q);
}
static void H_udivmodsi4(CPU *c) {
    uint32_t a = ARG(0), b = ARG(1);
    if (ARG(2)) st32(c->mem, ARG(2), b ? a % b : 0);
    RET(b ? a / b : 0);
}
static void H_umodsi3(CPU *c) { uint32_t b = ARG(1); RET(b ? ARG(0) % b : 0); }
static void H_floor(CPU *c) {
    uint64_t bits = (uint64_t)ARG(0) | ((uint64_t)ARG(1) << 32);
    double d;
    memcpy(&d, &bits, 8);
    d = floor(d);
    memcpy(&bits, &d, 8);
    c->r[0] = (uint32_t)bits;
    c->r[1] = (uint32_t)(bits >> 32);
}
static void H_lroundf(CPU *c) {
    uint32_t u = ARG(0);
    float f;
    memcpy(&f, &u, 4);
    RET((int32_t)lroundf(f));
}

/* ----------------------------------------------------------------- threads */

static void H_ret0(CPU *c) { RET(0); }
static void H_pthread_self(CPU *c) { RET(0x1000); }
static void H_pthread_once(CPU *c) {
    uint32_t once = ARG(0), fn = ARG(1);
    /* pthread_once_t on armv7: { long sig; char opaque[4]; } — use opaque[0] as done flag */
    if (ld8(c->mem, once + 4) == 0) {
        st8(c->mem, once + 4, 1);
        vm_guest_call(c->vm, fn, 0, NULL);
    }
    RET(0);
}
static void H_pthread_key_create(CPU *c) {
    VM *vm = c->vm;
    if (vm->npthread_keys >= 63) { RET(EAGAIN); return; }
    uint32_t k = ++vm->npthread_keys;
    vm->pthread_keys[k] = 0;
    st32(c->mem, ARG(0), k);
    RET(0);
}
static void H_pthread_getspecific(CPU *c) { uint32_t k = ARG(0); RET(k < 64 ? c->vm->pthread_keys[k] : 0); }
static void H_pthread_setspecific(CPU *c) {
    uint32_t k = ARG(0);
    if (k < 64) c->vm->pthread_keys[k] = ARG(1);
    RET(0);
}

/* ------------------------------------------------------------------- qsort
 * Stable merge sort; comparator is guest code. */

typedef struct { CPU *c; uint32_t cmp, a, b, size; } SortCtx;

static int sort_cmp(SortCtx *s, uint32_t x, uint32_t y) {
    uint32_t args[2] = {x, y};
    return (int32_t)vm_guest_call(s->c->vm, s->cmp, 2, args);
}

static void H_qsort(CPU *c) {
    uint32_t base = ARG(0), n = ARG(1), size = ARG(2), cmp = ARG(3);
    if (n < 2 || size == 0) return;
    VM *vm = c->vm;
    uint32_t tmp = vm_malloc(vm, n * size);
    if (!tmp) fatal(c, "qsort: out of memory");
    SortCtx s = {c, cmp, 0, 0, size};
    uint8_t *m = c->mem;
    /* bottom-up merge sort between base and tmp (both guest memory) */
    uint32_t src = base, dst = tmp;
    for (uint32_t width = 1; width < n; width *= 2) {
        for (uint32_t lo = 0; lo < n; lo += 2 * width) {
            uint32_t mid = lo + width < n ? lo + width : n;
            uint32_t hi = lo + 2 * width < n ? lo + 2 * width : n;
            uint32_t i = lo, j = mid, k = lo;
            while (i < mid && j < hi) {
                if (sort_cmp(&s, src + i * size, src + j * size) <= 0) {
                    memcpy(m + ((dst + k * size) & GMASK), m + ((src + i * size) & GMASK), size); i++;
                } else {
                    memcpy(m + ((dst + k * size) & GMASK), m + ((src + j * size) & GMASK), size); j++;
                }
                k++;
            }
            while (i < mid) { memcpy(m + ((dst + k * size) & GMASK), m + ((src + i * size) & GMASK), size); i++; k++; }
            while (j < hi) { memcpy(m + ((dst + k * size) & GMASK), m + ((src + j * size) & GMASK), size); j++; k++; }
        }
        uint32_t t = src; src = dst; dst = t;
    }
    if (src != base) memcpy(m + (base & GMASK), m + (src & GMASK), (size_t)n * size);
    vm_free(vm, tmp);
}

/* ------------------------------------------------------------------ errors */

static void H_assert_rtn(CPU *c) {
    char buf[400];
    char *fn = hstr(c, ARG(0)), *file = hstr(c, ARG(1)), *expr = hstr(c, ARG(3));
    snprintf(buf, sizeof buf, "assertion failed: %s (%s:%u %s)", expr, file, ARG(2), fn);
    free(fn); free(file); free(expr);
    fatal(c, buf);
}
static void H_abort(CPU *c) { fatal(c, "abort() called"); }
static void H_exit(CPU *c) { fatal(c, "exit() called"); }
static void H_error(CPU *c) { RET(c->vm->g_errno); }
static void H_strerror(CPU *c) {
    static const char msg[] = "error";
    memcpy(P(c->vm->g_errno + 8), msg, sizeof msg);
    RET(c->vm->g_errno + 8);
}
static void H_longjmp(CPU *c) { vm_longjmp(c); }
/* Names the missing libc function, so bringing up a new engine says what it needs. */
static void H_unimplemented(CPU *c) {
    VM *vm = c->vm;
    const char *name = vm->current_import < vm->image->nimports
                     ? vm->image->import_names[vm->current_import] : "?";
    char why[160];
    snprintf(why, sizeof why, "call to unimplemented import %s", name);
    fatal(c, why);
}

/* ------------------------------------------------------------------- files */

static int file_slot(CPU *c, uint32_t handle) {
    for (int i = 0; i < VM_MAX_FILES; i++)
        if (c->vm->files[i] && c->vm->file_guest[i] == handle) return i;
    return -1;
}
static FILE *hfile(CPU *c, uint32_t handle) {
    int i = file_slot(c, handle);
    return i < 0 ? NULL : c->vm->files[i];
}

static void H_fopen(CPU *c) {
    char *path = hstr(c, ARG(0)), *mode = hstr(c, ARG(1));
    FILE *f = fopen(path, mode);
    free(path); free(mode);
    if (!f) { c->vm->g_errno = errno; RET(0); return; }
    for (int i = 0; i < VM_MAX_FILES; i++) {
        if (!c->vm->files[i]) {
            uint32_t h = vm_malloc(c->vm, 16);
            c->vm->files[i] = f;
            c->vm->file_guest[i] = h;
            RET(h);
            return;
        }
    }
    fclose(f);
    RET(0);
}
static void H_fclose(CPU *c) {
    int i = file_slot(c, ARG(0));
    if (i < 0) { RET(-1); return; }
    if (c->vm->files[i] != stderr) fclose(c->vm->files[i]);
    c->vm->files[i] = NULL;
    vm_free(c->vm, c->vm->file_guest[i]);
    RET(0);
}
static void H_fread(CPU *c) {
    FILE *f = hfile(c, ARG(3));
    RET(f ? fread(P(ARG(0)), ARG(1), ARG(2), f) : 0);
}
static void H_fwrite(CPU *c) {
    FILE *f = hfile(c, ARG(3));
    if (f == stderr) { if (c->vm->log_enabled) fwrite(P(ARG(0)), ARG(1), ARG(2), stderr); RET(ARG(2)); return; }
    RET(f ? fwrite(P(ARG(0)), ARG(1), ARG(2), f) : 0);
}
static void H_fseek(CPU *c) {
    FILE *f = hfile(c, ARG(0));
    RET(f ? fseek(f, (int32_t)ARG(1), (int)ARG(2)) : -1);
}
static void H_ftell(CPU *c) { FILE *f = hfile(c, ARG(0)); RET(f ? (uint32_t)ftell(f) : (uint32_t)-1); }
static void H_ferror(CPU *c) { FILE *f = hfile(c, ARG(0)); RET(f ? ferror(f) : 1); }
static void H_fflush(CPU *c) { RET(0); }
static void H_fileno(CPU *c) { FILE *f = hfile(c, ARG(0)); RET(f ? fileno(f) : -1); }

/* iOS 4 armv7 struct stat (64-bit inode variant): st_mode @4, st_size @60 (int64), st_blksize @76 */
static void put_stat(CPU *c, uint32_t buf, const struct stat *st) {
    memset(P(buf), 0, 108);
    st32(c->mem, buf + 0, (uint32_t)st->st_dev);
    st16(c->mem, buf + 4, st->st_mode);
    st16(c->mem, buf + 6, (uint32_t)st->st_nlink);
    st32(c->mem, buf + 8, (uint32_t)st->st_ino);
    st32(c->mem, buf + 60, (uint32_t)st->st_size);
    st32(c->mem, buf + 64, (uint32_t)((uint64_t)st->st_size >> 32));
    st32(c->mem, buf + 76, 4096);
}
static void H_stat(CPU *c) {
    char *path = hstr(c, ARG(0));
    struct stat st;
    int r = stat(path, &st);
    free(path);
    if (r) { c->vm->g_errno = errno; RET(-1); return; }
    put_stat(c, ARG(1), &st);
    RET(0);
}
static void H_fstat(CPU *c) {
    struct stat st;
    if (fstat((int)ARG(0), &st)) { c->vm->g_errno = errno; RET(-1); return; }
    put_stat(c, ARG(1), &st);
    RET(0);
}
static void H_open(CPU *c) {
    char *path = hstr(c, ARG(0));
    int fd = open(path, O_RDONLY);
    free(path);
    if (fd < 0) c->vm->g_errno = errno;
    RET(fd);
}
static void H_close(CPU *c) { RET(close((int)ARG(0))); }
static void H_mmap(CPU *c) {
    /* mmap(addr, len, prot, flags, fd, off_t off) — off is 64-bit at stack+4 */
    uint32_t len = ARG(1), fd = ARG(4), off = ARG(5);
    RET(vm_map_file(c->vm, (int)fd, len, off));
}
static void H_munmap(CPU *c) { vm_unmap(c->vm, ARG(0), ARG(1)); RET(0); }
static void H_sysconf(CPU *c) { RET(4096); }
static void H_getpagesize(CPU *c) { RET(4096); }
/* memset_pattern4/8/16: fill with a repeating 4, 8 or 16-byte pattern */
static void fill_pattern(CPU *c, unsigned size) {
    uint32_t dst = ARG(0), pat = ARG(1), n = ARG(2);
    for (uint32_t i = 0; i < n; i++) st8(c->mem, dst + i, ld8(c->mem, pat + i % size));
}
static void H_memset_pattern4(CPU *c) { fill_pattern(c, 4); }
static void H_memset_pattern8(CPU *c) { fill_pattern(c, 8); }
static void H_memset_pattern16(CPU *c) { fill_pattern(c, 16); }
static void H_ftime(CPU *c) { memset(P(ARG(0)), 0, 12); RET(0); }
static void H_times(CPU *c) { memset(P(ARG(0)), 0, 16); RET(0); }
static void H_mach_absolute_time(CPU *c) { c->r[0] = 0; c->r[1] = 0; }
static void H_CFAbsoluteTimeGetCurrent(CPU *c) { c->r[0] = 0; c->r[1] = 0; }

/* ------------------------------------------------------------------ printf */

typedef struct { CPU *c; int kind; uint32_t next; } ArgSrc;  /* kind 0: arg index, 1: va_list ptr */

static uint32_t arg_next(ArgSrc *s) {
    if (s->kind == 0) return garg(s->c, (int)s->next++);
    uint32_t v = ld32(s->c->mem, s->next);
    s->next += 4;
    return v;
}

static size_t gformat(CPU *c, const char *fmt, ArgSrc *src, char *out, size_t cap) {
    size_t n = 0;
#define PUT(ch) do { if (n + 1 < cap) out[n] = (ch); n++; } while (0)
    for (const char *p = fmt; *p; p++) {
        if (*p != '%') { PUT(*p); continue; }
        char spec[32];
        int k = 0;
        spec[k++] = '%';
        p++;
        while (*p && strchr("-+ #0", *p) && k < 20) spec[k++] = *p++;
        if (*p == '*') { k += snprintf(spec + k, sizeof spec - (size_t)k, "%d", (int32_t)arg_next(src)); p++; }
        while (*p >= '0' && *p <= '9' && k < 26) spec[k++] = *p++;
        if (*p == '.') {
            spec[k++] = *p++;
            if (*p == '*') { k += snprintf(spec + k, sizeof spec - (size_t)k, "%d", (int32_t)arg_next(src)); p++; }
            while (*p >= '0' && *p <= '9' && k < 28) spec[k++] = *p++;
        }
        int lng = 0, hlf = 0;
        while (*p && strchr("hlLqjzt", *p)) {
            if (*p == 'l') lng++;
            if (*p == 'q' || *p == 'L') lng = 2;
            if (*p == 'h') hlf++;
            p++;
        }
        char conv = *p;
        if (!conv) break;
        char tmp[512];
        int w = 0;
        switch (conv) {
        case '%': PUT('%'); continue;
        case 'd': case 'i': {
            int64_t v;
            if (lng >= 2) { uint32_t lo = arg_next(src), hi = arg_next(src); v = (int64_t)((uint64_t)hi << 32 | lo); }
            else v = (int32_t)arg_next(src);
            if (hlf == 1) v = (int16_t)v;
            if (hlf >= 2) v = (int8_t)v;
            spec[k++] = 'l'; spec[k++] = 'l'; spec[k++] = conv; spec[k] = 0;
            w = snprintf(tmp, sizeof tmp, spec, (long long)v);
            break;
        }
        case 'u': case 'x': case 'X': case 'o': {
            uint64_t v;
            if (lng >= 2) { uint32_t lo = arg_next(src), hi = arg_next(src); v = (uint64_t)hi << 32 | lo; }
            else v = arg_next(src);
            if (hlf == 1) v = (uint16_t)v;
            if (hlf >= 2) v = (uint8_t)v;
            spec[k++] = 'l'; spec[k++] = 'l'; spec[k++] = conv; spec[k] = 0;
            w = snprintf(tmp, sizeof tmp, spec, (unsigned long long)v);
            break;
        }
        case 'c':
            spec[k++] = 'c'; spec[k] = 0;
            w = snprintf(tmp, sizeof tmp, spec, (int)(arg_next(src) & 0xff));
            break;
        case 's': {
            uint32_t a = arg_next(src);
            char *s = a ? hstr(c, a) : strdup("(null)");
            spec[k++] = 's'; spec[k] = 0;
            w = snprintf(tmp, sizeof tmp, spec, s);
            free(s);
            break;
        }
        case 'p':
            w = snprintf(tmp, sizeof tmp, "0x%x", arg_next(src));
            break;
        case 'f': case 'F': case 'e': case 'E': case 'g': case 'G': {
            uint32_t lo = arg_next(src), hi = arg_next(src);
            uint64_t bits = (uint64_t)hi << 32 | lo;
            double d;
            memcpy(&d, &bits, 8);
            spec[k++] = conv; spec[k] = 0;
            w = snprintf(tmp, sizeof tmp, spec, d);
            break;
        }
        default:
            w = snprintf(tmp, sizeof tmp, "%%%c", conv);
            break;
        }
        if (w > (int)sizeof tmp - 1) w = (int)sizeof tmp - 1;
        for (int i = 0; i < w; i++) PUT(tmp[i]);
    }
    if (cap) out[n < cap ? n : cap - 1] = 0;
    return n;
#undef PUT
}

static uint32_t format_to_guest(CPU *c, uint32_t dst, uint32_t cap, uint32_t fmt, const ArgSrc *src) {
    char *f = hstr(c, fmt);
    ArgSrc a1 = *src, a2 = *src;
    size_t need = gformat(c, f, &a1, NULL, 0);
    char *buf = malloc(need + 1);
    gformat(c, f, &a2, buf, need + 1);
    free(f);
    if (cap) {
        size_t w = need < cap - 1 ? need : cap - 1;
        memcpy(P(dst), buf, w);
        st8(c->mem, dst + (uint32_t)w, 0);
    }
    free(buf);
    return (uint32_t)need;
}

static void H_sprintf(CPU *c) { ArgSrc s = {c, 0, 2}; RET(format_to_guest(c, ARG(0), 0x7fffffff, ARG(1), &s)); }
static void H_sprintf_chk(CPU *c) { ArgSrc s = {c, 0, 4}; RET(format_to_guest(c, ARG(0), ARG(2), ARG(3), &s)); }
static void H_snprintf(CPU *c) { ArgSrc s = {c, 0, 3}; RET(format_to_guest(c, ARG(0), ARG(1), ARG(2), &s)); }
static void H_vsnprintf(CPU *c) { ArgSrc s = {c, 1, ARG(3)}; RET(format_to_guest(c, ARG(0), ARG(1), ARG(2), &s)); }
/* the _chk forms add "flags" and the destination's known size before the format string */
static void H_snprintf_chk(CPU *c) { ArgSrc s = {c, 0, 5}; RET(format_to_guest(c, ARG(0), ARG(1), ARG(4), &s)); }
static void H_vsnprintf_chk(CPU *c) { ArgSrc s = {c, 1, ARG(5)}; RET(format_to_guest(c, ARG(0), ARG(1), ARG(4), &s)); }
static void H_vsprintf_chk(CPU *c) { ArgSrc s = {c, 1, ARG(4)}; RET(format_to_guest(c, ARG(0), ARG(2), ARG(3), &s)); }
static void H_vsprintf(CPU *c) { ArgSrc s = {c, 1, ARG(2)}; RET(format_to_guest(c, ARG(0), 0x7fffffff, ARG(1), &s)); }

static void log_format(CPU *c, uint32_t fmt, ArgSrc *src) {
    if (!c->vm->log_enabled) return;
    char *f = hstr(c, fmt);
    char buf[2048];
    gformat(c, f, src, buf, sizeof buf);
    fputs(buf, stderr);
    free(f);
}
static void H_fprintf(CPU *c) { ArgSrc s = {c, 0, 2}; log_format(c, ARG(1), &s); RET(0); }
static void H_printf(CPU *c) { ArgSrc s = {c, 0, 1}; log_format(c, ARG(0), &s); RET(0); }
static void H_putchar(CPU *c) { RET(ARG(0)); }
static void H_fputc(CPU *c) { RET(ARG(0)); }

/* ----------------------------------------------- CFDictionary (C-string keys) */

static int dict_index(CPU *c, uint32_t h) {
    for (int i = 0; i < VM_MAX_DICTS; i++)
        if (c->vm->dict_handle[i] == h && h) return i;
    return -1;
}
/* CoreFoundation appears only in voiced's own platform layer, which uses strings as
 * dictionary keys and nothing else, so a CFString here is simply a C string on the
 * guest heap and CFRelease frees it. */
static void H_CFStringCreateWithCString(CPU *c) {
    uint32_t src = ARG(1);
    if (!src) { RET(0); return; }
    uint32_t n = gstrlen(c, src) + 1;
    uint32_t a = vm_malloc(c->vm, n);
    memcpy(P(a), P(src), n);
    RET(a);
}
static void H_CFRelease(CPU *c) {
    if (vm_malloc_size(c->vm, ARG(0))) vm_free(c->vm, ARG(0));
}
static void H_CFRetain(CPU *c) { RET(ARG(0)); }
static void H_CFStringHasPrefix(CPU *c) {
    const char *s = P(ARG(0)), *pre = P(ARG(1));
    RET(strncmp(s, pre, strlen(pre)) == 0);
}
static void H_CFStringGetCStringPtr(CPU *c) { RET(ARG(0)); }
static void H_CFStringGetCString(CPU *c) {
    strlcpy(P(ARG(1)), P(ARG(0)), ARG(2));
    RET(1);
}
static void H_CFStringGetLength(CPU *c) { RET(gstrlen(c, ARG(0))); }
static void H_CFEqual(CPU *c) { RET(strcmp(P(ARG(0)), P(ARG(1))) == 0); }

static void H_CFDictionaryCreateMutable(CPU *c) {
    for (int i = 0; i < VM_MAX_DICTS; i++) {
        if (!c->vm->dict_handle[i]) {
            c->vm->dict_handle[i] = vm_malloc(c->vm, 16);
            c->vm->dicts[i] = NULL;
            RET(c->vm->dict_handle[i]);
            return;
        }
    }
    fatal(c, "too many dictionaries");
}
static DictEntry **dict_find(CPU *c, int d, uint32_t key) {
    char *k = P(key);
    DictEntry **pe = &c->vm->dicts[d];
    while (*pe && strcmp((*pe)->key, k) != 0) pe = &(*pe)->next;
    return pe;
}
static void H_CFDictionaryGetValue(CPU *c) {
    int d = dict_index(c, ARG(0));
    if (d < 0) { RET(0); return; }
    DictEntry **pe = dict_find(c, d, ARG(1));
    RET(*pe ? (*pe)->value : 0);
}
static void H_CFDictionarySetValue(CPU *c) {
    int d = dict_index(c, ARG(0));
    if (d < 0) return;
    DictEntry **pe = dict_find(c, d, ARG(1));
    if (!*pe) {
        *pe = calloc(1, sizeof **pe);
        (*pe)->key = strdup(P(ARG(1)));
    }
    (*pe)->value = ARG(2);
}
static void H_CFDictionaryRemoveValue(CPU *c) {
    int d = dict_index(c, ARG(0));
    if (d < 0) return;
    DictEntry **pe = dict_find(c, d, ARG(1));
    if (*pe) {
        DictEntry *e = *pe;
        *pe = e->next;
        free(e->key);
        free(e);
    }
}

/* ----------------------------------------------------------- installation */

typedef struct { const char *name; HostFn fn; } Hle;
/* Darwin's isalpha() and friends call this for anything outside the ASCII fast path:
 * __maskrune(c, f) is the character's runetype bits masked with f. iPhone OS 3's engine
 * imports it; iOS 4's does not. */
static void H_maskrune(CPU *c) {
    int32_t ch = (int32_t)ARG(0);
    uint32_t f = ARG(1), t = 0;
    if (ch >= 0 && ch < 128) {
        if (isalpha(ch)) t |= 0x100;
        if (iscntrl(ch)) t |= 0x200;
        if (isdigit(ch)) t |= 0x400;
        if (isgraph(ch)) t |= 0x800;
        if (islower(ch)) t |= 0x1000;
        if (ispunct(ch)) t |= 0x2000;
        if (isspace(ch)) t |= 0x4000;
        if (isupper(ch)) t |= 0x8000;
        if (isxdigit(ch)) t |= 0x10000;
        if (ch == ' ' || ch == '\t') t |= 0x20000;
        if (isprint(ch)) t |= 0x40000;
        if (isdigit(ch)) t |= (uint32_t)(ch - '0');
        else if (ch >= 'a' && ch <= 'f') t |= (uint32_t)(ch - 'a' + 10);
        else if (ch >= 'A' && ch <= 'F') t |= (uint32_t)(ch - 'A' + 10);
    }
    RET(t & f);
}



static const Hle HLE[] = {
    {"_malloc", H_malloc}, {"_calloc", H_calloc}, {"_realloc", H_realloc}, {"_free", H_free},
    {"_malloc_size", H_malloc_size},
    {"_memcpy", H_memcpy}, {"_memmove", H_memcpy}, {"___memcpy_chk", H_memcpy}, {"___memmove_chk", H_memcpy},
    {"_memset", H_memset}, {"___memset_chk", H_memset}, {"_memcmp", H_memcmp}, {"_memchr", H_memchr},
    {"_strlen", H_strlen}, {"_strcmp", H_strcmp}, {"_strncmp", H_strncmp}, {"_strcpy", H_strcpy},
    {"___strcpy_chk", H_strcpy}, {"___strlcpy_chk", H_strlcpy}, {"___strlcat_chk", H_strlcat}, {"_strncpy", H_strncpy}, {"___strncpy_chk", H_strncpy}, {"_strlcpy", H_strlcpy},
    {"_strcat", H_strcat}, {"___strcat_chk", H_strcat}, {"_strncat", H_strncat}, {"_strchr", H_strchr},
    {"_strrchr", H_strrchr}, {"_strstr", H_strstr}, {"_strpbrk", H_strpbrk}, {"_strspn", H_strspn},
    {"_strtol", H_strtol}, {"_strtoul", H_strtoul}, {"_atoi", H_atoi}, {"___tolower", H_tolower},
    {"___toupper", H_toupper},
    {"___divsi3", H_divsi3}, {"___modsi3", H_modsi3}, {"___udivsi3", H_udivsi3}, {"___umodsi3", H_umodsi3},
    {"___divmodsi4", H_divmodsi4}, {"___udivmodsi4", H_udivmodsi4},
    {"___divdi3", H_divdi3}, {"___udivdi3", H_udivdi3},
    {"___moddi3", H_moddi3}, {"___umoddi3", H_umoddi3},
    {"___aeabi_idiv", H_divsi3}, {"___aeabi_uidiv", H_udivsi3},
    {"_floor", H_floor}, {"_lroundf", H_lroundf},
    {"_pthread_mutex_lock", H_ret0}, {"_pthread_mutex_unlock", H_ret0}, {"_pthread_mutex_init", H_ret0},
    {"_pthread_mutex_destroy", H_ret0}, {"_pthread_once", H_pthread_once}, {"_pthread_self", H_pthread_self},
    {"_pthread_key_create", H_pthread_key_create}, {"_pthread_getspecific", H_pthread_getspecific},
    {"_pthread_setspecific", H_pthread_setspecific},
    /* iOS 5 and later build their mutexes from attributes; one engine only ever runs on one
     * thread at a time here, so locking is a no-op and the attributes are ignored */
    {"_pthread_mutexattr_init", H_ret0}, {"_pthread_mutexattr_settype", H_ret0},
    {"_pthread_mutexattr_destroy", H_ret0}, {"_pthread_mutex_trylock", H_ret0},
    {"_pthread_cond_init", H_ret0}, {"_pthread_cond_destroy", H_ret0},
    {"_pthread_cond_signal", H_ret0}, {"_pthread_cond_broadcast", H_ret0},
    {"_pthread_attr_init", H_ret0}, {"_pthread_attr_destroy", H_ret0},
    {"_pthread_attr_setdetachstate", H_ret0}, {"_pthread_attr_setstacksize", H_ret0},
    {"_qsort", H_qsort}, {"_longjmp", H_longjmp},
    {"___assert_rtn", H_assert_rtn}, {"_abort", H_abort}, {"___stack_chk_fail", H_abort}, {"_exit", H_exit}, {"___error", H_error},
    {"_strerror", H_strerror},
    {"_fopen", H_fopen}, {"_fclose", H_fclose}, {"_fread", H_fread}, {"_fwrite", H_fwrite}, {"_fseek", H_fseek},
    {"_ftell", H_ftell}, {"_ferror", H_ferror}, {"_fflush", H_fflush}, {"_fileno", H_fileno},
    {"_fprintf", H_fprintf}, {"_printf", H_printf}, {"_sprintf", H_sprintf}, {"___sprintf_chk", H_sprintf_chk},
    {"_snprintf", H_snprintf}, {"_vsnprintf", H_vsnprintf}, {"_vsprintf", H_vsprintf},
    {"___snprintf_chk", H_snprintf_chk}, {"___vsnprintf_chk", H_vsnprintf_chk},
    {"___vsprintf_chk", H_vsprintf_chk}, {"_putchar", H_putchar}, {"_fputc", H_fputc},
    {"_getpagesize", H_getpagesize}, {"_memset_pattern4", H_memset_pattern4},
    {"_memset_pattern8", H_memset_pattern8}, {"_memset_pattern16", H_memset_pattern16}, {"_stat", H_stat}, {"_fstat", H_fstat}, {"_open", H_open}, {"_close", H_close}, {"_mmap", H_mmap},
    {"_munmap", H_munmap}, {"_sysconf", H_sysconf}, {"_ftime", H_ftime}, {"_times", H_times},
    {"_mach_absolute_time", H_mach_absolute_time}, {"_CFAbsoluteTimeGetCurrent", H_CFAbsoluteTimeGetCurrent},
    {"_usleep", H_ret0},
    {"_CFDictionaryCreateMutable", H_CFDictionaryCreateMutable}, {"_CFDictionaryGetValue", H_CFDictionaryGetValue},
    {"_CFDictionarySetValue", H_CFDictionarySetValue}, {"_CFDictionaryRemoveValue", H_CFDictionaryRemoveValue},
    {"_CFStringCreateWithCString", H_CFStringCreateWithCString}, {"_CFRelease", H_CFRelease},
    {"_CFRetain", H_CFRetain}, {"_CFStringHasPrefix", H_CFStringHasPrefix},
    {"_CFStringGetCStringPtr", H_CFStringGetCStringPtr}, {"_CFStringGetCString", H_CFStringGetCString},
    {"_CFStringGetLength", H_CFStringGetLength}, {"_CFEqual", H_CFEqual},
    {"___maskrune", H_maskrune},
};

static uint32_t make_rune_locale(VM *vm) {
    /* Darwin _RuneLocale: magic[8] encoding[32] sgetrune sputrune invalid_rune
     * runetype[256] @52, maplower[256] @1076, mapupper[256] @2100 */
    uint32_t a = vm_static_alloc(vm, 3200);
    uint8_t *m = vm->mem;
    memcpy(m + a, "RuneMagA", 8);
    memcpy(m + a + 8, "NONE", 4);
    for (uint32_t ch = 0; ch < 256; ch++) {
        uint32_t t = 0;
        if (ch < 128) {
            if (isalpha((int)ch)) t |= 0x100;
            if (iscntrl((int)ch)) t |= 0x200;
            if (isdigit((int)ch)) t |= 0x400;
            if (isgraph((int)ch)) t |= 0x800;
            if (islower((int)ch)) t |= 0x1000;
            if (ispunct((int)ch)) t |= 0x2000;
            if (isspace((int)ch)) t |= 0x4000;
            if (isupper((int)ch)) t |= 0x8000;
            if (isxdigit((int)ch)) t |= 0x10000;
            if (ch == ' ' || ch == '\t') t |= 0x20000;
            if (isprint((int)ch)) t |= 0x40000;
            if (isdigit((int)ch)) t |= ch - '0';
            else if (ch >= 'a' && ch <= 'f') t |= ch - 'a' + 10;
            else if (ch >= 'A' && ch <= 'F') t |= ch - 'A' + 10;
        }
        st32(m, a + 52 + 4 * ch, t);
        st32(m, a + 1076 + 4 * ch, ch < 128 ? (uint32_t)tolower((int)ch) : ch);
        st32(m, a + 2100 + 4 * ch, ch < 128 ? (uint32_t)toupper((int)ch) : ch);
    }
    return a;
}

void hle_install(VM *vm) {
    const char *const *import_names = vm->image->import_names;
    for (unsigned i = 0; i < vm->image->nimports && i < sizeof vm->imports / sizeof *vm->imports; i++) {
        vm->imports[i] = H_unimplemented;
        for (size_t k = 0; k < sizeof HLE / sizeof HLE[0]; k++) {
            if (strcmp(HLE[k].name, import_names[i]) == 0) {
                vm->imports[i] = HLE[k].fn;
                break;
            }
        }
    }
    /* guest objects backing data imports */
    vm->g_errno = vm_static_alloc(vm, 64);
    uint32_t rune = make_rune_locale(vm);
    uint32_t stderr_handle = vm_malloc(vm, 16);
    vm->files[0] = stderr;
    vm->file_guest[0] = stderr_handle;
    uint32_t stderrp = vm_static_alloc(vm, 4);
    st32(vm->mem, stderrp, stderr_handle);
    uint32_t zeros = vm_static_alloc(vm, 256);

    static const char *const data_syms[] = {
        "___CFConstantStringClassReference", "___ActiveLogOptions", "___progname", "_NDR_record",
        "_mach_task_self_", "_CPIntegerMethods", "_CPStringMethods", "_NXArgc", "_NXArgv", "_environ",
        "__kCFSystemVersionBuildVersionKey",
    };
    for (unsigned b = 0; b < vm->image->nbinds; b++) {
        const GuestBind *bind = &vm->image->binds[b];
        const char *name = import_names[bind->import];
        uint32_t v = G_IMPORT_ADDR(bind->import);
        if (strcmp(name, "__DefaultRuneLocale") == 0) v = rune;
        else if (strcmp(name, "___stderrp") == 0) v = stderrp;
        else if (strncmp(name, "_k", 2) == 0) v = zeros;   /* CF / VoiceServices constants */
        else
            for (size_t k = 0; k < sizeof data_syms / sizeof data_syms[0]; k++)
                if (strcmp(name, data_syms[k]) == 0) v = zeros;
        st32(vm->mem, bind->addr, v);
    }
}
