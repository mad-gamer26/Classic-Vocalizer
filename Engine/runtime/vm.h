/* Host-side view of a guest virtual machine (one per loaded voice). */
#pragma once

#include <stdio.h>

#include "rt.h"

/* guest address space layout (the image is iOS 7's 2.7 MB voiced at its largest) */
#define G_IMAGE_LO      0x00001000u   /* __TEXT + __DATA of voiced */
#define G_IMAGE_HI      0x00400000u
#define G_STATIC_LO     0x00400000u   /* runtime-owned objects (rune table, stderr, errno...) */
#define G_STATIC_HI     0x00500000u
#define G_STACK_LO      0x00500000u
#define G_STACK_HI      0x01000000u   /* 11 MB guest stack */
#define G_HEAP_LO       0x01000000u
#define G_HEAP_ORDER    27            /* 128 MB buddy heap */
#define G_MMAP_LO       0x09000000u
#define G_MMAP_HI       0x0f000000u
#define G_SYNTH_LO      0x0ff00000u   /* fake code addresses for imports / host callbacks */
#define G_IMPORT_ADDR(i)   (G_SYNTH_LO + 4u * (i))
#define G_CALLBACK_BASE    (G_SYNTH_LO + 0x80000u)
#define G_CALLBACK_ADDR(i) (G_CALLBACK_BASE + 4u * (i))
#define G_RETURN_MAGIC     (G_SYNTH_LO + 0xfff00u)

#define VM_MAX_CALLBACKS 32
#define VM_MAX_SETJMP 64
#define VM_MAX_FILES 64
#define VM_MAX_DICTS 16

typedef void (*HostFn)(CPU *c);

typedef struct {
    uint32_t guest_buf;
    uint32_t regs[11];      /* r4-r14 */
    uint32_t dregs[16];     /* d8-d15 */
    jmp_buf jb;
} SetjmpSlot;

typedef struct DictEntry { char *key; uint32_t value; struct DictEntry *next; } DictEntry;

struct VM {
    CPU cpu;
    const GuestImage *image;
    uint8_t *mem;
    size_t reserved;
    /* heap */
    uint32_t free_head[G_HEAP_ORDER + 1];
    /* mmap area */
    uint32_t mmap_top;
    /* imports & callbacks */
    HostFn imports[1024];
    unsigned current_import;   /* index of the import being executed, for error messages */
    HostFn callbacks[VM_MAX_CALLBACKS];
    void *callback_ctx[VM_MAX_CALLBACKS];
    unsigned ncallbacks;
    /* setjmp */
    SetjmpSlot sj[VM_MAX_SETJMP];
    unsigned nsj;
    /* host FILE table indexed by guest handle */
    FILE *files[VM_MAX_FILES];
    uint32_t file_guest[VM_MAX_FILES];
    /* string-keyed dictionaries (voiced's CFDictionary use) */
    DictEntry *dicts[VM_MAX_DICTS];
    uint32_t dict_handle[VM_MAX_DICTS];
    /* misc guest objects */
    uint32_t g_errno, g_stderr, g_static_top;
    uint32_t pthread_keys[64];
    unsigned npthread_keys;
    /* fatal error containment */
    jmp_buf *fatal;
    char error[512];
    int dead;
    int log_enabled;
    void *user;           /* owner (CVEngine) */
};

VM *vm_create(const GuestImage *image, const char *voiced_path, char *err, size_t errlen);
void vm_destroy(VM *vm);

/* Registers a host function callable by guest code; returns its guest address. */
uint32_t vm_register_callback(VM *vm, HostFn fn, void *ctx);

/* Calls guest code at `addr` with up to 8 word arguments. Returns r0.
 * Safe to nest (from within host callbacks / imports). */
uint32_t vm_guest_call(VM *vm, uint32_t addr, int nargs, const uint32_t *args);

/* Top-level entry: runs fn(vm, arg) on a thread with a large stack and contains
 * fatal guest errors. Returns 0 on success, -1 if the guest faulted (vm->error). */
int vm_run(VM *vm, void (*fn)(VM *vm, void *arg), void *arg);

/* guest heap */
uint32_t vm_malloc(VM *vm, uint32_t size);
void vm_free(VM *vm, uint32_t p);
uint32_t vm_malloc_size(VM *vm, uint32_t p);
uint32_t vm_static_alloc(VM *vm, uint32_t size);
uint32_t vm_strdup(VM *vm, const char *s);

/* guest mmap area */
uint32_t vm_map_file(VM *vm, int fd, uint32_t len, uint32_t off);
void vm_unmap(VM *vm, uint32_t addr, uint32_t len);

void hle_install(VM *vm);

static inline void *gptr(VM *vm, uint32_t a) { return vm->mem + (a & GMASK); }
static inline uint32_t garg(CPU *c, int i) { return i < 4 ? c->r[i] : ld32(c->mem, c->r[13] + 4u * (uint32_t)(i - 4)); }
