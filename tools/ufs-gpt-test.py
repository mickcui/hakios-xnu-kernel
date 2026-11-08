#!/usr/bin/env python3
"""Compile the kernel's exact GPT header parser on the host and test malformed metadata.

Needs a host C compiler and zlib development headers; touches no device.
Run: python3 tools/ufs-gpt-test.py
"""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent
source = (ROOT / "drivers/storage/hakios.ufs.c").read_text(encoding="utf-8")
parser = source.split("/* BEGIN UFS GPT parser", 1)[1].split("*/", 1)[1].split("/* END UFS GPT parser */", 1)[0]
prefix = r'''
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <zlib.h>
#define UFS_GPT_BLOCK 4096u
#define UFS_GPT_TABLE_MAX (1u << 20)
'''
tests = r'''
static unsigned tests;
static uint8_t h[4096];
static void put32(unsigned off, uint32_t v) { memcpy(h + off, &v, 4); }
static void put64(unsigned off, uint64_t v) { memcpy(h + off, &v, 8); }
static void seal(void) {
    uint32_t size; memcpy(&size, h + 12, 4);
    put32(16, 0); put32(16, crc32(0, h, size <= 4096 ? size : 92));
}
static void reset(bool backup) {
    memset(h, 0, sizeof(h)); memcpy(h, "EFI PART", 8);
    put32(8, 0x10000); put32(12, 92);
    put64(24, backup ? 1023 : 1); put64(32, backup ? 1 : 1023);
    put64(40, 6); put64(48, 1018); put64(72, backup ? 1019 : 2);
    put32(80, 128); put32(84, 128); seal();
}
#define CHECK(label, expr) do { tests++; if (!(expr)) { \
    fprintf(stderr, "FAIL: %s\n", label); return 1; } } while (0)
int main(void) {
    struct ufs_gpt_info g;
    reset(false); CHECK("primary", ufs_gpt_header(h, 1024, false, &g));
    CHECK("table size", g.table_bytes == 16384 && g.table_lba == 2);
    reset(true); CHECK("backup", ufs_gpt_header(h, 1024, true, &g));
    CHECK("wrong side", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); h[0] = 0; CHECK("magic", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); h[60] ^= 1; CHECK("header CRC", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); put32(12, 4097); CHECK("oversized header", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); put32(12, 91); CHECK("short header", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); put64(32, UINT64_MAX); seal(); CHECK("backup location", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); put64(72, 1023); seal(); CHECK("table at end", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); put64(72, 5); seal(); CHECK("table overlaps data", !ufs_gpt_header(h, 1024, false, &g));
    reset(true); put64(72, 2); seal(); CHECK("backup table in front", !ufs_gpt_header(h, 1024, true, &g));
    reset(false); put64(72, UINT64_MAX); seal(); CHECK("table LBA overflow", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); put32(80, UINT32_MAX); seal(); CHECK("table size overflow", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); put32(80, 0); seal(); CHECK("no entries", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); put32(84, 129); seal(); CHECK("entry size", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); put64(40, 1019); seal(); CHECK("reversed usable area", !ufs_gpt_header(h, 1024, false, &g));
    reset(false); CHECK("tiny device", !ufs_gpt_header(h, 3, false, &g));
    reset(false); CHECK("device size overflow", !ufs_gpt_header(h, UINT64_MAX, false, &g));
    puts("ufs-gpt-test: all parser tests passed"); printf("%u assertions\n", tests);
    return 0;
}
'''
with tempfile.TemporaryDirectory(prefix="ufs-gpt-test-") as directory:
    c = Path(directory) / "test.c"
    exe = Path(directory) / "test"
    c.write_text(prefix + parser + tests, encoding="utf-8")
    subprocess.run([os.environ.get("CC", "cc"), "-std=c11", "-Wall", "-Wextra", "-Werror",
                    str(c), "-lz", "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
