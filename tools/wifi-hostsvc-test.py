#!/usr/bin/env python3
"""CPU-only regression tests for fajita SMEM, GLINK and host storage services.

Run in Linux/WSL with Python 3 and clang or gcc. Production sources are read only;
all generated C, stub headers and ASan/UBSan executables live in a temporary
folder. No device access, loader execution, or firmware execution is performed.
SMEM functions are extracted verbatim; complete real GLINK and hostsvc sources
are compiled against the actual QRTR interface and mocked host callbacks.
"""
from pathlib import Path
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
WIFI = ROOT / "devices/fajita/drivers/wifi"


def extract_function(source, name):
    # Mask comments/literals without changing offsets, then balance real braces.
    masked = re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
                    lambda m: " " * len(m.group()), source, flags=re.S)
    match = re.search(r'\b' + re.escape(name) + r'\s*\([^;{}]*\)\s*\{', masked)
    if not match:
        raise RuntimeError(f"Cannot locate real function {name}")
    start = source.rfind("\nstatic ", 0, match.start()) + 1
    if not source[start:].startswith("static "):
        raise RuntimeError(f"Cannot locate declaration of {name}")
    brace = masked.index("{", match.start())
    depth = 1
    end = brace + 1
    while depth:
        if masked[end] == "{":
            depth += 1
        elif masked[end] == "}":
            depth -= 1
        end += 1
    line = source[:start].count("\n") + 1
    return f'#line {line} "hakios.wcn3990.c"\n' + source[start:end] + "\n"


COMMON = r'''
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>
#include <stdarg.h>
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #x); abort(); } } while (0)
#define PASS(s) do { puts("PASS " s); } while (0)
'''

SMEM_PRE = r'''
typedef uintptr_t vm_offset_t;
#define VM_WIMG_WCOMB 0
static _Alignas(16) uint8_t area[SMEM_SIZE];
static unsigned maps, writes;
static bool map_failure;
static vm_offset_t ml_io_map_unmappable(uint64_t pa, uint32_t size, int mode)
{
    (void)pa; (void)mode; CHECK(size == SMEM_SIZE); maps++;
    return map_failure ? 0 : (vm_offset_t)area;
}
static void say(const char *fmt, ...) { (void)fmt; }
static void wr(vm_offset_t address, uint32_t value)
{
    CHECK(address >= (vm_offset_t)area);
    CHECK(address - (vm_offset_t)area <= SMEM_SIZE - sizeof(value));
    CHECK(!(address & 3)); writes++; memcpy((void *)address, &value, sizeof(value));
}
static const volatile uint8_t *smem;
'''

