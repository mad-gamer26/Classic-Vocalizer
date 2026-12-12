#include "vm.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

/* ------------------------------------------------------------ fatal paths */

static void vm_fail(VM *vm, const char *fmt, ...) __attribute__((noreturn, format(printf, 2, 3)));
static void vm_fail(VM *vm, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(vm->error, sizeof vm->error, fmt, ap);
    va_end(ap);
    vm->dead = 1;
    if (vm->fatal) longjmp(*vm->fatal, 1);
    fprintf(stderr, "vocalizer vm: fatal outside vm_run: %s\n", vm->error);
    abort();
}

void vm_trap(CPU *c, uint32_t pc, const char *why) {
    vm_fail(c->vm, "guest trap at 0x%08x: %s (lr=0x%08x)", pc, why, c->r[14]);
}

void vm_badret(CPU *c, uint32_t expected, uint32_t site) {
    vm_fail(c->vm, "unexpected return to 0x%08x from call at 0x%08x (expected 0x%08x)", c->ret, site, expected);
}

/* --------------------------------------------------------------- dispatch */

static GuestFn find_guest(VM *vm, uint32_t addr) {
    const GuestFunc *funcs = vm->image->funcs;
    unsigned lo = 0, hi = vm->image->nfuncs;
    while (lo < hi) {
        unsigned mid = (lo + hi) / 2;
        if (funcs[mid].addr < addr) lo = mid + 1;
        else hi = mid;
    }
    if (lo < vm->image->nfuncs && funcs[lo].addr == addr) return funcs[lo].fn;
    return NULL;
}

#ifdef CV_TRACE
/* The last function entries, oldest first once it wraps; cv_trace_dump() prints them. */
#define CV_TRACE_LEN (1u << 24)
typedef struct { uint32_t addr, r0, r1, r2, r3; } TraceEntry;
static TraceEntry trace_buf[CV_TRACE_LEN];
static unsigned trace_pos;

void cv_trace_enter(CPU *c, uint32_t addr) {
    TraceEntry *e = &trace_buf[trace_pos++ % CV_TRACE_LEN];
    e->addr = addr; e->r0 = c->r[0]; e->r1 = c->r[1]; e->r2 = c->r[2]; e->r3 = c->r[3];
    static uint32_t watch = 0xffffffffu;
    if (watch == 0xffffffffu) {
        const char *w = getenv("CV_WATCH");
        watch = w ? (uint32_t)strtoul(w, NULL, 16) : 0;
    }
    if (watch && addr == watch) {
        uint32_t sp = c->r[13];
        fprintf(stderr, "watch %08x: r0=%08x r1=%08x r2=%08x r3=%08x | stack %08x %08x %08x %08x\n",
                addr, c->r[0], c->r[1], c->r[2], c->r[3],
                ld32(c->mem, sp), ld32(c->mem, sp + 4), ld32(c->mem, sp + 8), ld32(c->mem, sp + 12));
    }
}

/* 0xffffffff marks a return; r0 carries the value the function returned. */
void cv_trace_leave(CPU *c) {
    TraceEntry *e = &trace_buf[trace_pos++ % CV_TRACE_LEN];
    e->addr = 0xffffffffu; e->r0 = c->r[0]; e->r1 = 0; e->r2 = 0; e->r3 = 0;
}

void cv_trace_dump(unsigned count);
void cv_trace_dump(unsigned count) {
    unsigned n = trace_pos < count ? trace_pos : count;
    for (unsigned i = trace_pos - n; i < trace_pos; i++) {
        const TraceEntry *e = &trace_buf[i % CV_TRACE_LEN];
        fprintf(stderr, "%08x %08x %08x %08x %08x\n", e->addr, e->r0, e->r1, e->r2, e->r3);
    }
}

void cv_trace_reset(void);
void cv_trace_reset(void) { trace_pos = 0; }
#endif

/* ------------------------------------------------------- registered images */

