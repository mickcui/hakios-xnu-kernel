#!/usr/bin/env python3
"""Host ASan/UBSan regression test for xnu/files/bsd/sys/hakios.display_flip.h."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
HEADER = ROOT / "xnu/files/bsd/sys/hakios.display_flip.h"

C_TEST = r'''
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "hakios.display_flip.h"

static void test_layout(void) {
    uint64_t slot1 = 0, bytes = 0;
    /* Valid fajita layout: 1080x2340, stride 4320, splash@9d400000 (36 MiB) */
    assert(hkdf_compute_slot1_pa(0x9d400000ULL, 1080, 2340, 4320, HKDF_SPLASH_SIZE, &slot1, &bytes) == HKDF_OK);
    assert(slot1 == 0x9de00000ULL);
    assert(bytes == 10108800ULL);

    /* Reject zero boot_pa, invalid stride, oversized frame, >4GiB PA, tiny splash */
    assert(hkdf_compute_slot1_pa(0, 1080, 2340, 4320, HKDF_SPLASH_SIZE, &slot1, &bytes) == HKDF_ERR_LAYOUT);
    assert(hkdf_compute_slot1_pa(0x9d400000ULL, 1080, 2340, 4000, HKDF_SPLASH_SIZE, &slot1, &bytes) == HKDF_ERR_LAYOUT);
    assert(hkdf_compute_slot1_pa(0x9d400000ULL, 1080, 3000, 4320, HKDF_SPLASH_SIZE, &slot1, &bytes) == HKDF_ERR_LAYOUT);
    assert(hkdf_compute_slot1_pa(0x9d400000ULL, 1080, 2340, 4320, 0x01000000ULL, &slot1, &bytes) == HKDF_ERR_LAYOUT);
    assert(hkdf_compute_slot1_pa(0xFF000000ULL, 1080, 2340, 4320, HKDF_SPLASH_SIZE, &slot1, &bytes) == HKDF_ERR_LAYOUT);
}

static void test_hw_validation(void) {
    const uint32_t size = (2340u << 16) | 1080u;
    assert(hkdf_validate_hw(HKDF_MDSS_HW_VERSION, HKDF_EXPECTED_CTL0_TOP, HKDF_EXPECTED_CTL0_LM0,
        0, size, 4320, 0x9d400000u, 1080, 2340, 4320, 0x9d400000u) == HKDF_OK);

    assert(hkdf_validate_hw(0x50000000u, HKDF_EXPECTED_CTL0_TOP, HKDF_EXPECTED_CTL0_LM0,
        0, size, 4320, 0x9d400000u, 1080, 2340, 4320, 0x9d400000u) == HKDF_ERR_HW_VER);
    assert(hkdf_validate_hw(HKDF_MDSS_HW_VERSION, 0x20021u, HKDF_EXPECTED_CTL0_LM0,
        0, size, 4320, 0x9d400000u, 1080, 2340, 4320, 0x9d400000u) == HKDF_ERR_ROUTE);
    assert(hkdf_validate_hw(HKDF_MDSS_HW_VERSION, HKDF_EXPECTED_CTL0_TOP, 0x1000006u,
        0, size, 4320, 0x9d400000u, 1080, 2340, 4320, 0x9d400000u) == HKDF_ERR_ROUTE);
    assert(hkdf_validate_hw(HKDF_MDSS_HW_VERSION, HKDF_EXPECTED_CTL0_TOP, HKDF_EXPECTED_CTL0_LM0,
        0, size + 1, 4320, 0x9d400000u, 1080, 2340, 4320, 0x9d400000u) == HKDF_ERR_PIPE_GEOM);
    assert(hkdf_validate_hw(HKDF_MDSS_HW_VERSION, HKDF_EXPECTED_CTL0_TOP, HKDF_EXPECTED_CTL0_LM0,
        0, size, 4324, 0x9d400000u, 1080, 2340, 4320, 0x9d400000u) == HKDF_ERR_PIPE_GEOM);
    assert(hkdf_validate_hw(HKDF_MDSS_HW_VERSION, HKDF_EXPECTED_CTL0_TOP, HKDF_EXPECTED_CTL0_LM0,
        0, size, 4320, 0x9de00000u, 1080, 2340, 4320, 0x9d400000u) == HKDF_ERR_PIPE_ADDR);
    assert(hkdf_validate_hw(HKDF_MDSS_HW_VERSION, HKDF_EXPECTED_CTL0_TOP, HKDF_EXPECTED_CTL0_LM0,
        1, size, 4320, 0x9d400000u, 1080, 2340, 4320, 0x9d400000u) == HKDF_ERR_FLUSH_BUSY);
}

static void test_state_machine_and_quiesce(void) {
    struct hkdf_state st;
    memset(&st, 0, sizeof(st));
    uint32_t next_pa = 0, restore_pa = 0;

    /* Quiesce when never enabled is a no-op */
    assert(!hkdf_mark_quiesce(&st, &restore_pa));

    hkdf_init_state(&st, 0x9d400000u, 0x9de00000u, 10108800ULL);
    assert(st.enabled && st.active_slot == 0);

    for (unsigned i = 0; i < 1000; i++) {
        uint32_t expect_slot = (i + 1) & 1u;
        uint32_t expect_pa = expect_slot ? 0x9de00000u : 0x9d400000u;
        assert(hkdf_begin_frame(&st, true, (i % 5) * 100));
        assert(st.drawing_back && st.pending_slot == expect_slot);
        assert(hkdf_commit_frame(&st, true, &next_pa));
        assert(!st.drawing_back && st.active_slot == expect_slot && next_pa == expect_pa);
    }
    assert(st.flips == 1000);
    assert(st.wait_max_us == 400);

    /* Invalid frame must not flip active_slot */
    uint32_t before = st.active_slot;
    assert(hkdf_begin_frame(&st, true, 0));
    assert(!hkdf_commit_frame(&st, false, &next_pa));
    assert(st.active_slot == before && st.flips == 1000);

    /* Leave slot1 selected before testing shutdown after a timeout. */
    assert(hkdf_begin_frame(&st, true, 0));
    assert(hkdf_commit_frame(&st, true, &next_pa));
    assert(st.active_slot == 1 && next_pa == 0x9de00000u);

    /* Timeout disables flipping permanently and reports fault */
    assert(!hkdf_begin_frame(&st, false, 50000));
    assert(!st.enabled && st.faulted && st.timeouts == 1);
    assert(!hkdf_begin_frame(&st, true, 0));

    /* Admission alone does not establish that the hardware latched boot_pa. */
    assert(hkdf_mark_quiesce(&st, &restore_pa));
    assert(restore_pa == 0x9d400000u && !st.restored && st.active_slot == 1);
    assert(!hkdf_verify_restore(&st, restore_pa, HKDF_CTL_FLUSH_VIG0));
    assert(!st.restored && st.active_slot == 1);
    assert(!hkdf_verify_restore(&st, next_pa, 0));
    assert(!st.restored && st.active_slot == 1);
    assert(hkdf_verify_restore(&st, restore_pa, 2u));
    assert(st.restored && st.active_slot == 0);
}

static void test_first_latch_retention(void) {
    struct hkdf_first_latch first = {0};
    const struct hkdf_latch_sample early = {1234560000, 15321000, 0x9de00000u, 0x9de00000u};
    const struct hkdf_latch_sample late = {1294560000, 75321000, 0x9d400000u, 0x9d400000u};
    assert(hkdf_read_first_latch(&first) == NULL);
    first.sample.counter_us = 1;  /* A presenter stopped before publication exposes no partial sample. */
    assert(hkdf_read_first_latch(&first) == NULL);
    hkdf_record_first_latch(&first, &early);
    hkdf_record_first_latch(&first, &late);
    const struct hkdf_latch_sample *retained = hkdf_read_first_latch(&first);
    assert(retained && retained->counter_us == early.counter_us && retained->uptime_us == early.uptime_us);
    assert(retained->readback_pa == early.readback_pa && retained->expected_pa == early.expected_pa);

    struct hkdf_first_latch failed = {0};
    const struct hkdf_latch_sample mismatch = {1234560000, 15321000, 0x9d400000u, 0x9de00000u};
    hkdf_record_first_latch(&failed, &mismatch);
    hkdf_record_first_latch(&failed, &late);
    retained = hkdf_read_first_latch(&failed);
    assert(retained && retained->readback_pa == mismatch.readback_pa && retained->expected_pa == mismatch.expected_pa);
}

int main(void) {
    test_layout();
    test_hw_validation();
    test_state_machine_and_quiesce();
    test_first_latch_retention();
    printf("PASS: display-flip-test (layout, hw gates, flip, fault, restore and first-latch retention)\n");
    return 0;
}
'''

def main():
    assert HEADER.is_file(), f"Missing {HEADER}"
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "test.c"
        exe = Path(td) / "test"
        src.write_text(C_TEST, encoding="utf-8")
        cc = os.environ.get("CC", "clang")
        cmd = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
               f"-I{HEADER.parent}", str(src), "-o", str(exe)]
        subprocess.run(cmd, check=True)
        subprocess.run([str(exe)], check=True)

if __name__ == "__main__":
    main()