SMEM_TEST = r'''
#define BASE 64u
static struct smem_partition fixture(bool cached)
{
    memset(area, 0, sizeof(area)); smem = area;
    struct smem_partition h = { .magic = {'$','P','R','T'}, .size = 256,
        .free_uncached = cached ? 32 : 64, .free_cached = cached ? 160 : 256 };
    struct smem_entry e = { .canary = SMEM_CANARY, .item = 479,
        .size = cached ? 32 : 16, .padding_data = cached ? 8 : 0,
        .padding_header = cached ? 48 : 0 };
    memcpy(area + BASE, &h, sizeof(h));
    memcpy(area + BASE + (cached ? 192 : 32), &e, sizeof(e));
    return h;
}
static void put_header(struct smem_partition h) { memcpy(area + BASE, &h, sizeof(h)); }
static struct smem_entry entry(bool cached)
{
    struct smem_entry e; memcpy(&e, area + BASE + (cached ? 192 : 32), sizeof(e)); return e;
}
static void put_entry(bool cached, struct smem_entry e)
{ memcpy(area + BASE + (cached ? 192 : 32), &e, sizeof(e)); }
int main(void)
{
    uint8_t b[8] = {0}; uint32_t value = 0; struct smem_item out[2];
    smem = NULL; maps = 0;
    CHECK(!smem_peek(UINT64_MAX, b, 2));
    CHECK(!smem_peek(SMEM_SIZE + 1u, b, 0));
    CHECK(!smem_peek(SMEM_SIZE - 1u, b, 2)); CHECK(maps == 0);
    PASS("smem peek rejects overflow and past-end before mapping");
    map_failure = true; CHECK(!smem_peek(0, b, 1)); CHECK(smem == NULL);
    map_failure = false; PASS("smem peek mapping failure");
    area[SMEM_SIZE - 1] = 0xab;
    CHECK(smem_peek(SMEM_SIZE - 1, b, 1) && b[0] == 0xab);
    CHECK(smem_peek(SMEM_SIZE, b, 0)); PASS("smem peek exact end");
    writes = 0; smem = NULL; smem_poke(0, 1); CHECK(writes == 0); smem = area;
    smem_poke(1, 1); smem_poke(SMEM_SIZE, 1); smem_poke(UINT32_MAX, 1);
    smem_poke(SMEM_SIZE - 2, 1); CHECK(writes == 0);
    PASS("smem poke rejects null unaligned and out-of-range addresses");
    smem_poke(SMEM_SIZE - 4, 0x12345678); memcpy(&value, area + SMEM_SIZE - 4, 4);
    CHECK(writes == 1 && value == 0x12345678); smem_poke(0, 0xabcdef01);
    CHECK(writes == 2); PASS("smem poke aligned first and last words");

    struct smem_partition h = fixture(false); struct smem_entry e;
    CHECK(smem_items(BASE, 0, out, 2) == 1);
    CHECK(out[0].offset == BASE + 48 && out[0].size == 16);
    CHECK(smem_items(BASE, 0, NULL, 0) == 1);
    PASS("smem uncached valid entry and zero output capacity");
    h.free_uncached = 68; put_header(h); e = entry(false); e.padding_header = 4; e.padding_data = 4; put_entry(false, e);
    CHECK(smem_items(BASE, 0, out, 2) == 1 && out[0].size == 12 && out[0].offset == BASE + 52);
    PASS("smem uncached valid header and data padding");
    fixture(false); e = entry(false); e.padding_data = 17; put_entry(false, e);
    CHECK(smem_items(BASE, 0, out, 2) == 0); PASS("smem uncached padding underflow");
    fixture(false); e = entry(false); e.padding_header = UINT16_MAX; put_entry(false, e);
    CHECK(smem_items(BASE, 0, out, 2) == 0); PASS("smem uncached header padding beyond allocation");
    fixture(false); e = entry(false); e.size = UINT32_MAX; put_entry(false, e);
    CHECK(smem_items(BASE, 0, out, 2) == 0); PASS("smem uncached size arithmetic overflow");
    h = fixture(false); h.free_uncached = 63; put_header(h);
    CHECK(smem_items(BASE, 0, out, 2) == 0); PASS("smem uncached one-byte past allocation");
    h = fixture(false); h.size = SMEM_SIZE - BASE + 1; put_header(h);
    CHECK(smem_items(BASE, 0, out, 2) == 0); PASS("smem partition exceeds mapping");
    CHECK(smem_items(UINT32_MAX, 0, out, 2) == 0);
    CHECK(smem_items(SMEM_SIZE - 16, 0, out, 2) == 0);
    PASS("smem partition header outside mapping");
    h = fixture(false); h.magic[0] = '!'; put_header(h);
    CHECK(smem_items(BASE, 0, out, 2) == 0);
    h = fixture(false); h.free_cached = 63; put_header(h);
    CHECK(smem_items(BASE, 0, out, 2) == 0);
    h = fixture(false); h.free_cached = 257; put_header(h);
    CHECK(smem_items(BASE, 0, out, 2) == 0);
    h = fixture(false); h.free_uncached = 31; put_header(h);
    CHECK(smem_items(BASE, 0, out, 2) == 0);
    h = fixture(false); h.size = 16; put_header(h);
    CHECK(smem_items(BASE, 0, out, 2) == 0);
    PASS("smem invalid partition magic size and marks");
    h = fixture(false); h.free_uncached = 80; put_header(h);
    CHECK(smem_items(BASE, 0, out, 2) == 0);
    PASS("smem malformed second entry invalidates whole enumeration");

    fixture(true); CHECK(smem_items(BASE, 64, out, 2) == 1);
    CHECK(out[0].offset == BASE + 160 && out[0].size == 24);
    PASS("smem cached exact lower bound and maximum header padding");
    e = entry(true); e.padding_data = 33; put_entry(true, e);
    CHECK(smem_items(BASE, 64, out, 2) == 0); PASS("smem cached padding underflow");
    fixture(true); e = entry(true); e.padding_header = 49; put_entry(true, e);
    CHECK(smem_items(BASE, 64, out, 2) == 0); PASS("smem cached header padding beyond cacheline");
    fixture(true); e = entry(true); e.size = 33; put_entry(true, e);
    CHECK(smem_items(BASE, 64, out, 2) == 0); PASS("smem cached data crosses free boundary");
    fixture(true); CHECK(smem_items(BASE, 0x80000000u, out, 2) == 0);
    PASS("smem cacheline exceeds partition");
    return 0;
}
'''

