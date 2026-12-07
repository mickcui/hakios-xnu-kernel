#!/usr/bin/env python3
"""Fault-inject the UFS write policy and actual XNU/EFI proxy code on a host."""

import os
from pathlib import Path
import re
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parent.parent
STORAGE = ROOT / "drivers/storage"


def section(source, label):
    return source.split(f"/* BEGIN {label} */", 1)[1].split(f"/* END {label} */", 1)[0]


native = r'''
#include "hakios.ufs_write.h"
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>

enum { BLOCK = UFS_WRITE_BLOCK_BYTES, IMAGE_BLOCKS = 16 };

struct media {
    struct ufs_write_range range;
    struct ufs_scsi_command last;
    unsigned writes, syncs, calls, fail_at;
    int failure;
    FILE *image;
    uint8_t cache[IMAGE_BLOCKS][BLOCK];
    bool pending[IMAGE_BLOCKS];
};

/* Two copies model host DMA staging and the device's volatile cache. The
 * callback's expected extent is independent of the caller's writer state. */
static uint64_t decode(const uint8_t *bytes, unsigned n)
{
    uint64_t value = 0;
    for (unsigned i = 0; i < n; i++) value = value * 256 + bytes[i];
    return value;
}

static int submit(void *context, const struct ufs_scsi_command *cmd, const uint8_t *data, size_t size)
{
    struct media *m = context;
    if (!ufs_write_command_allowed(&m->range, cmd, size)) return EPERM;
    assert((data != NULL) == (size != 0));
    m->calls++;
    m->last = *cmd;
    if (m->calls == m->fail_at) return m->failure;
    if (data != NULL) m->writes++;
    else m->syncs++;
    if (m->image == NULL) return 0;
    const uint8_t *cdb = cmd->upiu + 16;
    bool long_cdb = cdb[0] == 0x8a || cdb[0] == 0x91;
    uint64_t first = decode(cdb + 2, long_cdb ? 8 : 4) - m->range.first_lba;
    uint64_t n = decode(cdb + (long_cdb ? 10 : 7), long_cdb ? 4 : 2);
    assert(first + n <= IMAGE_BLOCKS);
    if (data != NULL) {
        uint8_t dma[IMAGE_BLOCKS * BLOCK];
        assert(size == n * BLOCK && size <= sizeof(dma));
        memcpy(dma, data, size);
        for (uint64_t i = 0; i < n; i++) {
            memcpy(m->cache[first + i], dma + i * BLOCK, BLOCK);
            m->pending[first + i] = true;
        }
    } else {
        for (uint64_t i = first; i < first + n; i++) {
            if (!m->pending[i]) continue;
            assert(fseek(m->image, (long)(i * BLOCK), SEEK_SET) == 0);
            assert(fwrite(m->cache[i], 1, BLOCK, m->image) == BLOCK);
            m->pending[i] = false;
        }
        assert(fflush(m->image) == 0);
    }
    return 0;
}

static int durable_byte(FILE *image, unsigned block)
{
    assert(fseek(image, (long)(block * BLOCK), SEEK_SET) == 0);
    return fgetc(image);
}

static void test_policy(void)
{
    const uint64_t first = 256;
    struct media disk = { .range = { first, IMAGE_BLOCKS, 1024, 0 } };
    struct ufs_writer writer = { 0 };
    uint8_t data[BLOCK * 3] = { 0 };
    assert(ufs_writer_write(&writer, first, data, BLOCK) == EROFS);
    assert(ufs_writer_sync(&writer) == EROFS && !ufs_writer_clean(&writer));
    struct ufs_write_range wrap = { UINT64_MAX - 1, 3, UINT64_MAX, 0 };
    assert(ufs_writer_start(&writer, &wrap, 2, submit, &disk) == EINVAL);
    wrap = (struct ufs_write_range){ first, 10, 1024, 0xc4 };
    assert(ufs_writer_start(&writer, &wrap, 2, submit, &disk) == EINVAL);
    assert(ufs_writer_start(&writer, &disk.range, 0, submit, &disk) == EINVAL);
    assert(ufs_writer_start(&writer, &disk.range, UFS_WRITE_SLOT_BLOCKS + 1, submit, &disk) == EINVAL);
    assert(ufs_writer_start(&writer, &disk.range, 2, submit, &disk) == 0);
    assert(ufs_writer_write(&writer, first - 1, data, BLOCK) == EINVAL);
    assert(ufs_writer_write(&writer, first + IMAGE_BLOCKS - 1, data, BLOCK * 2) == EINVAL);
    assert(ufs_writer_write(&writer, UINT64_MAX, data, BLOCK) == EINVAL);
    assert(ufs_writer_write(&writer, first, data, 0) == EINVAL);
    assert(ufs_writer_write(&writer, first, data, BLOCK - 1) == EINVAL);
    assert(ufs_writer_write(&writer, first, NULL, BLOCK) == EINVAL);
    assert(disk.calls == 0 && ufs_writer_clean(&writer));
    assert(ufs_writer_write(&writer, first + IMAGE_BLOCKS - 1, data, BLOCK) == 0);
    const struct ufs_scsi_command write = disk.last;
    assert(write.upiu[16] == 0x2a && write.dw0 == 0x12000000 && write.upiu[1] == 0x20);
    assert(decode(write.upiu + 18, 4) == first + IMAGE_BLOCKS - 1 && decode(write.upiu + 23, 2) == 1);
    assert(!ufs_write_command_allowed(NULL, &write, BLOCK));
    assert(!ufs_write_command_allowed(&disk.range, &write, BLOCK - 1));
    for (unsigned i = 0; i < sizeof(write.upiu); i++) {
        /* The tag is assigned by the controller's queue allocator. This
         * one case makes it fall just outside the hardware slot range. */
        struct ufs_scsi_command changed = write;
        changed.upiu[i] ^= i == 3 ? 0x20 : 0x80;
        assert(!ufs_write_command_allowed(&disk.range, &changed, BLOCK));
    }
    struct ufs_scsi_command changed = write;
    changed.dw0 = 0x14000000;
    assert(!ufs_write_command_allowed(&disk.range, &changed, BLOCK));
    assert(ufs_writer_write(&writer, first, data, sizeof(data)) == 0 && disk.writes == 3);
    assert(ufs_writer_sync(&writer) == 0 && disk.syncs == 1 && ufs_writer_clean(&writer));
    assert(disk.last.upiu[16] == 0x35 && disk.last.upiu[1] == 0 && disk.last.dw0 == 0x10000000);
    assert(decode(disk.last.upiu + 18, 4) == first && decode(disk.last.upiu + 23, 2) == IMAGE_BLOCKS);
    changed = disk.last;
    changed.upiu[23] = changed.upiu[24] = 0;
    assert(!ufs_write_command_allowed(&disk.range, &changed, 0));
    changed = disk.last;
    changed.upiu[17] = 2; /* IMMED would turn early acceptance into a false barrier. */
    assert(!ufs_write_command_allowed(&disk.range, &changed, 0));
    assert(ufs_writer_sync(&writer) == 0 && disk.syncs == 1);

    struct media wide = { .range = { (uint64_t)UINT32_MAX - 1, 70000, (uint64_t)UINT32_MAX + 100000, 0 } };
    writer = (struct ufs_writer){ 0 };
    assert(ufs_writer_start(&writer, &wide.range, 2, submit, &wide) == 0);
    assert(ufs_writer_write(&writer, UINT32_MAX, data, BLOCK * 2) == 0);
    assert(wide.last.upiu[16] == 0x8a && decode(wide.last.upiu + 18, 8) == UINT32_MAX);
    assert(ufs_writer_write(&writer, wide.range.first_lba + 69999, data, BLOCK) == 0);
    assert(ufs_writer_sync(&writer) == 0 && wide.last.upiu[16] == 0x91 && ufs_writer_clean(&writer));
    assert(decode(wide.last.upiu + 26, 4) == 69999);
    puts("native CDBs: WRITE(10/16), bounded SYNCHRONIZE CACHE(10/16), exact directions and lengths, zero and overflow denials");
}

static void test_failure_and_order(void)
{
    struct media disk = { .range = { 64, IMAGE_BLOCKS, 1024, 0 }, .image = tmpfile() };
    struct ufs_writer writer = { 0 };
    uint8_t data[BLOCK * 3];
    assert(disk.image != NULL);
    memset(data, 0, sizeof(data));
    for (unsigned i = 0; i < IMAGE_BLOCKS; i++) assert(fwrite(data, 1, BLOCK, disk.image) == BLOCK);
    assert(fflush(disk.image) == 0);
    assert(ufs_writer_start(&writer, &disk.range, 1, submit, &disk) == 0);
    /* A write completion alone is volatile. A checked range sync makes it
     * durable before the next journal record or header is issued. */
    memset(data, 0x12, sizeof(data));
    assert(ufs_writer_write(&writer, 66, data, BLOCK) == 0);
    assert(durable_byte(disk.image, 2) == 0 && !ufs_writer_clean(&writer));
    assert(ufs_writer_sync(&writer) == 0 && ufs_writer_clean(&writer));
    assert(durable_byte(disk.image, 2) == 0x12 && durable_byte(disk.image, 3) == 0);
    memset(data, 0x35, sizeof(data));
    assert(ufs_writer_write(&writer, 67, data, BLOCK) == 0);
    disk.fail_at = disk.calls + 1;
    disk.failure = EIO;
    assert(ufs_writer_sync(&writer) == EIO && !ufs_writer_clean(&writer));
    assert(durable_byte(disk.image, 2) == 0x12 && durable_byte(disk.image, 3) == 0);
    assert(ufs_writer_write(&writer, 67, data, BLOCK) == EIO && disk.calls == disk.fail_at);
    assert(ufs_writer_sync(&writer) == EIO && disk.calls == disk.fail_at);
    assert(ufs_writer_start(&writer, &disk.range, 1, submit, &disk) == EBUSY);
    /* A timeout after the first chunk fences the unsynced extent without
     * reissuing the ambiguous command. Drop the model's volatile cache. */
    memset(disk.pending, 0, sizeof(disk.pending));
    writer = (struct ufs_writer){ 0 };
    assert(ufs_writer_start(&writer, &disk.range, 1, submit, &disk) == 0);
    disk.fail_at = disk.calls + 2;
    disk.failure = ETIMEDOUT;
    assert(ufs_writer_write(&writer, 68, data, sizeof(data)) == ETIMEDOUT);
    assert(!ufs_writer_clean(&writer) && disk.pending[4] && !disk.pending[5]);
    assert(ufs_writer_sync(&writer) == EIO && disk.calls == disk.fail_at);
    assert(durable_byte(disk.image, 4) == 0 && fclose(disk.image) == 0);
    puts("native write ordering: disposable backing image, explicit durability, failed sync, partial timeout and no retry");
}

int main(void)
{
    test_policy();
    test_failure_and_order();
    return 0;
}
'''