#define VM_MAX_IMAGES 8
static const GuestImage *g_images[VM_MAX_IMAGES];
static unsigned g_nimages;

void cv_register_guest_image(const GuestImage *image) {
    if (g_nimages < VM_MAX_IMAGES) g_images[g_nimages++] = image;
}

const GuestImage *cv_guest_image(const char *name) {
    for (unsigned i = 0; i < g_nimages; i++)
        if (strcmp(g_images[i]->name, name) == 0) return g_images[i];
    return NULL;
}

const GuestImage *cv_guest_image_at(unsigned index) {
    return index < g_nimages ? g_images[index] : NULL;
}

void vm_import(CPU *c, unsigned index) {
    c->vm->current_import = index;
    c->vm->imports[index](c);
}

/* index of the import a __symbolstub1 address belongs to, or -1 */
static int find_stub(VM *vm, uint32_t addr) {
    const GuestBind *stubs = vm->image->stubs;
    unsigned lo = 0, hi = vm->image->nstubs;
    while (lo < hi) {
        unsigned mid = (lo + hi) / 2;
        if (stubs[mid].addr < addr) lo = mid + 1;
        else hi = mid;
    }
    return (lo < vm->image->nstubs && stubs[lo].addr == addr) ? (int)stubs[lo].import : -1;
}

void vm_call(CPU *c, uint32_t target) {
    uint32_t a = target & ~1u;
    VM *vm = c->vm;
    if (a >= vm->image->stub_lo && a < vm->image->stub_hi) {
        int index = find_stub(vm, a);
        if (index >= 0) {
            vm_import(c, (unsigned)index);
            c->ret = c->r[14];
            return;
        }
    }
    if (a >= G_SYNTH_LO) {
        if (a >= G_CALLBACK_BASE && a < G_CALLBACK_ADDR(VM_MAX_CALLBACKS)) {
            unsigned i = (a - G_CALLBACK_BASE) / 4;
            if (i < vm->ncallbacks) {
                vm->callbacks[i](c);
                c->ret = c->r[14];
                return;
            }
        } else if (a < G_IMPORT_ADDR(vm->image->nimports)) {
            vm_import(c, (a - G_SYNTH_LO) / 4);
            c->ret = c->r[14];
            return;
        }
    }
    GuestFn fn = find_guest(vm, a);
    if (!fn) vm_trap(c, a, "indirect call to unknown code");
    fn(c);
}

uint32_t vm_register_callback(VM *vm, HostFn fn, void *ctx) {
    if (vm->ncallbacks >= VM_MAX_CALLBACKS) return 0;
    vm->callbacks[vm->ncallbacks] = fn;
    vm->callback_ctx[vm->ncallbacks] = ctx;
    return G_CALLBACK_ADDR(vm->ncallbacks++) | 1u;
}

uint32_t vm_guest_call(VM *vm, uint32_t addr, int nargs, const uint32_t *args) {
    CPU *c = &vm->cpu;
    uint32_t saved[16];
    uint32_t sflags[4] = {c->n, c->z, c->c, c->v};
    memcpy(saved, c->r, sizeof saved);
    uint32_t sp = c->r[13];
    if (sp == 0) sp = G_STACK_HI;
    sp = (sp - 64) & ~7u;
    if (nargs > 4) {
        sp -= 4u * (uint32_t)(nargs - 4);
        sp &= ~7u;
        for (int i = 4; i < nargs; i++) st32(c->mem, sp + 4u * (uint32_t)(i - 4), args[i]);
    }
    for (int i = 0; i < 4; i++) c->r[i] = i < nargs ? args[i] : 0;
    c->r[13] = sp;
    c->r[14] = G_RETURN_MAGIC | 1u;
    c->ret = 0;
    GuestFn fn = find_guest(vm, addr & ~1u);
    if (!fn) vm_trap(c, addr, "host call to unknown guest function");
    fn(c);
    if (c->ret != (G_RETURN_MAGIC | 1u)) vm_badret(c, G_RETURN_MAGIC | 1u, addr);
    uint32_t r0 = c->r[0];
    memcpy(c->r, saved, sizeof saved);
    c->n = sflags[0]; c->z = sflags[1]; c->c = sflags[2]; c->v = sflags[3];
    return r0;
}