GLINK_TEST = r'''
#define MI8_GLINK_HOST_TEST 1
#include "hakios.sdm845_glink.c"
struct mock {
    uint32_t base[3], size[3];
    uint8_t bytes[4096];
    unsigned writes, reads, rings;
};
static bool item(void *ctx, uint32_t id, uint32_t *at, uint32_t *n)
{
    struct mock *m = ctx; CHECK(id >= 478 && id <= 480);
    *at = m->base[id - 478]; *n = m->size[id - 478]; return true;
}
static void read_smem(void *ctx, uint32_t at, void *dst, uint32_t n)
{
    struct mock *m = ctx; CHECK(at <= sizeof(m->bytes) && n <= sizeof(m->bytes) - at);
    memcpy(dst, m->bytes + at, n); m->reads++;
}
static void write_smem(void *ctx, uint32_t at, uint32_t value)
{
    struct mock *m = ctx; CHECK(!(at & 3) && at <= sizeof(m->bytes) - 4);
    memcpy(m->bytes + at, &value, 4); m->writes++;
}
static void ring_smem(void *ctx) { ((struct mock *)ctx)->rings++; }
static void sleep_smem(void *ctx, uint32_t us) { (void)ctx; (void)us; }
static uint64_t clock_smem(void *ctx) { (void)ctx; return 0; }
static struct mock fixture(void)
{
    struct mock m = { .base = {0, 64, 128}, .size = {32, 64, 64} }; return m;
}
static void check_start(struct mock m, bool valid)
{
    struct mi8_glink_cfg cfg = { .name = "test", .smem_size = sizeof(m.bytes),
        .smem_item = item, .smem_read = read_smem, .smem_write32 = write_smem,
        .ring = ring_smem, .sleep_us = sleep_smem, .now_us = clock_smem, .ctx = &m };
    struct mi8_glink *g = mi8_glink_create(&cfg); CHECK(g);
    int rc = mi8_glink_start(g);
    if (valid) { CHECK(rc == 0 && m.writes > 0 && m.rings > 0); }
    else { CHECK(rc != 0 && m.writes == 0 && m.reads == 0 && m.rings == 0); }
    mi8_glink_destroy(g);
    if (!valid) CHECK(m.writes == 0 && m.rings == 0);
}
int main(void)
{
    struct mock m = fixture(); check_start(m, true); PASS("glink valid descriptor and FIFOs");
    m = fixture(); m.base[0] = 4096 - 32; check_start(m, true);
    m = fixture(); m.base[1] = 4096 - 64; check_start(m, true);
    m = fixture(); m.base[2] = 4096 - 64; check_start(m, true);
    PASS("glink exact-end descriptor TX and RX");
    m = fixture(); m.base[0] = 4096 - 28; check_start(m, false);
    PASS("glink descriptor crosses SMEM end before any write");
    m = fixture(); m.base[1] = 4096 - 56; check_start(m, false);
    PASS("glink TX crosses SMEM end before any write");
    m = fixture(); m.base[2] = 4096 - 56; check_start(m, false);
    PASS("glink RX crosses SMEM end before any write");
    for (unsigned i = 0; i < 3; i++) {
        m = fixture(); m.base[i] = 4096 + 64; check_start(m, false);
    }
    PASS("glink all region bases outside mapping");
    for (unsigned i = 0; i < 3; i++) {
        m = fixture(); m.base[i] = 0xfffffff8u; check_start(m, false);
    }
    PASS("glink all region end arithmetic overflows");
    m = fixture(); m.base[1] = 16; check_start(m, false);
    m = fixture(); m.base[2] = 64; check_start(m, false);
    PASS("glink descriptor and FIFO overlap");
    for (unsigned i = 0; i < 3; i++) {
        m = fixture(); m.base[i]++; check_start(m, false);
    }
    m = fixture(); m.size[0] = 24; check_start(m, false);
    m = fixture(); m.size[1] = 56; check_start(m, false);
    m = fixture(); m.size[2] = 65; check_start(m, false);
    PASS("glink alignment and invalid lengths");
    struct mi8_glink_cfg cfg = { .name = "test", .smem_size = 31,
        .smem_item = item, .smem_read = read_smem, .smem_write32 = write_smem,
        .ring = ring_smem, .sleep_us = sleep_smem, .now_us = clock_smem, .ctx = &m };
    CHECK(mi8_glink_create(&cfg) == NULL); PASS("glink create rejects undersized SMEM window");
    return 0;
}
'''