efi_prefix = r'''
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "efi.h"

#define BLOCK_BUFFER_SIZE 8192u
static uint8_t block_buffer[BLOCK_BUFFER_SIZE], durable[BLOCK_BUFFER_SIZE];
static uint64_t block_writes, block_writes_refused, block_write_bytes, block_write_first, block_write_blocks;
static uint32_t block_write_media_id;
static int block_write_failed, block_write_part;
static char events[32];
static unsigned event_count;
static efi_status write_error, flush_error, read_error;
static bool corrupt;

static void mark(char event) { assert(event_count < sizeof(events)); events[event_count++] = event; }
static void print(const char *format, ...) { (void)format; }
static void flush_dcache(uint64_t first, uint64_t end) { assert(end > first); mark('C'); }
static uint32_t ufs_crc32(const uint8_t *buf, uint64_t n)
{
    uint32_t sum = 0;
    for (uint64_t i = 0; i < n; i++) sum = sum * 31 + buf[i];
    return sum;
}

static efi_status mock_write(efi_block_io *self, uint32_t id, uint64_t lba, uint64_t size, void *src)
{
    assert(id == self->media->media_id && lba >= block_write_first && size <= sizeof(durable));
    mark('W');
    if (write_error == 0) memcpy(durable, src, size);
    return write_error;
}
static efi_status mock_flush(efi_block_io *self) { (void)self; mark('F'); return flush_error; }
static efi_status mock_read(efi_block_io *self, uint32_t id, uint64_t lba, uint64_t size, void *dst)
{
    assert(id == self->media->media_id && lba >= block_write_first && size <= sizeof(durable));
    mark('R');
    memcpy(dst, durable, size);
    if (corrupt) ((uint8_t *)dst)[0] ^= 1;
    return read_error;
}
'''