/* ----------------------------------------------------------- setjmp slots */

jmp_buf *vm_setjmp_prepare(CPU *c) {
    VM *vm = c->vm;
    uint32_t buf = c->r[0];
    unsigned i;
    for (i = 0; i < vm->nsj; i++)
        if (vm->sj[i].guest_buf == buf) break;
    if (i == vm->nsj) {
        if (vm->nsj == VM_MAX_SETJMP) {
            /* recycle the oldest slot */
            memmove(&vm->sj[0], &vm->sj[1], sizeof(SetjmpSlot) * (VM_MAX_SETJMP - 1));
            i = VM_MAX_SETJMP - 1;
        } else {
            vm->nsj++;
        }
    }
    SetjmpSlot *s = &vm->sj[i];
    s->guest_buf = buf;
    memcpy(s->regs, &c->r[4], sizeof s->regs);
    memcpy(s->dregs, &c->vs[16], sizeof s->dregs);
    st32(c->mem, buf, 0x5e7a3b00u | i);
    return &s->jb;
}

void vm_longjmp(CPU *c) {
    VM *vm = c->vm;
    uint32_t buf = c->r[0], val = c->r[1];
    for (unsigned i = 0; i < vm->nsj; i++) {
        SetjmpSlot *s = &vm->sj[i];
        if (s->guest_buf != buf) continue;
        memcpy(&c->r[4], s->regs, sizeof s->regs);
        memcpy(&c->vs[16], s->dregs, sizeof s->dregs);
        c->r[0] = val ? val : 1;
        _longjmp(s->jb, 1);
    }
    vm_trap(c, buf, "longjmp to unknown jmp_buf");
}

/* -------------------------------------------------------------- guest heap
 * Binary buddy allocator over [G_HEAP_LO, G_HEAP_LO + 2^G_HEAP_ORDER).
 * Block header (8 bytes): word0 = tag | order, word1 = reserved.
 * Free blocks keep next/prev links at +8/+12. */

#define HEAP_MIN_ORDER 5
#define TAG_FREE 0xf4ee0000u
#define TAG_USED 0xa110c000u

static uint32_t hd(VM *vm, uint32_t b) { return ld32(vm->mem, b); }
static void set_hd(VM *vm, uint32_t b, uint32_t v) { st32(vm->mem, b, v); }

static void fl_push(VM *vm, uint32_t b, unsigned order) {
    uint32_t head = vm->free_head[order];
    set_hd(vm, b, TAG_FREE | order);
    st32(vm->mem, b + 8, head);
    st32(vm->mem, b + 12, 0);
    if (head) st32(vm->mem, head + 12, b);
    vm->free_head[order] = b;
}

static void fl_remove(VM *vm, uint32_t b, unsigned order) {
    uint32_t next = ld32(vm->mem, b + 8), prev = ld32(vm->mem, b + 12);
    if (prev) st32(vm->mem, prev + 8, next);
    else vm->free_head[order] = next;
    if (next) st32(vm->mem, next + 12, prev);
}

uint32_t vm_malloc(VM *vm, uint32_t size) {
    uint64_t need = (uint64_t)size + 8;
    unsigned order = HEAP_MIN_ORDER;
    while (((uint64_t)1 << order) < need) order++;
    if (order > G_HEAP_ORDER) return 0;
    unsigned k = order;
    while (k <= G_HEAP_ORDER && !vm->free_head[k]) k++;
    if (k > G_HEAP_ORDER) return 0;
    uint32_t b = vm->free_head[k];
    fl_remove(vm, b, k);
    while (k > order) {
        k--;
        fl_push(vm, b + (1u << k), k);
    }
    set_hd(vm, b, TAG_USED | order);
    /* Allocations start zeroed. The engine reads a few fields it never wrote, and this keeps
     * what it then does identical to the reference emulator, whose guest memory is fresh. */
    memset(vm->mem + b + 8, 0, size);
    return b + 8;
}

