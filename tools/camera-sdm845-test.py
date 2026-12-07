#!/usr/bin/env python3
"""Compile the real SDM845 preflight and common dispatch against read-only fake MMIO.
Run on Linux/WSL: python3 tools/camera-sdm845-test.py (clang, ASan + UBSan).
No phone, firmware, cross compiler or hardware access.
"""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / 'devices/fajita/drivers/camera/hakios.camera_sdm845.c'
COMMON = ROOT / 'drivers/camera/hakios.camera.c'

STUB = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#define __unused __attribute__((unused))
#define __printflike(a,b) __attribute__((format(printf,a,b)))
#define NSEC_PER_SEC 1000000000u
#define KERN_SUCCESS 0
#define PAGE_MASK 4095
#define KMA_KOBJECT 1
#define KMA_ZERO 2
#define KMA_DATA 4
#define VM_KERN_MEMORY_IOKIT 0
typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef int kern_return_t;
typedef int thread_t;
typedef int wait_result_t;
static struct { struct { uintptr_t v_baseAddr; } video; } PE_state;
static uint64_t midr;
static uint64_t mock_midr(void) { return midr; }
#define __builtin_arm_rsr64(name) mock_midr()
static uint32_t arg_cam, arg_fake, arg_after;
static bool has_cam, has_after;
static unsigned maps, starts, deallocs, terminations, allocations, dispatched;
static unsigned fail_map, fail_thread, delayed;
static char logbuf[16384];
static size_t loglen;
static void *regions[4];
static const uintptr_t addresses[] = {0xad00000, 0x3500000, 0x3900000, 0x3d00000};
static const size_t lengths[] = {0x10000, 0x100000, 0x100000, 0x100000};
static bool PE_parse_boot_argn(const char *name, void *out, size_t size) {
    assert(size == sizeof(uint32_t));
    if (!strcmp(name, "cam")) { if (!has_cam) return false; *(uint32_t *)out = arg_cam; return true; }
    if (!strcmp(name, "cam_fake")) { *(uint32_t *)out = arg_fake; return true; }
    if (!strcmp(name, "cam_after")) { if (!has_after) return false; *(uint32_t *)out = arg_after; return true; }
    return false;
}
void loader_log_putc(char c) {
    assert(loglen + 1 < sizeof(logbuf)); logbuf[loglen++] = c; logbuf[loglen] = 0;
}
static bool ml_get_interrupts_enabled(void) { return false; }
vm_offset_t ml_io_map(vm_offset_t pa, vm_size_t size) {
    ++maps;
    if (maps == fail_map) return 0;
    for (unsigned i = 0; i < 4; ++i) if (pa == addresses[i]) {
        assert(size == lengths[i]); return (vm_offset_t)regions[i];
    }
    assert(!"unexpected physical address"); return 0;
}
static void delay_for_interval(uint32_t n, uint32_t scale) { assert(scale == NSEC_PER_SEC); delayed = n; }
static thread_t current_thread(void) { return 1; }
kern_return_t thread_terminate(thread_t t) { assert(t == 1); ++terminations; return 0; }
static void thread_deallocate(thread_t t) { assert(t == 1); ++deallocs; }
static kern_return_t kernel_thread_start(void (*fn)(void *, wait_result_t), void *p, thread_t *t) {
    ++starts;
    if (fail_thread) return 1;
    *t = 1; fn(p, 0); return 0;
}
static void reset(void) {
    for (unsigned i = 0; i < 4; ++i) {
        if (regions[i]) assert(munmap(regions[i], lengths[i]) == 0);
        regions[i] = mmap(NULL, lengths[i], PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANONYMOUS, -1, 0);
        assert(regions[i] != MAP_FAILED);
    }
    has_cam = true; has_after = false; arg_cam = 1; arg_fake = arg_after = 0;
    maps = starts = deallocs = terminations = allocations = dispatched = 0;
    fail_map = fail_thread = delayed = 0;
    loglen = 0; logbuf[0] = 0;
    midr = 0x517f803c; PE_state.video.v_baseAddr = 0x9d400000;
}
static void protect(void) {
    for (unsigned i = 0; i < 4; ++i) assert(mprotect(regions[i], lengths[i], PROT_READ) == 0);
}
static void cleanup(void) {
    for (unsigned i = 0; i < 4; ++i) assert(munmap(regions[i], lengths[i]) == 0);
}
'''

PREFLIGHT_TEST = r'''
static unsigned cases;
static void refused(const char *reason) {
    protect(); hakios_camera_sdm845_init();
    assert(maps == 0 && starts == 0);
    if (reason) assert(strstr(logbuf, reason));
    ++cases;
}
int main(void) {
    reset(); has_cam = false; refused(NULL); assert(!loglen);
    reset(); arg_cam = 0; refused(NULL); assert(!loglen);
    for (unsigned mode = 2; mode <= 6; ++mode) {
        reset(); arg_cam = mode; refused("only read-only cam=1");
    }
    reset(); arg_cam = UINT32_MAX; refused("only read-only cam=1");
    reset(); arg_fake = 1; refused("cam_fake refused");
    reset(); midr = 0x410fd034; refused("identity mismatch");
    reset(); midr = 0x517f804c; refused("identity mismatch");
    reset(); PE_state.video.v_baseAddr = 0xe1000000; refused("identity mismatch");
    reset(); has_after = true; arg_after = 121; refused("0..120");
    reset(); has_after = true; arg_after = UINT32_MAX; refused("0..120");
    for (unsigned i = 1; i <= 4; ++i) {
        reset(); fail_map = i; protect(); hakios_camera_sdm845_init();
        assert(maps == i && terminations == 1 && deallocs == 1);
        assert(strstr(logbuf, "mapping failed") && !strstr(logbuf, "snapshot complete")); ++cases;
    }
    reset(); fail_thread = 1; protect(); hakios_camera_sdm845_init();
    assert(starts == 1 && !maps && !deallocs && strstr(logbuf, "cannot start")); ++cases;
    reset(); *(uint32_t *)((char *)regions[0] + 0xb134) = UINT32_MAX;
    protect(); hakios_camera_sdm845_init();
    assert(strstr(logbuf, "all ones") && !strstr(logbuf, "snapshot complete")); ++cases;
    reset(); *(uint32_t *)((char *)regions[1] + 9*0x1000+4) = UINT32_MAX;
    protect(); hakios_camera_sdm845_init();
    assert(strstr(logbuf, "GPIO9 returned all ones") && !strstr(logbuf, "snapshot complete")); ++cases;
    for (unsigned i = 0; i < 3; ++i) {
        reset();
        if (i) { has_after = true; arg_after = i == 1 ? 0 : 120; midr = 0x516f802d; }
        const unsigned expected[][2] = {{1,8},{1,9},{3,13},{3,14},{3,15},{3,17},{3,18},{3,19},{3,20},
            {3,23},{1,27},{1,28},{2,31},{1,77},{1,78},{2,79},{2,104},{2,117}};
        for (unsigned p = 0; p < sizeof(expected)/sizeof(expected[0]); ++p) {
            *(uint32_t *)((char *)regions[expected[p][0]] + expected[p][1]*0x1000) = 0x12340000 + expected[p][1];
        }
        protect(); hakios_camera_sdm845_init();
        for (unsigned p = 0; p < sizeof(expected)/sizeof(expected[0]); ++p) {
            char stamp[32]; snprintf(stamp, sizeof(stamp), "cfg=0x%08x", 0x12340000 + expected[p][1]);
            assert(strstr(logbuf, stamp));
        }
        assert(starts == 1 && maps == 4 && terminations == 1 && deallocs == 1);
        assert(delayed == (i ? arg_after : 20));
        assert(strstr(logbuf, "snapshot complete (read-only)"));
        assert(strstr(logbuf, "sensor identity and capture NOT verified"));
        assert(strstr(logbuf, "gpio79 sub-supply-gpio79") && strstr(logbuf, "mclk3_cbcr"));
        ++cases;
    }
    cleanup(); printf("SDM845 preflight: %u cases passed, MMIO pages read-only\n", cases);
}
'''

DISPATCH_STUB = r'''
static uint32_t level;
static bool fake;
static uint64_t keep_bytes;
static vm_offset_t keep;
static int kernel_map;
static void say(const char *fmt, ...) { (void)fmt; }
void hakios_camera_sdm845_init(void) { ++dispatched; }
static void camera_thread(void *p, wait_result_t r) { (void)p; (void)r; }
static int kmem_alloc_contig(int map, vm_offset_t *p, size_t size, int mask, int a, int b, int flags, int tag) {
    (void)map; (void)p; (void)size; (void)mask; (void)a; (void)b; (void)flags; (void)tag;
    ++allocations; return 0;
}
'''
DISPATCH_TEST = r'''
int main(void) {
    unsigned cases = 0;
    for (unsigned platform = 0; platform < 3; ++platform) {
        for (unsigned mode = 0; mode <= 6; ++mode) {
            reset(); arg_cam = mode; arg_fake = 1;
            if (platform == 1) PE_state.video.v_baseAddr = 0xe1000000;
            if (platform == 2) midr = 0x410fd034;
            hakios_camera_init();
            assert(!maps && !starts && !allocations && !level);
#ifdef HAKIOS_CAMERA_SDM845
            assert(dispatched == (mode != 0));
#else
            assert(!dispatched);
#endif
            ++cases;
        }
    }
    reset(); has_cam = false; hakios_camera_init(); assert(!starts && !dispatched); ++cases;
    reset(); midr = 0x410fd410; PE_state.video.v_baseAddr = 0xe1000000;
    hakios_camera_init();
#ifdef HAKIOS_CAMERA_IMX371
    assert(!starts && dispatched == 1 && !level);
#else
    assert(starts == 1 && !dispatched && level == 1);
#endif
    ++cases;
    cleanup(); printf("Common dispatch: %u cases passed\n", cases);
}
'''


def run():
    common = COMMON.read_text(encoding='utf-8')
    start = common.index('void\nhakios_camera_init(void)')
    end = common.index('/* At the run\'s end', start)
    init = common[start:end]
    with tempfile.TemporaryDirectory(prefix='camera-sdm845-test-') as tmp:
        tmp = Path(tmp)
        for name in ('kern/clock.h', 'kern/thread.h', 'libkern/libkern.h',
                     'mach/mach_types.h', 'machine/machine_routines.h',
                     'pexpert/pexpert.h', 'sys/systm.h'):
            header = tmp / name
            header.parent.mkdir(parents=True, exist_ok=True)
            header.write_text('', encoding='utf-8')
        variants = [
            ('preflight', STUB + '\n' + DRIVER.read_text(encoding='utf-8') + PREFLIGHT_TEST, []),
            ('dispatch-enabled', STUB + DISPATCH_STUB + init + DISPATCH_TEST, ['-DHAKIOS_CAMERA_SDM845=1']),
            ('dispatch-disabled', STUB + DISPATCH_STUB + init + DISPATCH_TEST, []),
            ('dispatch-exclusive', STUB + DISPATCH_STUB + init + DISPATCH_TEST,
             ['-DHAKIOS_CAMERA_SDM845=1', '-DHAKIOS_CAMERA_IMX371=1']),
        ]
        for name, code, flags in variants:
            source = tmp / (name + '.c')
            exe = tmp / name
            source.write_text(code, encoding='utf-8')
            subprocess.run([os.environ.get('CC', 'clang'), '-std=gnu11', '-g', '-O1',
                            '-Wall', '-Wextra', '-Werror', '-Wno-unused-function',
                            '-Wno-unused-variable', '-fsanitize=address,undefined',
                            '-fno-omit-frame-pointer', '-I', str(tmp), *flags,
                            str(source), '-o', str(exe)], check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == '__main__':
    run()
