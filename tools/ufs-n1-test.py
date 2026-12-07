#!/usr/bin/env python3
"""Exercise the N1 storage decoders and actual XNU handback logic on a synthetic HCI."""

import os
from pathlib import Path
import re
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parent.parent


def section(source, name):
    return source.split(f"/* BEGIN {name} */", 1)[1].split(f"/* END {name} */", 1)[0]


ufs = (ROOT / "drivers/storage/hakios.ufs.c").read_text(encoding="utf-8")
hc = (ROOT / "drivers/storage/hakios.ufshc.c").read_text(encoding="utf-8")
loader = (ROOT / "xnuloader/loader.c").read_text(encoding="utf-8")
defines = re.findall(r"^#define (?:UFS_N1_\w+|UFS_GPT_BLOCK) [^\n]+$", ufs, flags=re.M)
assert len(defines) == 3
handback = hc.split("struct hc_put_back_result {", 1)[1].split("\nstatic void\nhc_put_back_print", 1)[0]
handback = "struct hc_put_back_result {" + handback.replace("__builtin_arm_yield();", "(void)0;")

prefix = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>
#include <zlib.h>
#define bzero(p, n) memset(p, 0, n)
#define BLOCK 4096u
#define UFSHC_UTRLBA 0x50
#define UFSHC_UTRLBAU 0x54
#define UFSHC_UTRLDBR 0x58
#define UFSHC_UTRLCLR 0x5c
#define UFSHC_UTRLRSR 0x60
#define UFSHC_UTRLCNR 0x64
#define UFSHC_IS 0x20

static uint32_t regs[32], base_writes, clear_writes, switched_out, list_in;
static uint64_t fake_clock;
static unsigned cnr_cleared, hc_switch_out_count;
static bool busy_stuck, stop_stuck, reject_base, hc_mailbox_blocked;
static const uint32_t hc_list_lo = 0x2000, hc_list_hi = 2, hc_cnr_in = 0x04;
static const struct {
    uint32_t uefi_lo, uefi_hi, *list_in, *switched_out;
} hc_loader = { .uefi_lo = 0x1000, .uefi_hi = 1, .list_in = &list_in, .switched_out = &switched_out };

static uint64_t mach_absolute_time(void) { fake_clock += 100000; return fake_clock; }
static uint64_t hc_us_since(uint64_t then) { return mach_absolute_time() - then; }
static uint32_t hc_read(uint32_t reg) { return regs[reg / 4]; }
static void hc_write(uint32_t reg, uint32_t value)
{
    if (reg == UFSHC_UTRLBA || reg == UFSHC_UTRLBAU) {
        base_writes++;
        if (reject_base) return;
    } else if (reg == UFSHC_UTRLCLR) {
        clear_writes++;
        if (!busy_stuck) regs[UFSHC_UTRLDBR / 4] = 0;
    } else if (reg == UFSHC_UTRLRSR && !value && stop_stuck) {
        return;
    } else if (reg == UFSHC_UTRLCNR) {
        cnr_cleared |= value;
        regs[reg / 4] &= ~value;
        return;
    }
    regs[reg / 4] = value;
}
'''

checks = r'''
static void reset_hc(void)
{
    memset(regs, 0, sizeof(regs));
    base_writes = clear_writes = cnr_cleared = switched_out = 0;
    busy_stuck = stop_stuck = reject_base = false;
    hc_mailbox_blocked = true;
    list_in = 1;
    regs[UFSHC_UTRLBA / 4] = hc_list_lo;
    regs[UFSHC_UTRLBAU / 4] = hc_list_hi;
    regs[UFSHC_UTRLRSR / 4] = 1;
    regs[UFSHC_UTRLCNR / 4] = 0x07;
}

static void test_handback(void)
{
    struct hc_put_back_result result;

    reset_hc();
    hc_put_back(&result);
    assert(result.ok && !hc_mailbox_blocked && list_in == 0 && switched_out == 1);
    assert(base_writes == 2 && clear_writes == 0 && cnr_cleared == 3 && result.cnr == 4);
    reset_hc();
    regs[UFSHC_UTRLBA / 4] = 0x8800;
    hc_put_back(&result);
    assert(!result.ok && hc_mailbox_blocked && list_in && !base_writes && !clear_writes && !cnr_cleared);
    reset_hc();
    regs[UFSHC_UTRLDBR / 4] = 2;
    busy_stuck = true;
    hc_put_back(&result);
    assert(!result.ok && hc_mailbox_blocked && clear_writes == 1 && !base_writes && !cnr_cleared);
    reset_hc();
    stop_stuck = true;
    hc_put_back(&result);
    assert(!result.ok && hc_mailbox_blocked && !base_writes && !cnr_cleared);
    reset_hc();
    reject_base = true;
    hc_put_back(&result);
    assert(!result.ok && hc_mailbox_blocked && switched_out == 0 && list_in);
    reset_hc();
    regs[UFSHC_UTRLDBR / 4] = 2;
    hc_put_back(&result);
    assert(result.ok && !hc_mailbox_blocked && clear_writes == 1 && switched_out == 1);
}