void vm_free(VM *vm, uint32_t p) {
    if (!p) return;
    uint32_t b = p - 8;
    uint32_t h = hd(vm, b);
    if ((h & 0xffffff00u) != TAG_USED) {
        if (vm->log_enabled) fprintf(stderr, "vocalizer vm: bad free 0x%08x\n", p);
        return;
    }
    unsigned order = h & 0xff;
    while (order < G_HEAP_ORDER) {
        uint32_t buddy = G_HEAP_LO + ((b - G_HEAP_LO) ^ (1u << order));
        if (hd(vm, buddy) != (TAG_FREE | order)) break;
        fl_remove(vm, buddy, order);
        if (buddy < b) b = buddy;
        order++;
    }
    fl_push(vm, b, order);
}

uint32_t vm_malloc_size(VM *vm, uint32_t p) {
    if (!p) return 0;
    uint32_t h = hd(vm, p - 8);
    if ((h & 0xffffff00u) != TAG_USED) return 0;
    return (1u << (h & 0xff)) - 8;
}

uint32_t vm_static_alloc(VM *vm, uint32_t size) {
    uint32_t a = (vm->g_static_top + 15) & ~15u;
    if (a + size > G_STATIC_HI) vm_fail(vm, "static area exhausted");
    vm->g_static_top = a + size;
    return a;
}

uint32_t vm_strdup(VM *vm, const char *s) {
    size_t n = strlen(s) + 1;
    uint32_t a = vm_malloc(vm, (uint32_t)n);
    if (a) memcpy(gptr(vm, a), s, n);
    return a;
}

/* ------------------------------------------------------------- guest mmap */

static size_t host_page(void) {
    static size_t p;
    if (!p) p = (size_t)getpagesize();
    return p;
}

uint32_t vm_map_file(VM *vm, int fd, uint32_t len, uint32_t off) {
    size_t pg = host_page();
    uint32_t a = (uint32_t)((vm->mmap_top + pg - 1) & ~(pg - 1));
    size_t maplen = (len + pg - 1) & ~(pg - 1);
    if ((uint64_t)a + maplen > G_MMAP_HI) return 0xffffffffu;
    /* The guest asks for 4 KB-aligned offsets, which the host (16 KB pages) may refuse;
     * then the data is simply read into anonymous pages instead of mapped. */
    if ((off % pg) == 0 &&
        mmap(vm->mem + a, maplen, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_FIXED, fd, off) != MAP_FAILED) {
        vm->mmap_top = a + (uint32_t)maplen;
        return a;
    }
    if (mmap(vm->mem + a, maplen, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_FIXED | MAP_ANON, -1, 0) == MAP_FAILED)
        return 0xffffffffu;
    if (pread(fd, vm->mem + a, len, off) != (ssize_t)len) return 0xffffffffu;
    vm->mmap_top = a + (uint32_t)maplen;
    return a;
}

void vm_unmap(VM *vm, uint32_t addr, uint32_t len) {
    size_t pg = host_page();
    size_t maplen = (len + pg - 1) & ~(pg - 1);
    if (addr < G_MMAP_LO || addr >= G_MMAP_HI) return;
    mmap(vm->mem + addr, maplen, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_FIXED | MAP_ANON, -1, 0);
}

/* ---------------------------------------------------------------- lifecycle */

