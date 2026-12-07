#!/usr/bin/env python3
"""Host ASan/UBSan tests for N5.2 R3 bounded 64 KiB scratch helpers and loader policy."""

import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent
ufs = (ROOT / "drivers/storage/hakios.ufs.c").read_text(encoding="utf-8")
helpers = ufs.split("/* BEGIN UFS N5.2 bounded scratch helpers */", 1)[1].split(
    "/* END UFS N5.2 bounded scratch helpers */", 1
)[0]

helper_test = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define UFS_GPT_BLOCK 4096ULL

static uint32_t crc32(uint32_t seed, const void *buf, size_t len)
{
    const uint8_t *p = buf;
    uint32_t crc = ~seed;
    for (size_t i = 0; i < len; i++) {
        crc ^= p[i];
        for (int b = 0; b < 8; b++) {
            crc = (crc >> 1) ^ (0xedb88320u & -(crc & 1u));
        }
    }
    return ~crc;
}

/* HELPERS */

int main(void)
{
    /* Real fajita r16 layout: darwin LBA 22048256, 8389115 blocks, data_first 3145728 */
    const uint64_t part_start = 22048256ULL;
    const uint64_t part_blocks = 8389115ULL;
    const uint64_t data_first = 3145728ULL;
    const uint64_t sys_at = 1048576ULL;
    const uint64_t sys_bytes = 2553225216ULL;
    const uint64_t abs_first = part_start + UFS_N5_SCRATCH_BLOCK;

    assert(abs_first == 24669696ULL);
    assert(UFS_N5_SCRATCH_BYTES == 65536ULL);
    assert(ufs_n5_scratch_window_valid(sys_at, sys_bytes, data_first, part_blocks));
    /* System image intruding into pre-sentinel must be rejected */
    assert(!ufs_n5_scratch_window_valid(sys_at, (UFS_N5_SCRATCH_BLOCK - 1) * 4096ULL - sys_at + 1, data_first, part_blocks));
    /* Data region intruding into post-sentinel must be rejected */
    assert(!ufs_n5_scratch_window_valid(sys_at, sys_bytes, UFS_N5_SCRATCH_BLOCK + UFS_N5_SCRATCH_BLOCKS, part_blocks));
    /* Arithmetic overflow rejected */
    assert(!ufs_n5_scratch_window_valid(UINT64_MAX - 10, 20, data_first, part_blocks));

    static uint8_t buf[UFS_N5_SCRATCH_BYTES];
    static uint8_t scratch[UFS_N5_SCRATCH_BYTES];
    bool was_zero = false, was_pattern = false;

    /* 1. All-zero pre-image is safe */
    memset(buf, 0, sizeof(buf));
    assert(ufs_n5_preimage_safe(buf, abs_first, scratch, &was_zero, &was_pattern));
    assert(was_zero && !was_pattern);

    /* 2. Exact HKN5W01 pattern for this LBA is safe */
    ufs_n5_build_pattern(buf, abs_first);
    assert(memcmp(buf, "HKN5W01\0", 8) == 0);
    assert(ufs_n5_preimage_safe(buf, abs_first, scratch, &was_zero, &was_pattern));
    assert(!was_zero && was_pattern);

    /* 3. Single flipped bit in pattern is rejected */
    buf[UFS_N5_SCRATCH_BYTES - 1] ^= 1;
    assert(!ufs_n5_preimage_safe(buf, abs_first, scratch, &was_zero, &was_pattern));
    assert(!was_zero && !was_pattern);

    /* 4. Pattern built for a different LBA is rejected */
    ufs_n5_build_pattern(buf, abs_first + 1);
    assert(!ufs_n5_preimage_safe(buf, abs_first, scratch, &was_zero, &was_pattern));

    /* 5. Arbitrary non-zero data is rejected */
    memset(buf, 0xaa, sizeof(buf));
    assert(!ufs_n5_preimage_safe(buf, abs_first, scratch, &was_zero, &was_pattern));

    puts("UFS N5.2 bounded scratch helpers: geometry, pattern, pre-image safety gate passed");
    return 0;
}
'''

policy_test = r'''
#include <assert.h>
#include <stdio.h>
#include "ramonly.h"

int main(void)
{
#if LOADER_UFS_READ_ONLY == 5
    assert(ramonly_cmdline_safe(UFS_N5_WRITE_CMDLINE));
    assert(!ramonly_cmdline_safe(UFS_N5_RESTORE_CMDLINE));
#elif LOADER_UFS_READ_ONLY == 6
    assert(ramonly_cmdline_safe(UFS_N5_RESTORE_CMDLINE));
    assert(!ramonly_cmdline_safe(UFS_N5_WRITE_CMDLINE));
#elif LOADER_UFS_READ_ONLY == 7
    assert(ramonly_cmdline_safe(UFS_N53_SCRATCH_CMDLINE));
    assert(!ramonly_cmdline_safe(UFS_N5_WRITE_CMDLINE));
#endif
    assert(!ramonly_cmdline_safe("ufs=2 ufs_write=1 ufs_native=1 ufs_native_check=4"));
    assert(!ramonly_cmdline_safe(UFS_N1_CMDLINE));
    assert(!ramonly_cmdline_safe(UFS_N2_CMDLINE));
    assert(ramonly_block_read(0) && !ramonly_block_read(1) && !ramonly_block_read(2) && !ramonly_block_read(3));
    assert(ramonly_storage_version("n5-write-r3-phase-a") && !ramonly_storage_version("bad/ver"));
    assert(ramonly_storage_resident_size(0) && !ramonly_storage_resident_size(4096));
    return 0;
}
'''

cc = os.environ.get("CC", "cc")
with tempfile.TemporaryDirectory(prefix="ufs-n5-bounded-") as folder:
    c1 = Path(folder) / "helpers.c"
    e1 = Path(folder) / "helpers"
    c1.write_text(helper_test.replace("/* HELPERS */", helpers), encoding="utf-8")
    subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                    str(c1), "-o", str(e1)], check=True)
    subprocess.run([str(e1)], check=True)

    c2 = Path(folder) / "policy.c"
    c2.write_text(policy_test, encoding="utf-8")
    for prof in (5, 6, 7):
        e2 = Path(folder) / f"policy-{prof}"
        subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                        f"-I{ROOT / 'xnuloader'}", "-DLOADER_RAM_ONLY=1", f"-DLOADER_UFS_READ_ONLY={prof}",
                        str(c2), "-o", str(e2)], check=True)
        subprocess.run([str(e2)], check=True)
    print("UFS N5.2 loader policies (profiles 5 & 6): immutable cmdline enforcement passed")
