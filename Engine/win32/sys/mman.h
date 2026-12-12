/* Just enough of <sys/mman.h> for the engine runtime on Windows.
 *
 * Three uses have to work. Reserving the guest arena (a large anonymous region at an address
 * of the system's choosing) becomes VirtualAlloc. Clearing part of that arena, which is how the
 * runtime drops a mapping, becomes a memset, since the memory is already committed and the VM
 * owns it. Mapping a voice's data file over a chosen address inside the arena is not something
 * Windows can do, so that is reported as unavailable — the runtime already copes, falling back
 * to anonymous pages plus a read, which is what it does on a host whose page size is too large.
 */
#ifndef CV_WIN32_SYS_MMAN_H
#define CV_WIN32_SYS_MMAN_H

#include <string.h>
#include <sys/types.h>
#include <windows.h>

#define PROT_NONE   0x0
#define PROT_READ   0x1
#define PROT_WRITE  0x2
#define MAP_SHARED  0x01
#define MAP_PRIVATE 0x02
#define MAP_FIXED   0x10
#define MAP_ANON    0x1000
#define MAP_ANONYMOUS MAP_ANON
#define MAP_FAILED  ((void *)-1)

static inline void *mmap(void *addr, size_t len, int prot, int flags, int fd, off_t off) {
    (void)prot; (void)fd; (void)off;
    if (!(flags & MAP_ANON)) return MAP_FAILED;   /* no file mapping at a chosen address */
    if (!addr) {
        void *p = VirtualAlloc(NULL, len, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
        return p ? p : MAP_FAILED;
    }
    memset(addr, 0, len);
    return addr;
}

static inline int munmap(void *addr, size_t len) {
    (void)len;
    return VirtualFree(addr, 0, MEM_RELEASE) ? 0 : -1;
}

#endif