static int load_image(VM *vm, const char *path, char *err, size_t errlen) {
    const GuestImage *gi = vm->image;
    int fd = open(path, O_RDONLY);
    if (fd < 0) { snprintf(err, errlen, "cannot open %s", path); return -1; }
    /* A release bundle can store the guest image as data with this file header.
     * Keep accepting the original image for development builds and the CLI. */
    static const char data_header[] = "CV-GUEST-IMAGE";
    char header[sizeof data_header];
    off_t image_offset = 0;
    if (pread(fd, header, sizeof header, 0) == sizeof header &&
        memcmp(header, data_header, sizeof header) == 0) {
        image_offset = sizeof header;
    }
    /* each __TEXT / __DATA segment of voiced, at the address it was linked for */
    for (unsigned i = 0; i < gi->nsegments; i++) {
        const GuestSegment *s = &gi->segments[i];
        if (s->vmaddr + s->filesize > G_IMAGE_HI) {
            close(fd);
            snprintf(err, errlen, "%s does not fit the guest image area", path);
            return -1;
        }
        ssize_t n = pread(fd, vm->mem + s->vmaddr, s->filesize, image_offset + s->fileoff);
        if (n != (ssize_t)s->filesize) {
            close(fd);
            snprintf(err, errlen, "short read of %s", path);
            return -1;
        }
    }
    close(fd);
    static const uint8_t magic[4] = {0xce, 0xfa, 0xed, 0xfe};
    if (memcmp(vm->mem + gi->image_lo, magic, 4) != 0) {
        snprintf(err, errlen, "%s is not a 32-bit Mach-O", path);
        return -1;
    }
    return 0;
}

VM *vm_create(const GuestImage *image, const char *voiced_path, char *err, size_t errlen) {
    VM *vm = calloc(1, sizeof *vm);
    if (!vm) return NULL;
    vm->image = image;
    vm->reserved = GUEST_SIZE + 0x10000;
    void *m = mmap(NULL, vm->reserved, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (m == MAP_FAILED) {
        snprintf(err, errlen, "cannot reserve guest address space");
        free(vm);
        return NULL;
    }
    vm->mem = m;
    vm->cpu.mem = vm->mem;
    vm->cpu.vm = vm;
    vm->cpu.r[13] = G_STACK_HI;
    vm->g_static_top = G_STATIC_LO;
    vm->mmap_top = G_MMAP_LO;
    fl_push(vm, G_HEAP_LO, G_HEAP_ORDER);
    if (load_image(vm, voiced_path, err, errlen) != 0) {
        vm_destroy(vm);
        return NULL;
    }
    hle_install(vm);
    return vm;
}

void vm_destroy(VM *vm) {
    if (!vm) return;
    for (int i = 0; i < VM_MAX_FILES; i++)
        if (vm->files[i] && vm->files[i] != stderr) fclose(vm->files[i]);
    for (int i = 0; i < VM_MAX_DICTS; i++) {
        DictEntry *e = vm->dicts[i];
        while (e) { DictEntry *n = e->next; free(e->key); free(e); e = n; }
    }
    if (vm->mem) munmap(vm->mem, vm->reserved);
    free(vm);
}

typedef struct {
    VM *vm;
    void (*fn)(VM *, void *);
    void *arg;
    int result;
} RunCtx;

static void *run_thread(void *p) {
    RunCtx *r = p;
    jmp_buf jb;
    jmp_buf *prev = r->vm->fatal;
    r->vm->fatal = &jb;
    if (setjmp(jb) == 0) {
        r->fn(r->vm, r->arg);
        r->result = 0;
    } else {
        r->result = -1;
    }
    r->vm->fatal = prev;
    return NULL;
}

int vm_run(VM *vm, void (*fn)(VM *vm, void *arg), void *arg) {
    if (vm->dead) return -1;
    RunCtx r = {vm, fn, arg, -1};
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setstacksize(&attr, 8u << 20);  /* guest code needs < 1 MB */
    pthread_t t;
    if (pthread_create(&t, &attr, run_thread, &r) != 0) {
        pthread_attr_destroy(&attr);
        snprintf(vm->error, sizeof vm->error, "cannot create engine thread");
        return -1;
    }
    pthread_attr_destroy(&attr);
    pthread_join(t, NULL);
    return r.result;
}