HOSTSVC_TEST = r'''
#define MI8_ALLOC(n) calloc(1, (n))
#define MI8_FREE(p, n) free(p)
#include "hakios.sdm845_hostsvc.h"
struct hakios_qrtr_port { hakios_qrtr_receive_t receive; void *ctx; bool closed; };
#include "hakios.sdm845_hostsvc.c"
static struct hakios_qrtr_port ports[3];
static unsigned opened, closed, sends, part_reads, part_sizes, file_reads, file_sizes;
static uint8_t backing[4][1024], original[sizeof(backing)], shared[2048];
static uint8_t reply[8192], request[8192];
static size_t reply_len;
static unsigned req_len, transaction;
#define PHYS 0x10000000u
static struct hakios_qrtr_port *mock_open(hakios_qrtr_receive_t cb, hakios_qrtr_server_t server, void *ctx)
{
    (void)server; CHECK(opened < 3); struct hakios_qrtr_port *p = &ports[opened++];
    p->receive = cb; p->ctx = ctx; return p;
}
static int mock_send(struct hakios_qrtr_port *p, uint32_t node, uint32_t port, const void *data, size_t n)
{
    (void)p; (void)node; (void)port; CHECK(n <= sizeof(reply));
    memcpy(reply, data, n); reply_len = n; sends++; return 0;
}
static void mock_close(struct hakios_qrtr_port *p) { CHECK(!p->closed); p->closed = true; closed++; }
static int mock_publish(void *ctx, struct hakios_qrtr_port *p, uint32_t s, uint32_t v, uint32_t i)
{ (void)ctx; (void)p; (void)s; (void)v; (void)i; return 0; }
static unsigned part_index(const char *name)
{
    const char *names[] = {"modemst1", "modemst2", "fsg", "fsc"};
    for (unsigned i = 0; i < 4; i++) if (!strcmp(name, names[i])) return i;
    CHECK(false); return 0;
}
static int mock_part_size(void *ctx, const char *name, uint64_t *size)
{ (void)ctx; part_index(name); part_sizes++; *size = 1024; return 0; }
static int mock_part_read(void *ctx, const char *name, uint64_t off, void *dst, uint64_t n)
{
    (void)ctx; unsigned i = part_index(name);
    CHECK(off <= 1024 && n <= 1024 - off); part_reads++;
    memcpy(dst, backing[i] + off, (size_t)n); return 0;
}
static int mock_file_size(void *ctx, const char *name, uint64_t *size)
{ (void)ctx; CHECK(!strcmp(name, "image/test.bin")); file_sizes++; *size = 1024; return 0; }
static int mock_file_read(void *ctx, const char *name, uint64_t off, void *dst, uint64_t n)
{
    (void)ctx; CHECK(!strcmp(name, "image/test.bin")); CHECK(off <= 1024 && n <= 1024 - off);
    file_reads++; memset(dst, 0x6a, (size_t)n); return 0;
}
static void mock_log(void *ctx, const char *fmt, ...) { (void)ctx; (void)fmt; }
static void unchanged(void) { CHECK(!memcmp(backing, original, sizeof(backing))); }
static void qstart(unsigned msg)
{
    memset(request, 0, sizeof(request)); req_len = 7;
    setle(request + 1, ++transaction, 2); setle(request + 3, msg, 2);
}
static void qt(unsigned tag, const void *data, unsigned n)
{
    CHECK(req_len + n + 3 <= sizeof(request)); request[req_len++] = (uint8_t)tag;
    setle(request + req_len, n, 2); req_len += 2; memcpy(request + req_len, data, n); req_len += n;
}
static void qnum(unsigned tag, uint64_t value, unsigned n)
{ uint8_t b[8]; CHECK(n <= 8); setle(b, value, n); qt(tag, b, n); }
static unsigned submit_qmi(void)
{
    setle(request + 5, req_len - 7, 2); unsigned before = sends;
    ports[0].receive(ports[0].ctx, 3, 17, request, req_len);
    CHECK(sends == before + 1 && reply_len >= 14 && reply[0] == 2);
    unchanged(); return (unsigned)getle(reply + 12, 2);
}
static uint32_t open_part(const char *path)
{
    qstart(R_OPEN); qt(1, path, (unsigned)strlen(path)); CHECK(submit_qmi() == Q_NONE);
    CHECK(reply_len == 21 && reply[14] == 0x10); return (uint32_t)getle(reply + 17, 4);
}
static void vector(uint8_t *p, uint32_t sector, uint32_t phys, uint32_t sectors)
{ setle(p, sector, 4); setle(p + 4, phys, 4); setle(p + 8, sectors, 4); }
static unsigned rw(uint32_t id, unsigned direction, const uint8_t *v, unsigned n)
{
    qstart(R_RW); qnum(1, id, 4); qnum(2, direction, 1); qt(3, v, n); return submit_qmi();
}
static void tftp_open_request(unsigned op, const char *name)
{
    setbe16(request, op); req_len = 2;
    size_t n = strlen(name) + 1; memcpy(request + req_len, name, n); req_len += (unsigned)n;
    memcpy(request + req_len, "octet", 6); req_len += 6;
    ports[1].receive(ports[1].ctx, 3, 99, request, req_len); unchanged();
}
static void tftp_data(unsigned block, unsigned n)
{
    CHECK(n <= 513); setbe16(request, 3); setbe16(request + 2, block); memset(request + 4, 0xe7, n);
    ports[1].receive(ports[1].ctx, 3, 99, request, 4 + n); unchanged();
}
int main(void)
{
    for (unsigned i = 0; i < 4; i++) for (unsigned j = 0; j < 1024; j++) backing[i][j] = (uint8_t)(i * 31 + j);
    memcpy(original, backing, sizeof(backing));
    static const struct hakios_qrtr_ops ops = { .open = mock_open, .send = mock_send, .close = mock_close };
    struct mi8_hostsvc_cfg cfg = { .qrtr = &ops, .publish = mock_publish,
        .part_size = mock_part_size, .part_read = mock_part_read, .file_size = mock_file_size,
        .file_read = mock_file_read, .rmtfs_virt = shared, .rmtfs_phys = PHYS,
        .rmtfs_size = sizeof(shared), .log = mock_log };
    struct mi8_hostsvc *h = mi8_hostsvc_create(&cfg); CHECK(h && mi8_hostsvc_start(h) == 0);
    qstart(R_OPEN); const char *bad = "/boot/userdata"; qt(1, bad, (unsigned)strlen(bad));
    CHECK(submit_qmi() == Q_INVAL && part_reads == 0 && part_sizes == 0);
    PASS("rmtfs unknown partition rejected without backing read");
    uint32_t ids[6];
    for (unsigned i = 0; i < 6; i++) ids[i] = open_part(part_paths[i]);
    CHECK(part_reads == 4 && part_sizes == 4);
    for (unsigned i = 0; i < 4; i++) CHECK(!memcmp(h->partitions[i].data, backing[i], 1024));
    for (unsigned i = 4; i < 6; i++) {
        CHECK(h->partitions[i].size == 0x100000);
        for (unsigned j = 0; j < h->partitions[i].size; j++) CHECK(h->partitions[i].data[j] == 0);
    }
    PASS("rmtfs four read-only backing names and two zero RAM partitions");
    uint8_t vectors[25] = {1}, saved[1024];
    memset(shared, 0xa5, 512); vector(vectors + 1, 1, PHYS, 1);
    CHECK(rw(ids[0], 0, vectors, 13) == Q_NONE);
    CHECK(!memcmp(h->partitions[0].data, backing[0], 512));
    CHECK(!memcmp(h->partitions[0].data + 512, shared, 512));
    PASS("rmtfs WRITE updates only RAM shadow");
    memset(shared, 0, 512); CHECK(rw(ids[0], 1, vectors, 13) == Q_NONE);
    for (unsigned i = 0; i < 512; i++) CHECK(shared[i] == 0xa5);
    PASS("rmtfs READ observes RAM shadow instead of unchanged backing");
    memcpy(saved, h->partitions[0].data, sizeof(saved)); memset(shared, 0xb6, 512);
    vectors[0] = 2; vector(vectors + 1, 0, PHYS, 1); vector(vectors + 13, 2, PHYS, 1);
    CHECK(rw(ids[0], 0, vectors, sizeof(vectors)) == Q_INVAL);
    CHECK(!memcmp(saved, h->partitions[0].data, sizeof(saved)));
    PASS("rmtfs invalid last vector prevents partial batch write");
    const uint32_t invalid[][3] = {
        {0, PHYS - 1, 1}, {0, PHYS + sizeof(shared) - 256, 1},
        {0, PHYS + sizeof(shared), 1}, {UINT32_MAX, PHYS, 1}, {0, PHYS, UINT32_MAX}
    };
    vectors[0] = 1;
    for (unsigned i = 0; i < sizeof(invalid) / sizeof(invalid[0]); i++) {
        vector(vectors + 1, invalid[i][0], invalid[i][1], invalid[i][2]);
        CHECK(rw(ids[0], 0, vectors, 13) == Q_INVAL);
        CHECK(!memcmp(saved, h->partitions[0].data, sizeof(saved)));
    }
    PASS("rmtfs shared and shadow bounds reject overflow without mutation");
    vector(vectors + 1, 0, PHYS, 1);
    CHECK(rw(ids[0], 2, vectors, 13) == Q_INVAL);
    CHECK(rw(ids[0], 0, vectors, 12) == Q_INVAL);
    qstart(R_ALLOC); qnum(1, 0, 4); qnum(2, sizeof(shared) + 1, 4); CHECK(submit_qmi() == Q_INVAL);
    qstart(R_ALLOC); qnum(1, 0, 4); qnum(2, sizeof(shared), 4); CHECK(submit_qmi() == Q_NONE);
    CHECK(getle(reply + 17, 8) == PHYS);
    PASS("rmtfs direction vector length and allocation size validation");
    qstart(R_SYNC); qnum(1, ids[0], 4); CHECK(submit_qmi() == Q_NONE);
    CHECK(!memcmp(saved, h->partitions[0].data, sizeof(saved)) && part_reads == 4);
    PASS("rmtfs SYNC acknowledges without backing persistence");
    qstart(R_CLOSE); qnum(1, ids[0], 4); CHECK(submit_qmi() == Q_NONE);
    CHECK(rw(ids[0], 0, vectors, 13) == Q_BAD_HANDLE);
    ids[0] = open_part(part_paths[0]); CHECK(part_reads == 4);
    CHECK(!memcmp(saved, h->partitions[0].data, sizeof(saved)));
    PASS("rmtfs CLOSE and reopen retain only RAM shadow");
    qstart(0xffff); CHECK(submit_qmi() == Q_UNSUPPORTED);
    PASS("rmtfs unknown message rejected");

    tftp_open_request(2, "image/test.bin"); CHECK(reply_len == 4 && getbe16(reply) == 4 && getbe16(reply + 2) == 0);
    CHECK(file_reads == 0 && file_sizes == 0); PASS("tftp WRQ ACK without file open or read");
    tftp_data(1, 513); CHECK(getbe16(reply) == 5 && getbe16(reply + 2) == 4);
    CHECK(h->sessions[0].dropped == 0); PASS("tftp oversized DATA rejected");
    tftp_data(1, 512); CHECK(reply_len == 4 && getbe16(reply) == 4 && getbe16(reply + 2) == 1);
    CHECK(h->sessions[0].dropped == 512 && !h->sessions[0].done);
    tftp_data(1, 512); CHECK(h->sessions[0].dropped == 512);
    tftp_data(2, 3); CHECK(getbe16(reply) == 4 && getbe16(reply + 2) == 2);
    CHECK(h->sessions[0].dropped == 515 && h->sessions[0].done);
    CHECK(file_reads == 0 && file_sizes == 0 && !memcmp(saved, h->partitions[0].data, sizeof(saved)));
    PASS("tftp DATA ACK and discard including duplicate and terminal block");
    tftp_open_request(2, "../modemst1"); CHECK(getbe16(reply) == 5 && file_reads == 0 && file_sizes == 0);
    PASS("tftp traversal path rejected");
    tftp_open_request(1, "image/test.bin"); CHECK(getbe16(reply) == 3 && reply_len == 516);
    CHECK(file_sizes == 1 && file_reads == 1);
    for (unsigned i = 4; i < reply_len; i++) CHECK(reply[i] == 0x6a);
    PASS("tftp RRQ uses only read callbacks");
    mi8_hostsvc_stop(h); CHECK(closed == 3);
    for (unsigned i = 0; i < 6; i++) CHECK(h->partitions[i].data == NULL);
    unchanged(); mi8_hostsvc_destroy(h); unchanged();
    PASS("hostsvc stop and destroy free RAM without persistence");
    return 0;
}
'''


