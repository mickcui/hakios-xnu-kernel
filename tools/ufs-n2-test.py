#!/usr/bin/env python3
"""Run the actual N2 slice geometry, strategy and direct read path with host stubs."""

import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent
ufs = (ROOT / "drivers/storage/hakios.ufs.c").read_text(encoding="utf-8")
constants = re.findall(r"^#define UFS_SLICE_\w+ +[^\n]+$", ufs, re.M)
assert len(constants) == 3
slice_struct = ufs.split("struct ufs_slice {", 1)[1].split("\n};", 1)[0]
audit = ufs.split("/* BEGIN UFS N5 slice write audit */", 1)[1].split("/* END UFS N5 slice write audit */", 1)[0]
operations = ufs.split("/* BEGIN UFS N2 slice operations */", 1)[1].split("/* END UFS N2 slice operations */", 1)[0]
reader = ufs.split("\nstatic int\nufs_slice_read(", 1)[1].split("/* BEGIN UFS N5 slice write path */", 1)[0]
writer = ufs.split("/* BEGIN UFS N5 slice write path */", 1)[1].split("/* END UFS N5 slice write path */", 1)[0]
strategy = ufs.split("/* BEGIN UFS N2 buffer strategy */", 1)[1].split("/* END UFS N2 buffer strategy */", 1)[0]
sysctl = ufs.split("\nstatic int\nufs_sysctl_native(", 1)[1].split("\nSYSCTL_PROC(", 1)[0]
publish = ufs.split("\nstatic bool\nufs_publish_slices(", 1)[1].split("/* BEGIN UFS N5.2 bounded scratch helpers */", 1)[0]

