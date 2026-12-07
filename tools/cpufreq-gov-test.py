#!/usr/bin/env python3
"""Host ASan/UBSan test for hakios.cpufreq_gov.h dynamic frequency governor."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HEADER = ROOT / "xnu/files/bsd/sys/hakios.cpufreq_gov.h"

C_TEST = r'''
#include <assert.h>
#include <stdio.h>
#include "hakios.cpufreq_gov.h"

int main(void) {
    uint32_t streak = 0;
    const uint32_t rows = 20; /* e.g. SDM845 Gold table */
    uint32_t r = rows - 1;

    /* High load holds top row and resets streak */
    streak = 3;
    r = hkcg_choose_row(5, rows, 80, &streak);
    assert(r == 19 && streak == 0);

    /* Low load holds for 4 ticks before stepping down */
    for (int i = 0; i < 4; i++) {
        r = hkcg_choose_row(r, rows, 5, &streak);
        assert(r == 19);
    }
    /* Subsequent low-load ticks step down monotonically to floor_row (19/3 = 6) */
    uint32_t prev = r;
    for (int i = 0; i < 12; i++) {
        r = hkcg_choose_row(r, rows, 5, &streak);
        assert(r <= prev && r >= 6);
        prev = r;
    }
    assert(r == 6);

    /* Mid load jumps immediately to mid (19*2/3 = 12) */
    r = hkcg_choose_row(r, rows, 35, &streak);
    assert(r == 12 && streak == 0);

    /* High load jumps immediately to top (19) */
    r = hkcg_choose_row(r, rows, 60, &streak);
    assert(r == 19 && streak == 0);

    /* Edge cases: 0 or 1 row */
    assert(hkcg_choose_row(0, 0, 90, &streak) == 0);
    assert(hkcg_choose_row(0, 1, 90, &streak) == 0);

    printf("PASS: cpufreq-gov-test (ramp-up, hysteresis hold, floor=%u, edge cases)\n", 6u);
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