def main():
    if sys.platform != "linux":
        raise SystemExit("Run this CPU-only test under Linux/WSL, not on a phone.")
    compiler = shutil.which("clang") or shutil.which("gcc")
    if not compiler:
        raise SystemExit("A Linux clang or gcc with ASan/UBSan is required.")
    paths = [WIFI / name for name in (
        "hakios.wcn3990.c", "hakios.sdm845_glink.c", "hakios.sdm845_glink.h",
        "hakios.sdm845_hostsvc.c", "hakios.sdm845_hostsvc.h")]
    paths.append(ROOT / "xnu/files/bsd/sys/hakios.qrtr.h")
    originals = {path: path.read_bytes() for path in paths}
    source = originals[paths[0]].decode("utf-8")
    constants = []
    for name in ("SMEM_PHYS", "SMEM_SIZE", "SMEM_CANARY"):
        match = re.search(r'^#define\s+' + name + r'\s+[^\n]+', source, re.M)
        if not match:
            raise RuntimeError(f"Missing production constant {name}")
        constants.append(match.group())
    structs = []
    for name in ("smem_partition", "smem_entry", "smem_item"):
        match = re.search(r'\bstruct ' + name + r'\s*\{[^}]*\};', source)
        if not match:
            raise RuntimeError(f"Missing production structure {name}")
        structs.append(match.group())
    smem_c = (COMMON + "\n".join(constants + structs) + SMEM_PRE +
              "\n".join(extract_function(source, name) for name in
                        ("smem_peek", "smem_items", "smem_poke")) +
              '\n#line 1 "smem_test.c"\n' + SMEM_TEST)
    total = 0
    with tempfile.TemporaryDirectory(prefix="wifi-hostsvc-test-") as temp:
        tmp = Path(temp)
        (tmp / "sys").mkdir()
        (tmp / "kern").mkdir()
        (tmp / "sys/hakios.qrtr.h").write_bytes(originals[paths[-1]])
        (tmp / "sys/errno.h").write_text("#include <errno.h>\n", encoding="utf-8")
        (tmp / "kern/kalloc.h").write_text("/* Allocation supplied by the test harness. */\n", encoding="utf-8")
        for path in paths[1:-1]:
            (tmp / path.name).write_bytes(originals[path])
        env = os.environ.copy()
        env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
        env["UBSAN_OPTIONS"] = "halt_on_error=1:print_stacktrace=1"
        for name, body in (("smem", smem_c), ("glink", COMMON + GLINK_TEST),
                           ("hostsvc", COMMON + HOSTSVC_TEST)):
            cfile, exe = tmp / (name + "_test.c"), tmp / (name + "_test")
            cfile.write_text(body, encoding="utf-8")
            subprocess.run([compiler, "-std=c11", "-g", "-O1", "-Wall", "-Wextra",
                            "-Wno-unused-function", "-Wno-unused-parameter", "-pthread",
                            "-fno-omit-frame-pointer", "-fsanitize=address,undefined",
                            "-fno-sanitize-recover=all", "-no-pie", "-I", str(tmp),
                            str(cfile), "-o", str(exe)], check=True, cwd=tmp, timeout=90)
            result = subprocess.run([str(exe)], cwd=tmp, env=env, text=True,
                                    capture_output=True, timeout=60)
            print(result.stdout, end="", flush=True)
            if result.stderr:
                print(result.stderr, end="", file=sys.stderr, flush=True)
            result.check_returncode()
            cases = sum(line.startswith("PASS ") for line in result.stdout.splitlines())
            if not cases:
                raise RuntimeError(f"{name}: executable reported no tests")
            total += cases
    for path, content in originals.items():
        if hashlib.sha256(path.read_bytes()).digest() != hashlib.sha256(content).digest():
            raise RuntimeError(f"Production source changed during test: {path}")
    print(f"PASS TOTAL: {total} cases; ASan + UBSan; production sources unchanged")


if __name__ == "__main__":
    main()