prefix = r'''
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

/* INSERT_SLICE */
struct ufs_write_range {
    uint64_t first_lba, block_count, lun_blocks;
    uint8_t lun;
};

typedef char *caddr_t;
typedef unsigned long u_long;
#define MIN(a, b) ((a) < (b) ? (a) : (b))
#define B_READ 1u
/* The test exercises device operations. XNU's uint64_t printing ABI is Darwin's. */
#define printf(...) ((void)0)
enum {
    DKIOCGETBLOCKSIZE, DKIOCSETBLOCKSIZE, DKIOCGETPHYSICALBLOCKSIZE,
    DKIOCGETBLOCKCOUNT, DKIOCGETMAXBLOCKCOUNTREAD, DKIOCGETMAXBLOCKCOUNTWRITE,
    DKIOCISWRITABLE, DKIOCSYNCHRONIZE, DKIOCSYNCHRONIZECACHE, DKIOCUNMAP
};

struct request {
    int64_t block;
    uint32_t flags, length, resid;
    unsigned maps, unmaps, complete;
    int error, map_error;
    uint8_t data[8192];
};
typedef struct request *buf_t;
static int64_t buf_blkno(buf_t bp) { return bp->block; }
static uint32_t buf_count(buf_t bp) { return bp->length; }
static uint32_t buf_flags(buf_t bp) { return bp->flags; }
static void buf_seterror(buf_t bp, int error) { bp->error = error; }
static void buf_setresid(buf_t bp, uint32_t left) { bp->resid = left; }
static void buf_biodone(buf_t bp) { bp->complete++; }
static int buf_map(buf_t bp, caddr_t *out)
{
    bp->maps++;
    *out = (caddr_t)bp->data;
    return bp->map_error;
}
static void buf_unmap(buf_t bp) { bp->unmaps++; }

static pthread_mutex_t ufs_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t ufs_data_mtx = PTHREAD_MUTEX_INITIALIZER;
static bool owned = true, ufs_slices_failed, ufs_slices_write_failed, locked, data_locked;
static uint8_t ufs_slice_rmw[4096];
static uint8_t ufs_lun[2] = { 0, 0 };
static uint64_t ufs_lun_offset[2] = { 22048256ULL * 4096ULL, 0 };
static uint64_t last_start, last_size, last_write_lba, last_write_bytes;
static uint8_t last_write_buf[8192];
static unsigned issued, write_issued, sync_issued, restored;
static int io_error, write_error, sync_error;
static void lck_mtx_lock(pthread_mutex_t *mutex) {
    assert(!pthread_mutex_lock(mutex));
    if (mutex == &ufs_data_mtx) {
        assert(!data_locked && !locked);
        data_locked = true;
    } else {
        assert(!locked);
        locked = true;
    }
}
static void lck_mtx_unlock(pthread_mutex_t *mutex) {
    if (mutex == &ufs_data_mtx) {
        assert(data_locked && !locked);
        data_locked = false;
    } else {
        assert(locked);
        locked = false;
    }
    assert(!pthread_mutex_unlock(mutex));
}
static bool ufshc_list_in(void) { return owned; }
static int ufshc_switch_out(const char *reason) {
    assert(locked && reason);
    restored++;
    owned = false;
    return 0;
}
static int ufs_read_native(unsigned part, uint64_t at, uint8_t *out, uint64_t len) {
    assert(part == 0 && locked && owned);
    issued++;
    last_start = at;
    last_size = len;
    memset(out, 0x41, len);
    return io_error;
}
static int ufshc_write_blocks(uint8_t lun, uint64_t lba, const uint8_t *data, size_t bytes) {
    assert(lun == ufs_lun[0] && data_locked && locked && owned);
    assert(bytes != 0 && bytes % 4096 == 0 && bytes <= sizeof(last_write_buf));
    write_issued++;
    last_write_lba = lba;
    last_write_bytes = bytes;
    memcpy(last_write_buf, data, bytes);
    return write_error;
}
static int ufshc_sync_writes(uint8_t lun) {
    assert(lun == ufs_lun[0] && data_locked && locked && owned);
    sync_issued++;
    return sync_error;
}
static int ufs_slice_sync(const struct ufs_slice *slice);

#define __unused __attribute__((unused))
#define os_atomic_load(p, order) (*(p))
#define os_atomic_store(p, value, order) (*(p) = (value))
#define USER_ADDR_NULL 0
struct sysctl_oid;
struct sysctl_req { uintptr_t newptr; int value; };
static bool ufs_native_on, ufs_native_mapped, ufs_slices_ready, ufs_ready;
static unsigned toggle_requests;
static int ufs_native_in(bool prove) { (void)prove; toggle_requests++; return EIO; }
static int ufs_native_out(const char *why) { (void)why; toggle_requests++; return EIO; }
static bool ufshc_available(void) { return owned; }
static int sysctl_io_number(struct sysctl_req *req, int input, size_t size, int *output, int *changed) {
    (void)req; (void)input; (void)size; (void)output; (void)changed;
    assert(!"legacy sysctl path entered for N2");
    return EIO;
}
#define SYSCTL_OUT(req, where, length) ((req)->value = *(where), 0)

enum { UFS_SLICE_SYSTEM, UFS_SLICE_DATA, UFS_SLICE_COUNT };
enum { UFS_SYS_MINOR = 161, UFS_DATA_MINOR = 160, DEVFS_CHAR = 1, DEVFS_BLOCK = 2, UID_ROOT = 0, GID_OPERATOR = 5 };
static struct ufs_slice ufs_slices[UFS_SLICE_COUNT];
static uint64_t ufs_slice_ref[UFS_SLICE_COUNT][2];
static uint8_t ufs_cmp_x[8192];
static int ufs_bmajor, ufs_cmajor;
static const int ufs_bdevsw, ufs_cdevsw;
static unsigned made, removed, registry_mask;
static unsigned fail_at;
static int made_modes[4];

#define makedev(major, minor) ((major) * 256 + (minor))
static int bdevsw_add(int want, const int *sw) {
    assert(want == -1 && sw == &ufs_bdevsw);
    registry_mask |= 1;
    return 30;
}
static int cdevsw_add_with_bdev(int want, const int *sw, int bmajor) {
    assert(want == -1 && sw == &ufs_cdevsw && bmajor == 30);
    registry_mask |= 2;
    return 31;
}
static void bdevsw_remove(int major, const int *sw) {
    assert(major == 30 && sw == &ufs_bdevsw);
    registry_mask &= ~1u;
}
static void cdevsw_remove(int major, const int *sw) {
    assert(major == 31 && sw == &ufs_cdevsw);
    registry_mask &= ~2u;
}
static void *devfs_make_node(int dev, int kind, int uid, int gid, int mode, const char *format, const char *name) {
    const char *expected[] = {"ufs_darwin_sys", "rufs_darwin_sys", "ufs_darwin_data", "rufs_darwin_data"};
    static int nodes[4];
    bool raw = (made % 2) != 0;
    assert(registry_mask == 3 && made < 4 && uid == UID_ROOT && gid == GID_OPERATOR && (mode == 0440 || mode == 0640));
    assert(kind == (raw ? DEVFS_CHAR : DEVFS_BLOCK) && !strcmp(format, "%s") && !strcmp(name, expected[made]));
    assert(dev == makedev(raw ? 31 : 30, made < 2 ? UFS_SYS_MINOR : UFS_DATA_MINOR));
    made_modes[made] = mode;
    return made == fail_at ? NULL : &nodes[made++];
}
static void devfs_remove(void *node) { assert(node); removed++; }
static uint64_t ufs_fnv(uint64_t start, const uint8_t *data, uint64_t size) {
    assert(start != 0 && size == 4096 && (data == ufs_cmp_x || data == ufs_cmp_x + size));
    return data[0];
}
'''

