#!/usr/bin/env python3
"""Host-only tests of the real fajita audio preflight, MBN parser and guards.

Linux/WSL: python3 -I tools/audio-sdm845-test.py [--firmware /path/adsp.mbn]
Requires clang (or CC) and ASan/UBSan. No kernel build, phone, physical MMIO,
firmware authentication, DSP loading or execution. A missing default local MBN
is explicitly skipped; an explicitly supplied missing --firmware is an error.
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AUDIO = ROOT / 'drivers/audio'
DRIVER = ROOT / 'devices/fajita/drivers/audio/hakios.audio_sdm845.c'
IMAGE = ROOT / 'xnu/files/bsd/sys/hakios.adsp_image.h'

BASE = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#define __unused __attribute__((unused))
#define __printflike(a,b) __attribute__((format(__printf__,a,b)))
#define NSEC_PER_SEC 1000000000u
#define KERN_SUCCESS 0
typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef int kern_return_t;
typedef int thread_t;
typedef int wait_result_t;
static struct { struct { uintptr_t v_baseAddr; } video; } PE_state;
static uint64_t midr;
static uint64_t mock_midr(void) { return midr; }
#define __builtin_arm_rsr64(name) mock_midr()
static struct { const char *name; uint32_t value; } args[16];
static unsigned nargs, starts, deallocs, terminations, maps, delayed, effects;
static bool fail_thread, execute_thread;
static char logbuf[32768];
static size_t loglen;
static unsigned cases;
static const char *case_name;
#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d [%s]: %s\n", __FILE__, __LINE__, case_name, #x); abort(); \
} } while (0)
static void begin(const char *name) { case_name = name; ++cases; }
static void arg(const char *name, uint32_t value) {
    CHECK(nargs < sizeof(args)/sizeof(args[0]));
    args[nargs].name = name; args[nargs++].value = value;
}
static bool PE_parse_boot_argn(const char *name, void *out, size_t size) {
    CHECK(size == sizeof(uint32_t));
    for (unsigned i = 0; i < nargs; ++i) if (!strcmp(name, args[i].name)) {
        memcpy(out, &args[i].value, size); return true;
    }
    return false;
}
static int capture_printf(const char *fmt, ...) __printflike(1, 2);
static int capture_printf(const char *fmt, ...) {
    va_list ap; va_start(ap, fmt);
    int n = vsnprintf(logbuf + loglen, sizeof(logbuf) - loglen, fmt, ap);
    va_end(ap); CHECK(n >= 0 && (size_t)n < sizeof(logbuf) - loglen);
    loglen += (size_t)n; return n;
}
#define printf capture_printf
void loader_log_putc(char c) {
    CHECK(loglen + 1 < sizeof(logbuf)); logbuf[loglen++] = c; logbuf[loglen] = 0;
}
static bool ml_get_interrupts_enabled(void) { return false; }
static void delay_for_interval(uint32_t n, uint32_t scale) {
    CHECK(scale == NSEC_PER_SEC); delayed = n;
}
static thread_t current_thread(void) { return 1; }
kern_return_t thread_terminate(thread_t t) { CHECK(t == 1); ++terminations; return 0; }
static void thread_deallocate(thread_t t) { CHECK(t == 1); ++deallocs; }
static kern_return_t kernel_thread_start(void (*fn)(void *, wait_result_t), void *p, thread_t *t) {
    ++starts;
    if (fail_thread) return 1;
    *t = 1;
    if (execute_thread) fn(p, 0);
    return 0;
}
static void reset_base(void) {
    nargs = starts = deallocs = terminations = maps = effects = loglen = 0;
    delayed = UINT32_MAX; fail_thread = execute_thread = false; logbuf[0] = 0;
    midr = 0x517f803c; PE_state.video.v_baseAddr = 0x9d400000;
}
'''

FIXTURE = r'''
#include <sys/hakios.adsp_image.h>
/* Four program headers: metadata, hash, two disjoint PT_LOADs. */
static uint8_t fixture[1024];
static void le32(uint8_t *p, uint32_t v) {
    for (unsigned i = 0; i < 4; ++i) p[i] = (uint8_t)(v >> (8*i));
}
static void ph(unsigned i, unsigned field, uint32_t v) { le32(fixture + 52 + 32*i + field, v); }
static void make_image(void) {
    memset(fixture, 0, sizeof(fixture));
    memcpy(fixture, "\177ELF\1\1\1", 7);
    fixture[16] = 2; fixture[18] = 164; fixture[20] = 1;
    le32(fixture + 28, 52); fixture[40] = 52; fixture[42] = 32; fixture[44] = 4;
    ph(0, 16, 180);
    ph(1, 4, 0x100); ph(1, 16, 32); ph(1, 24, 0x02000000);
    ph(2, 0, 1); ph(2, 4, 0x200); ph(2, 12, HAKIOS_ADSP_BASE);
    ph(2, 16, 16); ph(2, 20, 32);
    ph(3, 0, 1); ph(3, 4, 0x300); ph(3, 12, HAKIOS_ADSP_BASE + 0x1000);
    ph(3, 16, 8); ph(3, 20, 0x1000);
}
'''

PREFLIGHT_STUB = r'''
#define NULLVP NULL
#define VREG 1
#define Z_WAITOK 1
#define UIO_READ 1
#define UIO_SYSSPACE 1
typedef void *vnode_t;
typedef void *vfs_context_t;
static int node;
static vnode_t rootvnode;
struct vnode_attr { uint64_t va_data_size; bool supported; };
#define VATTR_INIT(a) memset((a), 0, sizeof(*(a)))
#define VATTR_WANTED(a, field) ((void)(a))
#define VATTR_IS_SUPPORTED(a, field) ((a)->supported)
static unsigned lookups, vputs, reads, allocs, frees, fail_map;
static bool ram_missing, system_missing, attr_error, unsupported, not_regular, fail_alloc;
static int read_error, residual;
static uint64_t file_size;
static void *buffer, *regions[2];
static size_t buffer_size;
static vfs_context_t vfs_context_kernel(void) { return &node; }
static void *vfs_context_ucred(vfs_context_t c) { CHECK(c == &node); return c; }
static void *vfs_context_proc(vfs_context_t c) { CHECK(c == &node); return c; }
static int vnode_lookup(const char *path, int flags, vnode_t *v, vfs_context_t c) {
    CHECK(flags == 0 && c == &node && lookups < 2);
    /* Only these paths, in this order; no partition/device-node fallback. */
    if (lookups++ == 0) {
        CHECK(!strcmp(path, "/redwood/fw/adsp.mbn"));
        if (ram_missing) return 2;
    } else {
        CHECK(ram_missing && !strcmp(path, "/fw/adsp.mbn"));
        if (system_missing) return 2;
    }
    *v = &node; return 0;
}
static int vnode_vtype(vnode_t v) { CHECK(v == &node); return not_regular ? 2 : VREG; }
static int vnode_getattr(vnode_t v, struct vnode_attr *a, vfs_context_t c) {
    CHECK(v == &node && c == &node);
    a->va_data_size = file_size; a->supported = !unsupported; return attr_error;
}
static void vnode_put(vnode_t v) { CHECK(v == &node); ++vputs; }
static void *kalloc_data(size_t size, int flags) {
    ++allocs; CHECK(flags == Z_WAITOK && size == file_size && buffer == NULL);
    if (fail_alloc) return NULL;
    buffer = malloc(size); CHECK(buffer != NULL); buffer_size = size;
    return buffer;
}
static void kfree_data(void *p, size_t size) {
    CHECK(p == buffer && size == buffer_size); ++frees; free(p); buffer = NULL;
}
static int vn_rdwr(int op, vnode_t v, char *data, int len, int offset,
                   int space, int flags, void *cred, int *left, void *proc) {
    CHECK(op == UIO_READ && v == &node && data == buffer && (uint64_t)len == file_size);
    CHECK(offset == 0 && space == UIO_SYSSPACE && flags == 0 && cred == &node && proc == &node);
    ++reads; memset(data, 0, (size_t)len);
    size_t copied = (size_t)len < sizeof(fixture) ? (size_t)len : sizeof(fixture);
    memcpy(data, fixture, copied); *left = residual; return read_error;
}
vm_offset_t ml_io_map(vm_offset_t pa, vm_size_t size) {
    ++maps; CHECK(size == 0x100000);
    /* Whitelist only TLMM: ADSP/WLAN, LPASS, GCC, PMIC and other maps fail. */
    CHECK(pa == 0x03500000 || pa == 0x03900000);
    if (maps == fail_map) return 0;
    return (vm_offset_t)regions[pa == 0x03900000];
}
static const unsigned pin_tiles[][2] = {{1,54},{1,58},{1,59},{1,60},{1,61},{1,64},{0,69}};
static void reset(void) {
    reset_base(); make_image(); execute_thread = true;
    lookups = vputs = reads = allocs = frees = fail_map = 0;
    ram_missing = system_missing = attr_error = unsupported = not_regular = fail_alloc = false;
    read_error = residual = 0; file_size = sizeof(fixture); rootvnode = &node;
    CHECK(buffer == NULL);
    for (unsigned i = 0; i < 2; ++i) {
        if (regions[i]) CHECK(munmap(regions[i], 0x100000) == 0);
        regions[i] = mmap(NULL, 0x100000, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANONYMOUS, -1, 0);
        CHECK(regions[i] != MAP_FAILED);
    }
    for (unsigned i = 0; i < 7; ++i) {
        uint32_t *p = (uint32_t *)((char *)regions[pin_tiles[i][0]] + pin_tiles[i][1]*0x1000);
        p[0] = 0x12340000 + pin_tiles[i][1]; p[1] = 0x56780000 + pin_tiles[i][1];
    }
}
static void invoke(void) {
    for (unsigned i = 0; i < 2; ++i) CHECK(mprotect(regions[i], 0x100000, PROT_READ) == 0);
    hakios_audio_sdm845_init();
    CHECK(buffer == NULL);
}
'''

PREFLIGHT_TEST = r'''
static void idle(const char *reason) {
    invoke(); CHECK(!starts && !maps && !lookups && !allocs);
    if (reason) CHECK(strstr(logbuf, reason)); else CHECK(!loglen);
}
static void complete(unsigned expected_delay, bool firmware) {
    invoke();
    CHECK(starts == 1 && maps == 2 && terminations == 1 && deallocs == 1);
    CHECK(delayed == expected_delay);
    CHECK(strstr(logbuf, "read-only snapshot complete; playback/capture NOT implemented"));
    for (unsigned i = 0; i < 7; ++i) {
        char stamp[100];
        snprintf(stamp, sizeof(stamp), "cfg=%#x io=%#x", 0x12340000 + pin_tiles[i][1],
                 0x56780000 + pin_tiles[i][1]);
        CHECK(strstr(logbuf, stamp));
    }
    if (firmware) {
        CHECK(lookups == (ram_missing ? 2u : 1u) && vputs == 1 && reads == 1 && allocs == 1 && frees == 1);
        CHECK(strstr(logbuf, "MBN layout valid: 2 segments"));
        CHECK(strstr(logbuf, "signature NOT authenticated; DSP NOT loaded or started"));
    } else CHECK(!lookups && !reads && !allocs);
}
static void file_refused(const char *reason, unsigned l, unsigned p, unsigned a, unsigned r, unsigned f) {
    invoke(); CHECK(starts == 1 && terminations == 1 && deallocs == 1 && !maps);
    CHECK(lookups == l && vputs == p && allocs == a && reads == r && frees == f);
    CHECK(strstr(logbuf, reason) && !strstr(logbuf, "snapshot complete"));
    CHECK(!strstr(logbuf, "MBN layout valid"));
}
int main(void) {
    begin("absent audio_probe"); reset(); idle(NULL);
    begin("zero audio_probe"); reset(); arg("audio_probe", 0); idle(NULL);
    const uint32_t invalid[] = {3, UINT32_MAX};
    for (unsigned i = 0; i < 2; ++i) {
        begin("invalid mode"); reset(); arg("audio_probe", invalid[i]); idle("must be 1 (pins) or 2");
    }
    const uint64_t wrong_midr[] = {0x410fd034, 0x517f804c};
    for (unsigned i = 0; i < 2; ++i) {
        begin("MIDR mismatch"); reset(); arg("audio_probe", 1); midr = wrong_midr[i]; idle("identity mismatch");
    }
    begin("framebuffer mismatch"); reset(); arg("audio_probe", 2);
    PE_state.video.v_baseAddr = 0xe1000000; idle("identity mismatch");
    for (unsigned i = 0; i < 2; ++i) {
        begin("invalid delay"); reset(); arg("audio_probe", 1); arg("audio_after", i ? UINT32_MAX : 121);
        idle("0..120");
    }
    begin("thread failure"); reset(); arg("audio_probe", 2); fail_thread = true; invoke();
    CHECK(starts == 1 && !maps && !lookups && !allocs && !deallocs && !terminations);
    CHECK(strstr(logbuf, "cannot start preflight thread"));
    for (unsigned i = 1; i <= 2; ++i) {
        begin("TLMM map failure"); reset(); arg("audio_probe", 1); fail_map = i; invoke();
        CHECK(maps == i && starts == 1 && terminations == 1 && deallocs == 1 && !lookups);
        CHECK(strstr(logbuf, "mapping failed") && !strstr(logbuf, "snapshot complete"));
    }
    for (unsigned word = 0; word < 2; ++word) {
        begin("all-ones GPIO cfg/io"); reset(); arg("audio_probe", 1);
        ((uint32_t *)((char *)regions[1] + 54*0x1000))[word] = UINT32_MAX; invoke();
        CHECK(strstr(logbuf, "GPIO54 returned all ones") && !strstr(logbuf, "snapshot complete"));
        CHECK(terminations == 1 && deallocs == 1);
    }
    begin("pins default delay"); reset(); arg("audio_probe", 1); complete(20, false);
    begin("silver CPU zero delay"); reset(); midr = 0x516f802d;
    arg("audio_probe", 1); arg("audio_after", 0); complete(0, false);
    begin("maximum delay"); reset(); arg("audio_probe", 1); arg("audio_after", 120); complete(120, false);
    begin("mode2 missing root"); reset(); arg("audio_probe", 2); rootvnode = NULLVP;
    file_refused("unavailable", 0,0,0,0,0);
    begin("mode2 both firmware paths missing"); reset(); arg("audio_probe", 2);
    ram_missing = system_missing = true;
    file_refused("no partition fallback", 2,0,0,0,0);
    begin("mode2 system firmware fallback"); reset(); arg("audio_probe", 2); ram_missing = true;
    complete(20, true);
    begin("mode2 invalid fallback MBN"); reset(); arg("audio_probe", 2); ram_missing = true; fixture[0] = 0;
    file_refused("ELF32 little-endian Hexagon header", 2,1,1,1,1);
    begin("mode2 RAM firmware without system firmware"); reset(); arg("audio_probe", 2); system_missing = true;
    complete(20, true);
    for (unsigned i = 0; i < 3; ++i) {
        begin("mode2 vnode/attribute failure"); reset(); arg("audio_probe", 2);
        not_regular = i == 0; attr_error = i == 1; unsupported = i == 2;
        file_refused("invalid firmware file/size", 1,1,0,0,0);
    }
    const uint64_t bad_sizes[] = {0, 51, HAKIOS_ADSP_SIZE + 1ULL, UINT64_MAX};
    for (unsigned i = 0; i < 4; ++i) {
        begin("mode2 invalid file size"); reset(); arg("audio_probe", 2); file_size = bad_sizes[i];
        file_refused("invalid firmware file/size", 1,1,0,0,0);
    }
    begin("mode2 allocation failure"); reset(); arg("audio_probe", 2); fail_alloc = true;
    file_refused("no firmware buffer", 1,1,1,0,0);
    for (unsigned i = 0; i < 3; ++i) {
        begin("mode2 read error/short read"); reset(); arg("audio_probe", 2);
        read_error = i == 0 ? 5 : 0; residual = i == 1 ? 1 : i == 2 ? -1 : 0;
        file_refused("firmware rejected (file read)", 1,1,1,1,1);
    }
    begin("mode2 malformed MBN"); reset(); arg("audio_probe", 2); fixture[0] = 0;
    file_refused("ELF32 little-endian Hexagon header", 1,1,1,1,1);
    begin("mode2 minimum size truncated table"); reset(); arg("audio_probe", 2); file_size = 52;
    file_refused("program table", 1,1,1,1,1);
    begin("mode2 valid MBN"); reset(); arg("audio_probe", 2); complete(20, true);
    begin("mode2 maximum file size"); reset(); arg("audio_probe", 2); file_size = HAKIOS_ADSP_SIZE;
    complete(20, true);
    for (unsigned i = 0; i < 2; ++i) CHECK(munmap(regions[i], 0x100000) == 0);
    fprintf(stdout, "Audio preflight: %u cases passed; TLMM mprotect(PROT_READ)\n", cases);
}
'''

PARSER_TEST = r'''
/* Use exact-sized allocations so ASan detects even one-byte overreads. Every
 * rejection must leave the caller's output entirely unchanged. */
static struct hakios_adsp_image parse(const uint8_t *data, size_t size, const char *reason) {
    struct hakios_adsp_image out, before;
    memset(&out, 0xa5, sizeof(out)); memcpy(&before, &out, sizeof(out));
    uint8_t *copy = malloc(size ? size : 1); CHECK(copy != NULL);
    memcpy(copy, data, size);
    const char *error = hakios_adsp_image_parse(copy, size, &out);
    if (reason) {
        CHECK(error && !strcmp(error, reason)); CHECK(!memcmp(&out, &before, sizeof(out)));
    } else {
        if (error) fprintf(stderr, "unexpected parser rejection: %s\n", error);
        CHECK(error == NULL);
        CHECK(HAKIOS_ADSP_BASE == 0x8c500000 && HAKIOS_ADSP_SIZE == 26u*1024u*1024u);
        CHECK((uint64_t)HAKIOS_ADSP_BASE + out.image_bytes <= 0x8df00000ULL);
        for (unsigned i = 0; i < out.segments; ++i) {
            CHECK(out.segment[i].address >= HAKIOS_ADSP_BASE);
            CHECK((uint64_t)out.segment[i].address + out.segment[i].memsz <= 0x8df00000ULL);
        }
    }
    free(copy); return out;
}
#define FIELD(i, field) (52 + 32*(i) + (field))
struct mutation { const char *name; unsigned offset; uint32_t value; const char *reason; };
static const struct mutation mutations[] = {
    {"magic", 0, 0, "ELF32 little-endian Hexagon header"},
    {"ELF64", 4, 0x00010102, "ELF32 little-endian Hexagon header"},
    {"big endian", 4, 0x00010201, "ELF32 little-endian Hexagon header"},
    {"wrong machine", 16, 0x00b70002, "ELF32 little-endian Hexagon header"},
    {"wrong version", 20, 2, "ELF32 little-endian Hexagon header"},
    {"wrong entry size", 40, 0x00400034, "ELF32 little-endian Hexagon header"},
    {"wrapped phoff", 28, UINT32_MAX, "program table"},
    {"phoff into header", 28, 0, "program table"},
    {"too few headers", 44, 2, "program table"},
    {"too many headers", 44, 49, "program table"},
    {"huge header count", 44, 65535, "program table"},
    {"metadata not PT_NULL", FIELD(0,0), 1, "metadata header"},
    {"metadata offset", FIELD(0,4), 1, "metadata header"},
    {"metadata shorter than table", FIELD(0,16), 179, "metadata header"},
    {"metadata huge length", FIELD(0,16), UINT32_MAX, "metadata header"},
    {"empty hash", FIELD(1,16), 0, "hash metadata"},
    {"hash overlaps header", FIELD(1,4), 179, "hash metadata"},
    {"hash wrapped offset", FIELD(1,4), UINT32_MAX, "hash metadata"},
    {"hash wrapped length", FIELD(1,16), UINT32_MAX, "hash metadata"},
    {"hash beyond EOF", FIELD(1,4), 1024, "hash metadata"},
    {"duplicate hash", FIELD(3,24), 0x02000000, "hash metadata"},
    {"unsupported PT_NOTE", FIELD(2,0), 4, "unsupported segment"},
    {"empty load memory", FIELD(2,20), 0, "unsupported segment"},
    {"filesz greater than memsz", FIELD(2,16), 33, "segment file range"},
    {"load overlaps header", FIELD(2,4), 179, "segment file range"},
    {"load wrapped file offset", FIELD(2,4), UINT32_MAX, "segment file range"},
    {"load crosses EOF", FIELD(2,4), 1020, "segment file range"},
    {"load below carveout", FIELD(2,12), 0x8c4ffff8, "segment outside ADSP carve-out"},
    {"load starts in WLAN", FIELD(3,12), 0x8df00000, "segment outside ADSP carve-out"},
    {"load unaligned", FIELD(2,12), 0x8c500001, "segment outside ADSP carve-out"},
    {"load wraps physical end", FIELD(2,20), UINT32_MAX, "segment outside ADSP carve-out"},
    {"load huge address", FIELD(2,12), 0xfffffff8, "segment outside ADSP carve-out"},
    {"overlapping load memory", FIELD(3,12), 0x8c500018, "overlapping memory segments"},
    {"overlapping load file", FIELD(3,4), 0x208, "overlapping file segments"},
    {"missing base segment", FIELD(2,12), 0x8c500008, "missing hash or load segments"},
    {"load overlaps hash", FIELD(2,4), 0x118, "segment overlaps hash metadata"},
};
int main(int argc, char **argv) {
    begin("valid synthetic MBN"); make_image();
    struct hakios_adsp_image image = parse(fixture, sizeof(fixture), NULL);
    CHECK(image.header_bytes == 180 && image.hash_offset == 256 && image.hash_bytes == 32);
    CHECK(image.segments == 2 && image.image_bytes == 8192 && image.file_bytes == 24 && image.zero_bytes == 4104);
    CHECK(image.segment[0].offset == 512 && image.segment[0].address == HAKIOS_ADSP_BASE);
    for (unsigned i = 0; i < sizeof(mutations)/sizeof(mutations[0]); ++i) {
        begin(mutations[i].name); make_image(); le32(fixture + mutations[i].offset, mutations[i].value);
        parse(fixture, sizeof(fixture), mutations[i].reason);
    }
    const size_t sizes[] = {0, 51, 52, 179, 527, 775};
    for (unsigned i = 0; i < sizeof(sizes)/sizeof(sizes[0]); ++i) {
        begin("truncated input"); make_image();
        parse(fixture, sizes[i], sizes[i] < 52 ? "file size" : sizes[i] < 180 ? "program table" : "segment file range");
    }
    begin("null input"); memset(&image, 0xa5, sizeof(image));
    struct hakios_adsp_image before; memcpy(&before, &image, sizeof(image));
    CHECK(!strcmp(hakios_adsp_image_parse(NULL, 1024, &image), "file size"));
    CHECK(!memcmp(&image, &before, sizeof(image)));
    begin("null output"); CHECK(!strcmp(hakios_adsp_image_parse(fixture, 1024, NULL), "file size"));
    begin("oversized size_t");
    CHECK(!strcmp(hakios_adsp_image_parse(fixture, SIZE_MAX, &image), "file size"));
    CHECK(!memcmp(&image, &before, sizeof(image)));
    begin("missing hash"); make_image(); ph(1,0,1); ph(1,12,HAKIOS_ADSP_BASE+0x2000);
    ph(1,20,32); ph(1,24,0); parse(fixture,1024,"missing hash or load segments");
    begin("26 MiB exact end, not WLAN"); make_image(); ph(3,12,0x8deffff8); ph(3,20,8);
    image = parse(fixture,1024,NULL); CHECK(image.image_bytes == HAKIOS_ADSP_SIZE);
    begin("one byte into WLAN"); ph(3,20,9); parse(fixture,1024,"segment outside ADSP carve-out");
    begin("full carveout zero-fill"); make_image(); fixture[44] = 3; ph(2,20,HAKIOS_ADSP_SIZE);
    image = parse(fixture,1024,NULL); CHECK(image.image_bytes == HAKIOS_ADSP_SIZE);
    CHECK(image.zero_bytes == HAKIOS_ADSP_SIZE - 16);
    begin("BSS ignores non-file offset"); make_image(); ph(3,16,0); ph(3,4,UINT32_MAX);
    parse(fixture,1024,NULL);
    begin("adjacent memory and file allowed"); make_image(); ph(3,12,HAKIOS_ADSP_BASE+32); ph(3,4,528);
    parse(fixture,1024,NULL);
    begin("hash after load still detects overlap"); make_image(); ph(2,4,0x118);
    uint8_t saved[32]; memcpy(saved,fixture+84,32); memcpy(fixture+84,fixture+116,32); memcpy(fixture+116,saved,32);
    parse(fixture,1024,"segment overlaps hash metadata");
    begin("wrapped load file length"); make_image(); ph(2,16,UINT32_MAX); ph(2,20,UINT32_MAX);
    parse(fixture,1024,"segment file range");
    begin("metadata combined cap exceeded by one"); make_image();
    uint8_t *large = calloc(1,65537); CHECK(large); ph(0,16,65505); ph(1,4,65505);
    memcpy(large,fixture,1024); parse(large,65537,"hash metadata"); free(large);
    begin("metadata combined cap exact"); make_image();
    large = calloc(1,65560); CHECK(large); ph(0,16,65504); ph(1,4,65504);
    ph(2,4,65536); ph(3,4,65552); memcpy(large,fixture,1024);
    image = parse(large,65560,NULL); CHECK(image.header_bytes + image.hash_bytes == 65536); free(large);
    begin("maximum program table count"); make_image(); large = calloc(1,4096); CHECK(large);
    memcpy(large,fixture,1024); large[44] = 48; le32(large+FIELD(0,16),52+48*32);
    le32(large+FIELD(1,4),2048);
    for (unsigned i = 2; i < 48; ++i) {
        uint8_t *p = large+52+32*i; memset(p,0,32);
        le32(p,1); le32(p+4,2080+(i-2)*8); le32(p+12,HAKIOS_ADSP_BASE+(i-2)*8);
        le32(p+16,8); le32(p+20,8);
    }
    image = parse(large,4096,NULL); CHECK(image.segments == 46 && image.file_bytes == 46*8); free(large);
    if (argc == 2) {
        begin("local adsp.mbn structure only");
        FILE *f = fopen(argv[1], "rb"); CHECK(f != NULL);
        struct stat st; CHECK(fstat(fileno(f), &st) == 0 && S_ISREG(st.st_mode));
        CHECK(st.st_size >= 52 && st.st_size <= HAKIOS_ADSP_SIZE);
        size_t size = (size_t)st.st_size; uint8_t *data = malloc(size); CHECK(data);
        CHECK(fread(data,1,size,f) == size && !ferror(f)); CHECK(fclose(f) == 0);
        image = parse(data,size,NULL); free(data);
        fprintf(stdout, "Local MBN: %zu bytes, %u segments, image=%#x, metadata=%u+%u; structure ONLY, NOT authenticated\n",
                size,image.segments,image.image_bytes,image.header_bytes,image.hash_bytes);
    }
    fprintf(stdout, "ADSP image parser: %u cases passed\n", cases);
}
'''

COMMON_STUB = r'''
static uint32_t last_step, pause_ms, listen_seconds, new_from, probe_level;
static uint32_t level, seconds, below, guard_as, gain;
static uint32_t mic_secs, smic_input, adc_on, main_timing, test_bits, tap;
static bool keep, quiet, running, broken;
static vm_offset_t tlmm;
#define HAKIOS_SOC_BASE 0x01000000
#define HAKIOS_GUARD_MAX_GAIN 100
#define STEPS 20
static vm_offset_t pe_arm_get_soc_base_phys(void) { ++effects; return HAKIOS_SOC_BASE; }
static void run_steps(void) { ++effects; }
static void loader_return(void) { ++effects; }
static bool option(const char *name) { (void)name; ++effects; return false; }
#define tell capture_printf
#define say capture_printf
static void whole_thread(void *p, wait_result_t r) { (void)p; (void)r; ++effects; }
static void probe_thread(void *p, wait_result_t r) { (void)p; (void)r; ++effects; }
static void sound_thread(void *p, wait_result_t r) { (void)p; (void)r; ++effects; }
static void mic_thread(void *p, wait_result_t r) { (void)p; (void)r; ++effects; }
static void hakios_guard_configure(bool on, unsigned g) { (void)on; (void)g; ++effects; }
/* Link the entire speaker_prepare body, not just its newly added guard. Any
 * fall-through is counted; acf_profiles returns false to stop a host probe. */
struct amplifier { unsigned address, count; const char *where; uint16_t profile[1][2]; bool prepared; };
static struct amplifier amplifiers[2];
vm_offset_t ml_io_map(vm_offset_t pa, vm_size_t size) { (void)pa; (void)size; ++maps; return 1; }
static void show_pins(void) { ++effects; }
static bool acf_profiles(const uint8_t *acf, uint64_t size) { (void)acf; (void)size; ++effects; return false; }
static bool get(struct amplifier *a, uint8_t r, uint16_t *v) { (void)a; (void)r; (void)v; ++effects; return false; }
static bool put(struct amplifier *a, uint8_t r, uint16_t v) { (void)a; (void)r; (void)v; ++effects; return false; }
static void power_down_now(const char *why) { (void)why; ++effects; }
static const char *amplifier_name(uint16_t id) { (void)id; ++effects; return "mock"; }
static bool register_write(unsigned a, uint8_t r, uint16_t v) { (void)a; (void)r; (void)v; ++effects; return false; }
static void wait_ms(unsigned ms) { (void)ms; ++effects; }
static bool set_volume(struct amplifier *a, uint16_t v) { (void)a; (void)v; ++effects; return false; }
static void reset(void) {
    reset_base(); last_step = pause_ms = listen_seconds = new_from = probe_level = 0;
    level = seconds = below = guard_as = gain = mic_secs = smic_input = adc_on = main_timing = test_bits = tap = 0;
    keep = quiet = running = broken = false; tlmm = 0;
}
'''

COMMON_TEST = r'''
int main(void) {
    struct entry { const char *arg; void (*fn)(void); } entries[] = {
        {"adsp",hakios_adsp_init}, {"adsp_step",hakios_adsp_init},
        {"speaker_probe",hakios_speaker_init}, {"sound",hakios_sound_dsp_up}, {"mic",hakios_mic_dsp_up}
    };
    /* Both CPU clusters, CPU-only and framebuffer-only identity must refuse.
     * Common guards deliberately use OR; the preflight uses stricter AND. */
    for (unsigned platform = 0; platform < 4; ++platform) {
        for (unsigned i = 0; i < sizeof(entries)/sizeof(entries[0]); ++i) {
            begin(entries[i].arg); reset(); arg(entries[i].arg,1);
            if (platform == 1) midr = 0x516f802d;
            if (platform == 2) PE_state.video.v_baseAddr = 0xe1000000;
            if (platform == 3) midr = 0x410fd410;
            CHECK(hakios_audio_is_sdm845()); entries[i].fn();
            CHECK(!starts && !maps && !effects && !deallocs && !running);
            CHECK(strstr(logbuf,"refused on SDM845"));
        }
        begin("direct speaker prepare guard"); reset();
        if (platform == 1) midr = 0x516f802d;
        if (platform == 2) PE_state.video.v_baseAddr = 0xe1000000;
        if (platform == 3) midr = 0x410fd410;
        CHECK(!hakios_speaker_prepare(NULL,UINT64_MAX));
        CHECK(!maps && !effects && !starts && !loglen);
    }
    for (unsigned zero = 0; zero < 2; ++zero) {
        for (unsigned i = 0; i < sizeof(entries)/sizeof(entries[0]); ++i) {
            begin(zero ? "zero common bootarg" : "absent common bootarg"); reset();
            if (zero) arg(entries[i].arg,0);
            entries[i].fn(); CHECK(!starts && !maps && !effects && !loglen && !running);
        }
    }
    /* Positive controls prove the full functions were extracted and linked,
     * and that mocks do not make every platform appear rejected. */
    for (unsigned i = 0; i < sizeof(entries)/sizeof(entries[0]); ++i) {
        begin("Redwood positive control"); reset(); midr = 0x410fd410; PE_state.video.v_baseAddr = 0xe1000000;
        CHECK(!hakios_audio_is_sdm845()); arg(entries[i].arg,1); entries[i].fn();
        CHECK(!strstr(logbuf,"refused on SDM845"));
        if (i == 1) CHECK(effects > 0 && !starts); else CHECK(starts == 1 && deallocs == 1);
    }
    begin("Redwood prepare positive control"); reset(); midr = 0x410fd410; PE_state.video.v_baseAddr = 0xe1000000;
    CHECK(!hakios_speaker_prepare(NULL,0)); CHECK(maps == 1 && effects == 2);
    fprintf(stdout,"Common Redwood guards: %u cases passed (complete C functions)\n",cases);
}
'''


def function(source, name):
    """Extract an entire top-level function, balancing braces outside comments/strings."""
    match = re.search(r'^(?:static )?(?:inline )?(?:void|bool)\s*\n' + re.escape(name)
                      + r'\([^;]*?\)\s*\{', source, re.M)
    if not match:
        raise ValueError(f'Cannot find complete function {name}')
    tokens = re.compile(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[{}]', re.S)
    depth = 1
    for token in tokens.finditer(source, match.end()):
        if token.group() == '{':
            depth += 1
        elif token.group() == '}':
            depth -= 1
            if depth == 0:
                return source[match.start():token.end()] + '\n'
    raise ValueError(f'Unbalanced function {name}')


def common_source():
    speaker = (AUDIO / 'hakios.speaker.c').read_text(encoding='utf-8')
    # Keep actual register constants; do not duplicate their values in mocks.
    defines = '\n'.join(line for line in speaker.splitlines() if re.match(
        r'#define (?:TLMM_|AW_|SYSCTRL_|I2SCTRL3_|DBGCTRL_|SYSINTM_|VOLUME_)', line))
    functions = []
    for file, names in (
        ('hakios.audio.c', ('hakios_audio_is_sdm845',)),
        ('hakios.adsp.c', ('hakios_adsp_init',)),
        ('hakios.speaker.c', ('hakios_speaker_init', 'hakios_speaker_prepare')),
        ('hakios.sound.c', ('hakios_sound_dsp_up',)),
        ('hakios.mic.c', ('hakios_mic_dsp_up',)),
    ):
        source = (AUDIO / file).read_text(encoding='utf-8')
        functions.extend(function(source, name) for name in names)
    return BASE + COMMON_STUB + defines + '\n' + '\n'.join(functions) + COMMON_TEST


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--firmware', type=Path, help='local MBN to parse, never authenticate or execute')
    opts = parser.parse_args()
    firmware = opts.firmware if opts.firmware is not None else ROOT / 'fw-audio/adsp.mbn'
    if not firmware.is_file():
        if opts.firmware is not None:
            parser.error(f'not a local regular file: {firmware}')
        print('SKIP: local fw-audio/adsp.mbn not present; synthetic parser tests still run', flush=True)
        firmware_args = []
    else:
        firmware_args = [str(firmware.resolve())]
    with tempfile.TemporaryDirectory(prefix='audio-sdm845-test-') as temp:
        tmp = Path(temp)
        for name in ('kern/clock.h', 'kern/kalloc.h', 'kern/thread.h', 'libkern/libkern.h',
                     'mach/mach_types.h', 'machine/machine_routines.h', 'pexpert/pexpert.h',
                     'sys/systm.h', 'sys/vnode.h', 'sys/vnode_internal.h', 'sys/hakios.audio.h'):
            header = tmp / name
            header.parent.mkdir(parents=True, exist_ok=True)
            header.write_text('', encoding='utf-8')
        (tmp / 'sys/hakios.adsp_image.h').write_text(IMAGE.read_text(encoding='utf-8'), encoding='utf-8')
        variants = [
            ('preflight', BASE + FIXTURE + 'void hakios_audio_sdm845_init(void);\n' + PREFLIGHT_STUB
             + function((AUDIO / 'hakios.audio.c').read_text(encoding='utf-8'), 'hakios_audio_probe_options')
             + DRIVER.read_text(encoding='utf-8') + PREFLIGHT_TEST, []),
            ('image', BASE + FIXTURE + PARSER_TEST, firmware_args),
            ('common', common_source(), []),
        ]
        env = dict(os.environ, ASAN_OPTIONS='detect_leaks=1:halt_on_error=1',
                   UBSAN_OPTIONS='halt_on_error=1:print_stacktrace=1')
        for name, code, argv in variants:
            source, exe = tmp / (name + '.c'), tmp / name
            source.write_text(code, encoding='utf-8')
            subprocess.run([os.environ.get('CC', 'clang'), '-std=gnu11', '-g', '-O1',
                            '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-Wno-unused-variable',
                            '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                            '-fno-omit-frame-pointer', '-I', str(tmp), str(source), '-o', str(exe)], check=True)
            subprocess.run([str(exe), *argv], check=True, env=env)


if __name__ == '__main__':
    run()
