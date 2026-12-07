#!/usr/bin/env python3
"""Exercise the real UFS slot/doorbell and completion code against fake MMIO and DMA."""

import os
from pathlib import Path
import re
import subprocess
import tempfile


root = Path(__file__).resolve().parent.parent
drivers = root / "drivers/storage"
source = (drivers / "hakios.ufshc.c").read_text(encoding="utf-8")


def extract(first, last):
    text = first + source.split(first, 1)[1].split(last, 1)[0]
    return text.replace('__asm__ volatile ("dsb sy" ::: "memory");', '(void)0; /* host MMIO model */')


defines = re.findall(r"^#define (?:UFSHC_(?:UTRL\w+|IS|HCS)|UTRD_[A-Z_]+|OCS_[A-Z_]+|UPIU_\w+|LUN_WELL_KNOWN|"
                     r"UCD_(?:RESPONSE|PRDT)|PRD_MAX|BLOCK|TIMEOUT_MS)\s+[^\r\n]+", source, re.M)
defs = r'''
#include "hakios.ufshc.h"
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#define __unused __attribute__((unused))
#define FALSE 0
#define PRIBIO 0
#define MIN(a, b) ((a) < (b) ? (a) : (b))
#define __builtin_arm_yield() ((void)0)
#define os_atomic_add(p, v, order) (*(p) += (v))
#define os_atomic_inc(p, order) (++*(p))
typedef int boolean_t;
typedef uintptr_t vm_offset_t;
'''

mocks = r'''
enum { SLOT = 1, BUFFER_BYTES = 512 * 1024 };
enum { COMPLETE, RESIDUAL, CHECK_CONDITION, TIMEOUT };
static uint32_t regs[64], request[8], descriptor[(UCD_PRDT + 32) / 4];
static uint8_t dma[BUFFER_BYTES], payload[BUFFER_BYTES];
static uint32_t take_back, hc_slot_buffer = BUFFER_BYTES, hc_lun_mask = 1;
static uint32_t hc_refused, hc_list_lo = 0x1000, hc_list_hi = 2;
static struct ufshc_loader hc_loader;
static struct ufs_writer hc_writer;
static struct hc_slot slot;
static bool hc_in, hc_closed, hc_dead, held, interrupts, taken;
static uint64_t hc_wait_us, hc_polls, hc_sleeps, hc_errors, clock_us;
static uint32_t hc_waiting, hc_done, hc_spin_us = 40;
static bool hc_poller_asleep;
static int hc_lock, hc_write_lock, outcome;
static unsigned ring_count, cleaned, slot_give, lock_attempts, reader_calls;
static bool paused, dma_ready;
static pthread_mutex_t writer_lock = PTHREAD_MUTEX_INITIALIZER, marker_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed = PTHREAD_COND_INITIALIZER;

static void hc_say(const char *format, ...) { (void)format; }
static void lck_mtx_lock(int *lock)
{
    if (lock == &hc_write_lock) {
        assert(pthread_mutex_lock(&marker_lock) == 0);
        lock_attempts++;
        assert(pthread_cond_broadcast(&changed) == 0);
        assert(pthread_mutex_unlock(&marker_lock) == 0);
        assert(pthread_mutex_lock(&writer_lock) == 0);
        return;
    }
    assert(lock == &hc_lock && !held);
    held = true;
}
static void lck_mtx_unlock(int *lock)
{
    if (lock == &hc_write_lock) {
        assert(pthread_mutex_unlock(&writer_lock) == 0);
        return;
    }
    assert(lock == &hc_lock && held);
    held = false;
}
static boolean_t ml_set_interrupts_enabled(boolean_t enable)
{
    bool previous = interrupts;
    interrupts = enable;
    return previous;
}
static uint32_t hc_read(uint32_t reg) { return regs[reg / 4]; }
static void hc_write(uint32_t reg, uint32_t value)
{
    assert(held && !interrupts && reg == UFSHC_UTRLDBR && value == 1u << SLOT);
    ring_count++;
    const uint8_t *cmd = (const uint8_t *)descriptor;
    if (cmd[16] == 0x2a || cmd[16] == 0x8a) assert(cleaned != 0);
    if (outcome == TIMEOUT) {
        regs[reg / 4] = value;
        return;
    }
    request[2] = OCS_SUCCESS;
    uint8_t *response = (uint8_t *)descriptor + UCD_RESPONSE;
    response[0] = UPIU_RESPONSE;
    response[3] = SLOT;
    if (outcome == RESIDUAL) response[15] = 1;
    if (outcome == CHECK_CONDITION) response[7] = 2;
}
static uint64_t mach_absolute_time(void) { return clock_us; }
static uint64_t hc_us_since(uint64_t then) { return ++clock_us - then; }
static int msleep(void *event, int *lock, int priority, const char *text, const struct timespec *delay)
{
    assert(event == &slot && lock == &hc_lock && priority == PRIBIO && text && delay && held);
    clock_us += 1000000;
    return 0;
}
static void wakeup(void *event) { (void)event; }
static void hc_off(void) { hc_dead = true; }
static struct hc_slot *hc_take(bool wait)
{
    assert(wait && !taken);
    if (hc_dead) return NULL;
    taken = true;
    return &slot;
}
static void hc_give(struct hc_slot *s) { assert(taken && s == &slot); taken = false; slot_give++; }
static void FlushPoC_DcacheRegion(vm_offset_t address, size_t bytes)
{
    assert(address == (vm_offset_t)dma && bytes != 0 && bytes <= sizeof(dma));
    assert(memcmp(dma, payload, bytes) == 0);
    cleaned++;
    assert(pthread_mutex_lock(&marker_lock) == 0);
    if (paused) {
        dma_ready = true;
        assert(pthread_cond_broadcast(&changed) == 0);
        while (paused) assert(pthread_cond_wait(&changed, &marker_lock) == 0);
    }
    assert(pthread_mutex_unlock(&marker_lock) == 0);
}

static int hc_read_extent(uint8_t lun, uint64_t offset, uint8_t *dst, uint64_t len)
{
    assert(lun == 0 && offset == 256 * BLOCK && len == 1 && ring_count >= 1 && !taken);
    reader_calls++;
    *dst = payload[0];
    return 0;
}
'''