efi_test = r'''
static void reset(void)
{
    block_write_first = 3145728;
    block_write_blocks = 8389115;
    block_write_part = 3;
    block_write_media_id = 7;
    block_write_failed = block_writes = block_write_bytes = block_writes_refused = 0;
    event_count = write_error = flush_error = read_error = 0;
    corrupt = false;
    memset(block_buffer, 0x55, sizeof(block_buffer));
}

int main(void)
{
    uint64_t floor = 0;
    assert(!block_write_args("", &floor));
    assert(!block_write_args("ufs_write=0 ufs_data_first=3145728", &floor));
    assert(block_write_args("ufs_write=1", &floor) && floor == BLOCK_WRITE_FIRST);
    assert(block_write_args("ufs_write=1 ufs_data_first=0", &floor) && floor == BLOCK_WRITE_FIRST);
    assert(block_write_args("v=0  ufs_write=1 ufs_data_first=3145728", &floor) && floor == 3145728);
    assert(block_write_args("ufs_data_first=0x300000 ufs_write=1", &floor) && floor == 3145728);
    assert(!block_write_args("ufs_data_first=2042367 ufs_write=1", &floor));
    assert(!block_write_args("ufs_data_first=18446744073709551616 ufs_write=1", &floor));
    assert(!block_write_args("ufs_data_first=0xFFFFFFFFFFFFFFFFF ufs_write=1", &floor));
    assert(!block_write_args("ufs_data_first=0x ufs_write=1", &floor));
    assert(!block_write_args("ufs_data_first=3u ufs_write=1", &floor));
    assert(!block_write_args("ufs_data_first= ufs_write=1", &floor));
    assert(!block_write_args("ufs_data_first=-3000000 ufs_write=1", &floor));
    assert(!block_write_args("ufs_data_first=0 ufs_write=1 ufs_data_first=3145728", &floor));
    assert(!block_write_args("ufs_write=0 ufs_write=1", &floor));
    assert(!block_write_args("ufs_write=10", &floor));

    reset();
    efi_block_media media = { .media_id = 7, .block_size = 4096, .last_block = 8389114, .present = 1, .logical = 1 };
    efi_block_io bio = { .media = &media, .write_blocks = mock_write, .flush_blocks = mock_flush, .read_blocks = mock_read };
    const efi_status denied = EFI_ERROR_BIT | 15;
    assert(block_write_request(&bio, 2, BLOCK_OP_WRITE, block_write_first, 1) == denied);
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE, block_write_first - 1, 1) == denied);
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE, block_write_blocks - 1, 2) == denied);
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE, UINT64_MAX, 1) == denied);
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE, block_write_first, UINT64_MAX) == denied);
    assert(block_write_request(&bio, 3, BLOCK_OP_FLUSH, block_write_first, 2) == denied);
    media.last_block--;
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE, block_write_first, 1) == denied);
    media.last_block++;
    media.media_id++;
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE, block_write_first, 1) == denied);
    media.media_id--;
    media.logical = 0;
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE, block_write_first, 1) == denied);
    media.logical = 1;
    assert(event_count == 0 && !block_write_failed);
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE, block_write_first, 1) == 0);
    assert(event_count == 5 && memcmp(events, "CWFRC", 5) == 0 && block_writes == 1 && block_write_bytes == 4096);

    reset();
    flush_error = EFI_ERROR_BIT | 7;
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE, block_write_first, 1) == flush_error);
    assert(event_count == 3 && memcmp(events, "CWF", 3) == 0 && block_write_failed && block_writes == 0);
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE_FAST, block_write_first, 1) == denied && event_count == 3);
    assert(block_write_request(&bio, 3, BLOCK_OP_FLUSH, block_write_first, 1) == denied && event_count == 3);

    reset();
    write_error = EFI_ERROR_BIT | 18;
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE, block_write_first, 1) == write_error);
    assert(block_write_failed && event_count == 2 && memcmp(events, "CW", 2) == 0);
    reset();
    corrupt = true;
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE, block_write_first, 1) == (EFI_ERROR_BIT | 10));
    assert(block_write_failed && block_writes == 0);
    reset();
    assert(block_write_request(&bio, 3, BLOCK_OP_WRITE_FAST, block_write_first, 1) == 0);
    assert(event_count == 2 && memcmp(events, "CW", 2) == 0);
    assert(block_write_request(&bio, 3, BLOCK_OP_FLUSH, block_write_first, 1) == 0 && events[2] == 'F');
    reset();
    flush_error = EFI_ERROR_BIT | 7;
    assert(block_write_request(&bio, 3, BLOCK_OP_FLUSH, block_write_first, 1) == flush_error);
    assert(block_write_failed && event_count == 1 && events[0] == 'F');
    puts("EFI mailbox: data-floor and geometry denials, DMA/WRITE/FLUSH/READ order, no readback after flush failure, sticky write/flush/readback failures");
    return 0;
}
'''