static void test_decoders(void)
{
    const uint8_t scsi[] = { 3, 2, 8, 0, 0, 0, 5, 0 };
    const uint8_t ufs[] = { 3, 0x19, 6, 0, 0, 2 };
    uint8_t nodes[sizeof(scsi) + sizeof(ufs)];
    uint8_t capacity[] = { 0x01, 0xd0, 0x71, 0xff, 0, 0, 0x10, 0 };
    /* r16 writer fields reconstructed against both actual N1 R1 first-block FNVs
     * (61b8fa718029cdfc). Keep these bytes independent of the XNU parser. */
    uint8_t sys[4096] = {
        0x4b, 0x48, 0x53, 0x59, 0x53, 0x49, 0x4d, 0x47,
        0x01, 0x00, 0x00, 0x00, 0xb3, 0x0d, 0x81, 0xc9,
        0x00, 0x00, 0x10, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x20, 0x2f, 0x98, 0x00, 0x00, 0x00, 0x00,
        0x77, 0x04, 0xb4, 0x00, 0x8b, 0x34, 0x00, 0xf0,
        0xd9, 0xde, 0x14, 0x6b, 0x00, 0x00, 0x00, 0x00,
        0xa4, 0xcf, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00,
    };
    uint8_t apfs[4096] = { 0 }, hfs[512] = { 0 };
    uint64_t blocks, bytes, at, digest = 0xcbf29ce484222325ULL;
    uint32_t size, crc;

    assert(device_path_lun(scsi, sizeof(scsi)) == 5);
    assert(device_path_lun(ufs, sizeof(ufs)) == 2);
    assert(device_path_lun(scsi, sizeof(scsi) - 1) == 0xff);
    memcpy(nodes, scsi, sizeof(scsi));
    memcpy(nodes + sizeof(scsi), ufs, sizeof(ufs));
    assert(device_path_lun(nodes, sizeof(nodes)) == 0xff);
    nodes[7] = 1;
    assert(device_path_lun(nodes, sizeof(scsi)) == 0xff);
    nodes[7] = 0;
    nodes[6] = 0xc4;
    assert(device_path_lun(nodes, sizeof(scsi)) == 0xff);
    assert(hc_decode_capacity(capacity, &blocks, &size) == 0 && blocks == 30437888 && size == 4096);
    capacity[6] = 2;
    assert(hc_decode_capacity(capacity, &blocks, &size) == EINVAL);
    memset(capacity, 0xff, 4);
    capacity[6] = 0x10;
    assert(hc_decode_capacity(capacity, &blocks, &size) == EINVAL);

    for (unsigned i = 0; i < sizeof(sys); i++) {
        digest = (digest ^ sys[i]) * 0x100000001b3ULL;
    }
    assert(digest == 0x61b8fa718029cdfcULL);
    assert(ufs_n1_system_header(sys, 12ULL << 30, &at, &bytes) &&
           at == (1u << 20) && bytes == 2553225216ULL);
    assert(!ufs_n1_system_header(sys, bytes, &at, &bytes));
    sys[15] ^= 1;
    assert(!ufs_n1_system_header(sys, 12ULL << 30, &at, &bytes));
    memcpy(sys, "HKSYSIMG", 8);
    memset(sys + 12, 0, 4);
    crc = crc32(0, sys, UFS_N1_SYS_HEADER);
    memcpy(sys + 12, &crc, 4);
    assert(!ufs_n1_system_header(sys, 12ULL << 30, &at, &bytes));
    memcpy(apfs + 32, "NXSB", 4);
    memcpy(hfs, "HX\0\5", 4);
    hfs[6] = 0x20;
    hfs[42] = 0x10;
    hfs[47] = 4;
    assert(ufs_n1_volume_headers(apfs, hfs, 4));
    assert(!ufs_n1_volume_headers(apfs, hfs, 3));
    hfs[6] = 0;
    assert(!ufs_n1_volume_headers(apfs, hfs, 4));
}

int main(void)
{
    test_decoders();
    test_handback();
    puts("UFS N1: decoders, r16 first-block regression, and six controller handback cases passed");
    return 0;
}
'''

source = "\n".join([prefix, *defines,
                    section(loader, "EFI storage LUN decoder"), section(hc, "UFS capacity decoder"),
                    section(ufs, "UFS N1 volume decoders"), handback, checks])
with tempfile.TemporaryDirectory(prefix="ufs-n1-test-") as folder:
    c = Path(folder) / "test.c"
    exe = Path(folder) / "test"
    c.write_text(source, encoding="utf-8")
    subprocess.run([os.environ.get("CC", "cc"), "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", str(c), "-lz", "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