checks = r'''
static struct ufs_writer reset(void)
{
    memset(regs, 0, sizeof(regs));
    memset(request, 0, sizeof(request));
    memset(descriptor, 0, sizeof(descriptor));
    memset(dma, 0, sizeof(dma));
    memset(payload, 0xa5, sizeof(payload));
    hc_loader = (struct ufshc_loader){ .take_back = &take_back, .write_range = { 256, 256, 1024, 0 } };
    slot = (struct hc_slot){ .number = SLOT, .utrd = request, .ucd = descriptor,
                            .ucd_pa = 0x22000, .data = dma, .data_pa = 0x200040000 };
    take_back = hc_waiting = hc_done = ring_count = cleaned = slot_give = 0;
    clock_us = 0;
    hc_closed = hc_dead = taken = held = false;
    hc_in = interrupts = true;
    outcome = COMPLETE;
    regs[UFSHC_UTRLBA / 4] = hc_list_lo;
    regs[UFSHC_UTRLBAU / 4] = hc_list_hi;
    regs[UFSHC_UTRLRSR / 4] = 1;
    struct ufs_writer writer = { 0 };
    assert(ufs_writer_start(&writer, &hc_loader.write_range, BUFFER_BYTES / BLOCK, hc_submit_mutation, NULL) == 0);
    return writer;
}

static void *write_thread(void *arg)
{
    (void)arg;
    assert(ufshc_write_blocks(0, 256, payload, BLOCK) == 0);
    return NULL;
}

static void *sync_thread(void *arg)
{
    (void)arg;
    assert(ufshc_sync_writes(0) == 0);
    return NULL;
}

static void *read_thread(void *arg)
{
    (void)arg;
    uint8_t byte = 0;
    assert(ufshc_read(0, 256 * BLOCK, &byte, 1) == 0 && byte == payload[0]);
    return NULL;
}

static void test_concurrent_io(void)
{
    pthread_t write, read, sync;

    hc_writer = reset();
    lock_attempts = reader_calls = 0;
    paused = true;
    dma_ready = false;
    assert(pthread_create(&write, NULL, write_thread, NULL) == 0);
    assert(pthread_mutex_lock(&marker_lock) == 0);
    while (!dma_ready) assert(pthread_cond_wait(&changed, &marker_lock) == 0);
    assert(pthread_create(&read, NULL, read_thread, NULL) == 0);
    assert(pthread_create(&sync, NULL, sync_thread, NULL) == 0);
    while (lock_attempts < 3) assert(pthread_cond_wait(&changed, &marker_lock) == 0);
    assert(ring_count == 0 && reader_calls == 0);
    paused = false;
    assert(pthread_cond_broadcast(&changed) == 0);
    assert(pthread_mutex_unlock(&marker_lock) == 0);
    assert(pthread_join(write, NULL) == 0 && pthread_join(read, NULL) == 0 && pthread_join(sync, NULL) == 0);
    assert(reader_calls == 1 && ring_count == 2 && ufs_writer_clean(&hc_writer));
}

int main(void)
{
    struct ufs_writer writer = reset();
    hc_loader.write_range = (struct ufs_write_range){ 0 };
    assert(ufshc_write_blocks(0, 256, payload, BLOCK) == EROFS && ufshc_sync_writes(0) == EROFS);
    assert(ring_count == 0);
    struct ufs_scsi_command read = { .upiu = { [0] = 1, [1] = 0x40, [3] = SLOT, [14] = 0x10,
                                             [16] = 0x28, [20] = 1, [24] = 1 }, .dw0 = 0x14000000 };
    assert(hc_place(&slot, &read, BLOCK, false) == 0 && hc_ring(&slot, NULL, 0) == 0 && ring_count == 1);

    writer = reset();
    assert(ufs_writer_write(&writer, 256, payload, PRD_MAX + BLOCK) == 0);
    assert(cleaned == 1 && ring_count == 1 && slot_give == 1 && (request[7] & 0xffff) == 2);
    assert(ufs_writer_sync(&writer) == 0 && ufs_writer_clean(&writer));
    assert(cleaned == 1 && ring_count == 2 && slot_give == 2 && (request[7] & 0xffff) == 0);
    assert(!taken && !hc_dead && interrupts && !held);

    writer = reset();
    struct ufs_scsi_command sample = { .upiu = { [0] = 1, [1] = 0x20, [3] = SLOT, [14] = 0x10,
                                              [16] = 0x2a, [20] = 1, [24] = 1 }, .dw0 = 0x12000000 };
    assert(hc_place(&slot, &sample, BLOCK, false) == EPERM);
    assert(hc_place(&slot, &sample, BLOCK, true) == 0);
    assert(hc_ring(&slot, NULL, 0) == EPERM);
    const struct ufs_write_range allowed = hc_loader.write_range;
    hc_loader.write_range = (struct ufs_write_range){0};
    assert(hc_ring(&slot, &sample, BLOCK) == EPERM);
    hc_loader.write_range = allowed;
    descriptor[UCD_PRDT / 4] ^= BLOCK;
    assert(hc_ring(&slot, &sample, BLOCK) == EPERM);
    descriptor[UCD_PRDT / 4] ^= BLOCK;
    take_back = 1;
    assert(hc_ring(&slot, &sample, BLOCK) == ENXIO);
    take_back = 0;
    regs[UFSHC_UTRLBA / 4] ^= 0x5000;
    assert(hc_ring(&slot, &sample, BLOCK) == ENXIO && ring_count == 0);

    writer = reset();
    outcome = RESIDUAL;
    assert(ufs_writer_write(&writer, 256, payload, BLOCK) == EIO && ring_count == 1);
    assert(hc_dead && !taken && slot_give == 1 && !ufs_writer_clean(&writer));
    assert(ufs_writer_write(&writer, 256, payload, BLOCK) == EIO && ring_count == 1);
    writer = reset();
    assert(ufs_writer_write(&writer, 256, payload, BLOCK) == 0);
    outcome = CHECK_CONDITION;
    assert(ufs_writer_sync(&writer) == EIO && ring_count == 2 && hc_dead && !ufs_writer_clean(&writer));
    writer = reset();
    outcome = TIMEOUT;
    assert(ufs_writer_write(&writer, 256, payload, BLOCK) == ETIMEDOUT);
    assert(hc_dead && taken && slot_give == 0 && ring_count == 1 && !ufs_writer_clean(&writer));
    assert(ufs_writer_sync(&writer) == EIO && ring_count == 1 && slot_give == 0);
    test_concurrent_io();
    puts("UFS HCI model: DMA copy/clean, PRDT and scope checks at the doorbell, handoff refusal, residual/SCSI failure, timed-out slot quarantine, concurrent read/write/flush ordering");
    return 0;
}
'''

parts = [defs, *defines, extract("struct hc_slot {", "static vm_offset_t hc;"), mocks,
         extract("static const char *\nhc_refusal(", "static void\nhc_make_read("),
         extract("static void\nhc_put(", "/* END UFS controller command submission */"),
         extract("static int\nhc_complete(", "static struct hc_slot *\nhc_take("),
         extract("int\nufshc_read(", "/* BEGIN UFS controller mutation transport */"),
         extract("static int\nhc_submit_mutation(", "/* END UFS controller mutation transport */"),
         extract("int\nufshc_write_blocks(", "/* ---- the proof, and the switches ---- */"), checks]
with tempfile.TemporaryDirectory(prefix="ufs-hci-mutation-test-") as temp_dir:
    folder = Path(temp_dir)
    test = folder / "test.c"
    executable = folder / "test"
    test.write_text("\n".join(parts), encoding="utf-8")
    subprocess.run([os.environ.get("CC", "cc"), "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                    "-fno-sanitize-recover=all", "-pthread", "-I", str(drivers), str(test), str(drivers / "hakios.ufs_write.c"),
                    "-o", str(executable)], check=True)
    subprocess.run([str(executable)], check=True, timeout=20)
