"""GCC+ASan/UBSan host tests for N5.4 production +12 GiB native HFSX write gate."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
UFS_C = REPO / "drivers/storage/hakios.ufs.c"
UFS_WRITE_C = REPO / "drivers/storage/hakios.ufs_write.c"
UFS_WRITE_H_DIR = REPO / "drivers/storage"


def extract_function(text: str, name: str) -> str:
    m = re.search(rf"static [^\n]+\n{name}\([^)]*\)\n\{{.*?\n\}}", text, re.S)
    assert m, f"function {name} not found in hakios.ufs.c"
    return m.group(0)


def main():
    src = UFS_C.read_text(encoding="utf-8")
    be32_fn = extract_function(src, "ufs_n1_be32")
    prod_fn = extract_function(src, "ufs_prod_data_hfsx_valid")
    extent_fn = extract_function(src, "ufs_slice_write_extent_valid")

    harness = f'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "hakios.ufs_write.h"

#define UFS_GPT_BLOCK 4096ULL
#define UFS_SLICE_PHYS 4096ULL

{be32_fn}

{prod_fn}

{extent_fn}

static void make_hdr(uint8_t *b, const char *sig, uint32_t attrs, uint32_t blk_sz, uint32_t total_blks) {{
    memset(b, 0, 4096);
    memcpy(b + 1024, sig, 4);
    b[1024 + 4] = (uint8_t)(attrs >> 24);
    b[1024 + 5] = (uint8_t)(attrs >> 16);
    b[1024 + 6] = (uint8_t)(attrs >> 8);
    b[1024 + 7] = (uint8_t)(attrs);
    b[1024 + 40] = (uint8_t)(blk_sz >> 24);
    b[1024 + 41] = (uint8_t)(blk_sz >> 16);
    b[1024 + 42] = (uint8_t)(blk_sz >> 8);
    b[1024 + 43] = (uint8_t)(blk_sz);
    b[1024 + 44] = (uint8_t)(total_blks >> 24);
    b[1024 + 45] = (uint8_t)(total_blks >> 16);
    b[1024 + 46] = (uint8_t)(total_blks >> 8);
    b[1024 + 47] = (uint8_t)(total_blks);
}}

int main(void) {{
    uint8_t hdr[4096];
    const uint64_t darwin_lba = 22048256ULL;
    const uint64_t darwin_blks = 8389115ULL;
    const uint64_t data_first = 3145728ULL;
    const uint64_t data_blks = darwin_blks - data_first; /* 5243387 */
    const uint64_t lun_blks = 31250000ULL;

    /* 1. Valid journaled HFSX matching exact +12 GiB geometry passes */
    make_hdr(hdr, "HX\\0\\5", 0x80002100U, 4096, (uint32_t)data_blks);
    assert(ufs_prod_data_hfsx_valid(hdr, data_blks));

    /* 2. Non-journaled HFSX rejected */
    make_hdr(hdr, "HX\\0\\5", 0x80000100U, 4096, (uint32_t)data_blks);
    assert(!ufs_prod_data_hfsx_valid(hdr, data_blks));

    /* 3. Wrong signature (APFS / zeroed) rejected */
    make_hdr(hdr, "NXSB", 0x80002100U, 4096, (uint32_t)data_blks);
    assert(!ufs_prod_data_hfsx_valid(hdr, data_blks));
    memset(hdr, 0, sizeof(hdr));
    assert(!ufs_prod_data_hfsx_valid(hdr, data_blks));

    /* 4. Block count mismatch rejected */
    make_hdr(hdr, "HX\\0\\5", 0x80002100U, 4096, (uint32_t)(data_blks - 1));
    assert(!ufs_prod_data_hfsx_valid(hdr, data_blks));

    /* 5. Extent audit accepts exact +12 GiB range and rejects system-slice overlap */
    struct ufs_write_range good = {{ darwin_lba + data_first, data_blks, lun_blks, 0 }};
    assert(ufs_slice_write_extent_valid(&good, 0, lun_blks, darwin_lba, darwin_blks,
                                        data_first, data_first * 4096ULL, data_blks * 4096ULL));

    struct ufs_write_range overlap = {{ darwin_lba + data_first - 1, data_blks + 1, lun_blks, 0 }};
    assert(!ufs_slice_write_extent_valid(&overlap, 0, lun_blks, darwin_lba, darwin_blks,
                                         data_first, data_first * 4096ULL, data_blks * 4096ULL));

    struct ufs_write_range wrong_lun = {{ darwin_lba + data_first, data_blks, lun_blks, 1 }};
    assert(!ufs_slice_write_extent_valid(&wrong_lun, 0, lun_blks, darwin_lba, darwin_blks,
                                         data_first, data_first * 4096ULL, data_blks * 4096ULL));

    printf("N5.4 production +12 GiB HFSX write gate tests: 7/7 PASS\\n");
    return 0;
}}
'''
    with tempfile.TemporaryDirectory(prefix="n54-gate-") as td:
        tmp = Path(td)
        cfile = tmp / "test.c"
        exe = tmp / "test"
        cfile.write_text(harness, encoding="utf-8")
        subprocess.run(
            ["gcc", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
             "-fsanitize=address,undefined", f"-I{UFS_WRITE_H_DIR}",
             str(cfile), str(UFS_WRITE_C), "-o", str(exe)],
            check=True,
        )
        subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    main()