checks = r'''
static const struct ufs_slice slice = { .start = 0x100000, .bytes = 16384 };
static void *parallel_read(void *opaque)
{
    struct request *bp = opaque;
    ufs_slice_strategy(&slice, bp);
    return NULL;
}

int main(void)
{
    uint32_t block_size = 0;
    uint64_t count = 0, at = 0, length = 0;
    struct sysctl_req probe = {0};
    pthread_t worker1, worker2;
    struct request a = { .block = 0, .flags = B_READ, .length = 4096 };
    struct request b = { .block = 31, .flags = B_READ, .length = 4096 };

    assert(!ufs_slice_ioctl(&slice, DKIOCGETBLOCKSIZE, (caddr_t)&block_size) && block_size == 512);
    assert(!ufs_slice_ioctl(&slice, DKIOCSETBLOCKSIZE, (caddr_t)&block_size));
    assert(!ufs_slice_ioctl(&slice, DKIOCGETPHYSICALBLOCKSIZE, (caddr_t)&block_size) && block_size == 4096);
    assert(ufs_slice_ioctl(&slice, DKIOCSETBLOCKSIZE, (caddr_t)&block_size) == EINVAL);
    assert(!ufs_slice_ioctl(&slice, DKIOCGETBLOCKCOUNT, (caddr_t)&count) && count == 32);
    assert(!ufs_slice_ioctl(&slice, DKIOCISWRITABLE, (caddr_t)&block_size) && !block_size);
    assert(ufs_slice_ioctl(&slice, DKIOCSYNCHRONIZECACHE, NULL) == EROFS);
    assert(ufs_slice_ioctl(&slice, DKIOCUNMAP, NULL) == EROFS);
    assert(ufs_slice_ioctl(&slice, 999, NULL) == ENOTTY);
    assert(!ufs_slice_window(slice.bytes, INT64_MAX, 1, &at, &length));
    assert(!ufs_slice_window(slice.bytes, -1, 1, &at, &length));
    assert(ufs_slice_window(slice.bytes, 31, UINT64_MAX, &at, &length) && at == 15872 && length == 512);

    fail_at = 3;
    assert(!ufs_publish_slices(1048576, 4097, 12582912, 16384, false));
    assert(made == 3 && removed == 3 && registry_mask == 0 && !ufs_slices_ready && !ufs_ready);
    made = removed = 0;
    fail_at = 4;
    ufs_cmp_x[0] = 12;
    ufs_cmp_x[4096] = 34;
    assert(ufs_publish_slices(1048576, 4097, 12582912, 16384, false));
    assert(made == 4 && !removed && ufs_slices_ready && ufs_ready && registry_mask == 3);
    assert(made_modes[0] == 0440 && made_modes[1] == 0440 && made_modes[2] == 0440 && made_modes[3] == 0440);
    assert(!ufs_slices[UFS_SLICE_SYSTEM].writable && !ufs_slices[UFS_SLICE_DATA].writable);
    assert(ufs_slices[UFS_SLICE_SYSTEM].start == 1048576 && ufs_slice_ref[UFS_SLICE_SYSTEM][0] == 8192);
    assert(ufs_slices[UFS_SLICE_DATA].start == 12582912 && ufs_slice_ref[UFS_SLICE_DATA][0] == 16384);
    assert(ufs_slice_ref[UFS_SLICE_SYSTEM][1] == 12 && ufs_slice_ref[UFS_SLICE_DATA][1] == 34);
    assert(!ufs_sysctl_native(NULL, NULL, 0, &probe) && probe.value == 1);
    probe.newptr = 1;
    assert(ufs_sysctl_native(NULL, NULL, 0, &probe) == EROFS && toggle_requests == 0);

    assert(!pthread_create(&worker1, NULL, parallel_read, &a));
    assert(!pthread_create(&worker2, NULL, parallel_read, &b));
    assert(!pthread_join(worker1, NULL) && !pthread_join(worker2, NULL));
    assert(issued == 2 && !a.error && !b.error && !a.resid && b.resid == 3584);
    assert(a.maps == 1 && a.unmaps == 1 && a.complete == 1 && b.complete == 1);
    b = (struct request){ .block = 31, .flags = B_READ, .length = 4096 };
    ufs_slice_strategy(&slice, &b);
    assert(last_start == slice.start + 15872 && last_size == 512 && !b.data[512]);

    b = (struct request){ .block = 32, .flags = B_READ, .length = 4096 };
    ufs_slice_strategy(&slice, &b);
    assert(!b.error && !b.maps && b.resid == 4096 && b.complete == 1 && issued == 3);
    b = (struct request){ .block = 33, .flags = B_READ, .length = 4096 };
    ufs_slice_strategy(&slice, &b);
    assert(b.error == EINVAL && !b.maps && b.resid == 4096 && b.complete == 1 && issued == 3);
    b = (struct request){ .block = 0, .length = 4096 };
    ufs_slice_strategy(&slice, &b);
    assert(b.error == EROFS && !b.maps && b.resid == 4096 && b.complete == 1 && issued == 3);
    b = (struct request){ .block = 0, .flags = B_READ, .length = 4096, .map_error = EFAULT };
    ufs_slice_strategy(&slice, &b);
    assert(b.error == EFAULT && b.maps == 1 && !b.unmaps && b.complete == 1 && issued == 3);
    b = (struct request){ .block = 0, .flags = B_READ, .length = 4096 };
    io_error = ETIMEDOUT;
    ufs_slice_strategy(&slice, &b);
    assert(b.error == ETIMEDOUT && b.resid == 4096 && b.unmaps == 1 && b.complete == 1 && restored == 1);
    io_error = 0;
    b = (struct request){ .block = 0, .flags = B_READ, .length = 4096 };
    ufs_slice_strategy(&slice, &b);
    assert(b.error == EIO && b.resid == 4096 && b.complete == 1 && issued == 4 && restored == 1);
    probe.newptr = 0;
    assert(!ufs_sysctl_native(NULL, NULL, 0, &probe) && !probe.value);

    /* N5.2 target-range audit and writable BSD data slice tests */
    owned = true;
    ufs_slices_failed = false;
    ufs_slices_write_failed = false;
    io_error = write_error = sync_error = 0;
    issued = write_issued = sync_issued = restored = 0;
    const uint64_t part_start = 22048256ULL, part_blocks = 8389115ULL, lun_blocks = 31250000ULL;
    const uint64_t data_first = 3145728ULL, data_at = data_first * 4096ULL, data_bytes = 16384ULL;
    struct ufs_write_range good_range = { part_start + data_first, data_bytes / 4096ULL, lun_blocks, 0 };
    assert(ufs_slice_write_extent_valid(&good_range, 0, lun_blocks, part_start, part_blocks, data_first, data_at, data_bytes));
    assert(!ufs_slice_write_extent_valid(NULL, 0, lun_blocks, part_start, part_blocks, data_first, data_at, data_bytes));
    struct ufs_write_range bad = good_range; bad.block_count = 0;
    assert(!ufs_slice_write_extent_valid(&bad, 0, lun_blocks, part_start, part_blocks, data_first, data_at, data_bytes));
    bad = good_range; bad.lun = 1;
    assert(!ufs_slice_write_extent_valid(&bad, 0, lun_blocks, part_start, part_blocks, data_first, data_at, data_bytes));
    bad = good_range; bad.lun_blocks = lun_blocks - 1;
    assert(!ufs_slice_write_extent_valid(&bad, 0, lun_blocks, part_start, part_blocks, data_first, data_at, data_bytes));
    bad = good_range; bad.first_lba -= 1;
    assert(!ufs_slice_write_extent_valid(&bad, 0, lun_blocks, part_start, part_blocks, data_first, data_at, data_bytes));
    bad = good_range; bad.block_count += 1;
    assert(!ufs_slice_write_extent_valid(&bad, 0, lun_blocks, part_start, part_blocks, data_first, data_at, data_bytes));
    assert(!ufs_slice_write_extent_valid(&good_range, 0, lun_blocks, part_start, part_blocks, data_first + 1, data_at, data_bytes));
    assert(!ufs_slice_write_extent_valid(&good_range, 0, lun_blocks, part_start, part_blocks, data_first, data_at + 512, data_bytes));

    made = removed = registry_mask = 0;
    fail_at = 4;
    assert(ufs_publish_slices(1048576, 4097, data_at, data_bytes, true));
    assert(made_modes[0] == 0440 && made_modes[1] == 0440 && made_modes[2] == 0640 && made_modes[3] == 0440);
    assert(!ufs_slices[UFS_SLICE_SYSTEM].writable && ufs_slices[UFS_SLICE_DATA].writable);
    const struct ufs_slice *wslice = &ufs_slices[UFS_SLICE_DATA];
    assert(!ufs_slice_ioctl(wslice, DKIOCISWRITABLE, (caddr_t)&block_size) && block_size == 1);
    assert(!ufs_slice_ioctl(wslice, DKIOCGETMAXBLOCKCOUNTWRITE, (caddr_t)&count) && count == 512);

    /* Aligned 4 KiB write: direct ufshc_write_blocks, zero RMW read */
    struct request w = { .block = 8, .flags = 0, .length = 4096 };
    memset(w.data, 0x5a, 4096);
    ufs_slice_strategy(wslice, &w);
    assert(!w.error && !w.resid && w.complete == 1 && issued == 0 && write_issued == 1);
    assert(last_write_lba == part_start + data_first + 1 && last_write_bytes == 4096 && last_write_buf[0] == 0x5a);

    /* Unaligned 512 B write: RMW preserves untouched bytes (0x41) and writes target sector (0x7c) */
    w = (struct request){ .block = 1, .flags = 0, .length = 512 };
    memset(w.data, 0x7c, 512);
    ufs_slice_strategy(wslice, &w);
    assert(!w.error && !w.resid && w.complete == 1 && issued == 1 && write_issued == 2);
    assert(last_write_lba == part_start + data_first && last_write_bytes == 4096);
    assert(last_write_buf[0] == 0x41 && last_write_buf[511] == 0x41 && last_write_buf[512] == 0x7c && last_write_buf[1023] == 0x7c && last_write_buf[1024] == 0x41);

    /* Write past slice end refused without submission */
    w = (struct request){ .block = 31, .flags = 0, .length = 4096 };
    ufs_slice_strategy(wslice, &w);
    assert(w.error == EINVAL && w.resid == 4096 && w.complete == 1 && write_issued == 2);

    /* Sync success, then injected sync failure disables all subsequent writes and syncs */
    assert(ufs_slice_ioctl(wslice, DKIOCSYNCHRONIZE, NULL) == 0 && sync_issued == 1);
    sync_error = EIO;
    assert(ufs_slice_ioctl(wslice, DKIOCSYNCHRONIZECACHE, NULL) == EIO && sync_issued == 2);
    sync_error = 0;
    assert(ufs_slice_ioctl(wslice, DKIOCSYNCHRONIZECACHE, NULL) == EIO && sync_issued == 2);
    w = (struct request){ .block = 0, .flags = 0, .length = 4096 };
    ufs_slice_strategy(wslice, &w);
    assert(w.error == EIO && w.resid == 4096 && write_issued == 2);

    puts("UFS N2+N5.2: geometry, bounds, publication rollback, concurrent reads, extent audit, aligned/RMW writes and sticky failure passed");
    return 0;
}
'''

source = "\n".join([prefix.replace("/* INSERT_SLICE */", "struct ufs_slice {" + slice_struct + "\n};"), *constants,
                    audit, operations, "static int\nufs_slice_read(" + reader, writer, strategy,
                    "static int\nufs_sysctl_native(" + sysctl, "static bool\nufs_publish_slices(" + publish, checks])
with tempfile.TemporaryDirectory(prefix="ufs-n2-test-") as folder:
    c = Path(folder) / "test.c"
    exe = Path(folder) / "test"
    c.write_text(source, encoding="utf-8")
    subprocess.run([os.environ.get("CC", "cc"), "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-pthread", str(c), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