kernel_prefix = r'''
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

#define NULL_PTR ((void *)0)
#define MIN(a, b) ((a) < (b) ? (a) : (b))
static unsigned depth, flush_count;
static bool controller_native, ufs_write_failed, ufs_data_unflushed;
static int ufs_data_mtx, ufs_write_mtx, ufs_lock, flush_error;
static int ufs_write_part = 0;
static uint64_t ufs_data_first = 3145728;
static uint32_t ufs_parts = 2, ufs_buffer_size = 8192;
static struct {
    unsigned flags;
    struct { unsigned block_size; uint64_t blocks; } part[2];
} page = { .part = { { 4096, 8389115 } } };
static const typeof(page) *ufs_page = &page;
static void lck_mtx_lock(int *lock)
{
    assert(lock == (depth == 0 ? &ufs_data_mtx : depth == 1 ? &ufs_write_mtx : &ufs_lock));
    depth++;
}
static void lck_mtx_unlock(int *lock)
{
    assert(lock == (depth == 3 ? &ufs_lock : depth == 2 ? &ufs_write_mtx : &ufs_data_mtx));
    depth--;
}
static bool ufshc_list_in(void) { assert(depth == 3); return controller_native; }
static int ufs_request(unsigned op, unsigned part, uint64_t lba, uint64_t count, void *dst, void *src);
'''

