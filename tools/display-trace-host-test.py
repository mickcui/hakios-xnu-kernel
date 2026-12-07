#!/usr/bin/env python3
"""Compile/test the actual RAM appender and shared envelope guards on the host.
No phone or MMIO access. Run with python3 -I from WSL/Linux.
"""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parent.parent
source = (root / 'xnu/files/iokit/Kernel/MiniIOMobileFramebuffer.cpp').read_text()
body = source.split('void\nMiniDisplayTraceAppend(', 1)[1].split('\nstatic void\ndisplayTraceFreeze(', 1)[0]
body = 'void\nMiniDisplayTraceAppend(' + body
prefix = r'''
#include <atomic>
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <thread>
#include <vector>
#include "hakios.display_trace.h"
static hkdt_header *gDisplayTrace;
static std::atomic<uint64_t> clock_value{1};
static uint64_t mach_absolute_time() { return clock_value.fetch_add(1); }
static uint64_t micros(uint64_t x) { return x; }
'''
main = r'''
static unsigned char *storage;
static void prepare(unsigned cap) {
    free(storage);
    size_t bytes = HKDT_HEADER_BYTES + cap * HKDT_RECORD_BYTES;
    storage = (unsigned char *)calloc(1, bytes + 64);
    assert(storage);
    memset(storage + bytes, 0xa5, 64);
    gDisplayTrace = (hkdt_header *)storage;
    auto *h = gDisplayTrace;
    h->magic = HKDT_MAGIC; h->version = 1;
    h->header_bytes = HKDT_HEADER_BYTES; h->record_bytes = HKDT_RECORD_BYTES;
    h->capacity = cap; h->buffer_bytes = bytes; h->state = 1;
}
static void produce(unsigned n) {
    for (unsigned i = 0; i < n; ++i) {
        hkdt_record r{};
        r.type = HKDT_GPU_PROGRESS;
        r.data.gpu.target = i;
        MiniDisplayTraceAppend(&r);
    }
}
int main() {
    prepare(40000);
    std::vector<std::thread> workers;
    for (unsigned i = 0; i < 4; ++i) workers.emplace_back(produce, 10000);
    for (auto &worker : workers) worker.join();
    auto *h = gDisplayTrace;
    assert(h->reserved_records == 40000 && h->committed_records == 40000 && h->dropped_records == 0);
    auto *r = (hkdt_record *)(storage + HKDT_HEADER_BYTES);
    for (unsigned i = 0; i < h->capacity; ++i) {
        assert(r[i].sequence == i + 1 && r[i].type == HKDT_GPU_PROGRESS);
        assert(r[i].begin_us && r[i].end_us >= r[i].begin_us && r[i].data.gpu.target < 10000);
    }
    __atomic_store_n(&h->state, 2, __ATOMIC_RELEASE);
    produce(10);
    assert(h->reserved_records == 40000);
    assert(hkdt_header_valid(h, h->buffer_bytes));
    h->version = 2; assert(!hkdt_header_valid(h, h->buffer_bytes)); h->version = 1;
    h->capacity++; assert(!hkdt_header_valid(h, h->buffer_bytes)); h->capacity--;
    h->state = 1; assert(!hkdt_header_valid(h, h->buffer_bytes)); h->state = 2;
    prepare(3); produce(10); h = gDisplayTrace;
    assert(h->reserved_records == 10 && h->committed_records == 3 && h->dropped_records == 7 && (h->flags & HKDT_FULL));
    for (unsigned i = 0; i < 64; ++i) assert(storage[h->buffer_bytes + i] == 0xa5);
    h->state = 0; produce(10); assert(h->reserved_records == 10);
    assert(hkdt_range_valid(0x1000, 512, 0x1000, 4096));
    assert(hkdt_range_valid(0x1e00, 512, 0x1000, 4096));
    assert(!hkdt_range_valid(0x1e01, 512, 0x1000, 4096));
    assert(!hkdt_range_valid(0xfff, 512, 0x1000, 4096));
    assert(!hkdt_range_valid(0x1000, HKDT_MAX_BYTES + 1, 0x1000, HKDT_MAX_BYTES + 1));
    assert(!hkdt_range_valid(UINT64_MAX - 255, 512, UINT64_MAX - 255, 4096));
    assert(!hkdt_range_valid(0x1000, 128, 0x1000, 4096));
    free(storage);
    puts("PASS: actual appender, 4 concurrent producers/40000 records, publication, freeze, no-wrap/drop accounting, canary, envelope/range bounds");
}
'''
with tempfile.TemporaryDirectory(prefix='hakios-display-trace-test-') as directory:
    cpp = Path(directory) / 'test.cpp'
    exe = Path(directory) / 'test'
    cpp.write_text(prefix + body + main)
    subprocess.run(['clang++', '-std=c++17', '-O2', '-Wall', '-Wextra', '-Werror', '-pthread',
                    '-I', str(root / 'xnu/files/bsd/sys'), str(cpp), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
