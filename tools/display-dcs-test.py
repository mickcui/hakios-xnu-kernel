#!/usr/bin/env python3
"""Host ASan/UBSan regression test for xnu/files/bsd/sys/hakios.display_dcs.h."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent
HEADER = ROOT / "xnu/files/bsd/sys/hakios.display_dcs.h"

C_TEST = r'''
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "hakios.display_dcs.h"

static void test_cmd_pa(void) {
    uint64_t pa = 0;
    assert(hkdcs_compute_cmd_pa(0x9d400000ULL, HKDCS_SPLASH_SIZE, &pa) == HKDCS_OK);
    assert(pa == 0x9f7ff000ULL);
    assert(hkdcs_compute_cmd_pa(0, HKDCS_SPLASH_SIZE, &pa) == HKDCS_ERR_ADDR);
    assert(hkdcs_compute_cmd_pa(0x9d400000ULL, 0x01000000ULL, &pa) == HKDCS_ERR_ADDR);
    assert(hkdcs_compute_cmd_pa(0xFE000000ULL, HKDCS_SPLASH_SIZE, &pa) == HKDCS_ERR_ADDR);
}

static void test_dsi0_validation(void) {
    assert(hkdcs_validate_dsi0(3, 0x20020001u, 0x1c5u, 0x80000004u) == HKDCS_OK);
    assert(hkdcs_validate_dsi0(2, 0x20020001u, 0x1c5u, 0x80000004u) == HKDCS_ERR_VERSION);
    assert(hkdcs_validate_dsi0(3, 0x20020000u, 0x1c5u, 0x80000004u) == HKDCS_ERR_VERSION);
    assert(hkdcs_validate_dsi0(3, 0x20020001u, 0x1c1u, 0x80000004u) == HKDCS_ERR_CTRL);
    assert(hkdcs_validate_dsi0(3, 0x20020001u, 0x1c5u, 0x80000000u) == HKDCS_ERR_TRIG);
}

static void test_packet_encoding(void) {
    uint8_t pk[8] = {0};
    assert(hkdcs_encode_brightness_51(512, pk) == HKDCS_OK);
    assert(pk[0] == 3 && pk[1] == 0 && pk[2] == 0x39 && pk[3] == 0xc0);
    assert(pk[4] == 0x51 && pk[5] == 0x02 && pk[6] == 0x00 && pk[7] == 0xff);

    assert(hkdcs_encode_brightness_51(1023, pk) == HKDCS_OK);
    assert(pk[5] == 0x03 && pk[6] == 0xff);

    assert(hkdcs_encode_brightness_51(0, pk) == HKDCS_ERR_LEVEL);
    assert(hkdcs_encode_brightness_51(1, pk) == HKDCS_ERR_LEVEL);
    assert(hkdcs_encode_brightness_51(1024, pk) == HKDCS_ERR_LEVEL);

    uint8_t max_pk[4] = {0}, rd_pk[4] = {0};
    hkdcs_encode_read_52(max_pk, rd_pk);
    assert(max_pk[0] == 2 && max_pk[2] == 0x37 && max_pk[3] == 0x80);
    assert(rd_pk[0] == 0x52 && rd_pk[2] == 0x06 && rd_pk[3] == 0xa0);

    assert(hkdcs_slider_to_level(-0.5f) == 2);
    assert(hkdcs_slider_to_level(0.0f) == 2);
    assert(hkdcs_slider_to_level(0.5f) == 257);
    assert(hkdcs_slider_to_level(1.0f) == 1023);
    assert(hkdcs_slider_to_level(2.0f) == 1023);
}

int main(void) {
    test_cmd_pa();
    test_dsi0_validation();
    test_packet_encoding();
    printf("PASS: display-dcs-test (cmd_pa, dsi0 validation, DCS 0x51/0x52 encoding, slider curve)\n");
    return 0;
}
'''

def main():
    assert HEADER.is_file(), f"Missing {HEADER}"
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "test.c"
        exe = Path(td) / "test"
        src.write_text(C_TEST, encoding="utf-8")
        cc = os.environ.get("CC", "gcc")
        cmd = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
               f"-I{HEADER.parent}", str(src), "-o", str(exe)]
        subprocess.run(cmd, check=True)
        subprocess.run([str(exe)], check=True)

if __name__ == "__main__":
    main()