kernel_test = r'''
static int ufs_request(unsigned op, unsigned part, uint64_t lba, uint64_t count, void *dst, void *src)
{
    assert(depth == 3 && op == BLOCK_OP_FLUSH && part == 0 && lba == 3145728 && count == 1);
    assert(dst == NULL_PTR && src == NULL_PTR && ufs_mailbox_write_allowed(op, part, lba, count));
    flush_count++;
    return flush_error;
}

int main(void)
{
    assert(ufs_mailbox_write_allowed(BLOCK_OP_WRITE, 0, 3145728, 1));
    assert(ufs_mailbox_write_allowed(BLOCK_OP_WRITE_FAST, 0, 8389114, 1));
    assert(!ufs_mailbox_write_allowed(BLOCK_OP_WRITE, 0, 3145727, 1));
    assert(!ufs_mailbox_write_allowed(BLOCK_OP_WRITE, 0, 8389114, 2));
    assert(!ufs_mailbox_write_allowed(BLOCK_OP_WRITE, 0, 3145728, 3));
    assert(!ufs_mailbox_write_allowed(BLOCK_OP_WRITE, 0, UINT64_MAX, 1));
    assert(!ufs_mailbox_write_allowed(BLOCK_OP_FLUSH, 1, 3145728, 1));
    assert(!ufs_mailbox_write_allowed(BLOCK_OP_FLUSH, 0, 3145728, 2));
    page.flags = BLOCK_UFS_N1;
    assert(!ufs_mailbox_write_allowed(BLOCK_OP_WRITE, 0, 3145728, 1));
    page.flags = 0;
    uint64_t at, len = 1024;
    assert(ufs_data_window(4096, 512, 7, true, &at, &len) == EINVAL);
    assert(ufs_data_window(4096, 512, 7, false, &at, &len) == 0 && at == 3584 && len == 512);
    assert(ufs_data_window(4096, 512, 8, false, &at, &len) == 0 && len == 0);
    assert(ufs_data_window(4096, 512, -1, true, &at, &len) == EINVAL);
    assert(ufs_data_window(4096, 512, INT64_MAX, true, &at, &len) == EINVAL);

    controller_native = true;
    assert(ufs_data_flush() == 0 && flush_count == 0 && depth == 0);
    controller_native = false;
    ufs_data_unflushed = true;
    assert(ufs_data_flush() == 0 && flush_count == 1 && !ufs_data_unflushed && depth == 0);
    assert(ufs_data_flush() == 0 && flush_count == 1 && depth == 0);
    ufs_data_unflushed = true;
    flush_error = ETIMEDOUT;
    assert(ufs_data_flush() == ETIMEDOUT && flush_count == 2 && ufs_write_failed && ufs_data_unflushed);
    assert(ufs_data_flush() == EIO && flush_count == 2 && depth == 0);
    ufs_write_failed = false;
    controller_native = true;
    assert(ufs_data_flush() == EIO && flush_count == 2 && ufs_write_failed && depth == 0);
    puts("XNU mailbox: read-only profile, floor, complete write span, data/write/mailbox lock order and sticky flush failure");
    return 0;
}
'''

loader = (ROOT / "xnuloader/loader.c").read_text(encoding="utf-8")
kernel = (STORAGE / "hakios.ufs.c").read_text(encoding="utf-8")
defines = re.findall(r"^#define (?:BLOCK_OP_(?:WRITE|WRITE_FAST|FLUSH)|BLOCK_WRITE_FIRST|BLOCK_UFS_N1) +[^\n]+$", loader, re.M)
assert len(defines) == 5

with tempfile.TemporaryDirectory(prefix="ufs-write-test-") as temp_dir:
    folder = Path(temp_dir)
    cc = os.environ.get("CC", "cc")
    flags = ["-std=gnu11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
             "-I", str(STORAGE), "-I", str(ROOT / "xnuloader")]
    for name, pieces, extra in (
        ("native", [native], [STORAGE / "hakios.ufs_write.c"]),
        ("efi", ["#include <stdbool.h>", *defines, efi_prefix, section(loader, "UFS mailbox write arguments"),
                 section(loader, "UFS mailbox write submission"), efi_test], []),
        ("kernel", [*defines, kernel_prefix, section(kernel, "UFS kernel mailbox write gate"),
                    section(kernel, "UFS data cache synchronization"), section(kernel, "UFS data transfer window"),
                    kernel_test], []),
    ):
        c_path = folder / (name + ".c")
        output = folder / name
        c_path.write_text("\n".join(pieces), encoding="utf-8")
        subprocess.run([cc, *flags, str(c_path), *map(str, extra), "-o", str(output)], check=True)
        subprocess.run([str(output)], check=True)
