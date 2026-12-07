#!/usr/bin/env python3
"""Host ASan/UBSan pixel-equivalence test for xnu/files/bsd/sys/hakios.display_rows.h."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent
HEADER = ROOT / "xnu/files/bsd/sys/hakios.display_rows.h"

C_TEST = r'''
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "hakios.display_rows.h"

#define W 64
#define H 128
#define STRIDE (W * 4)

static void copy_rows(uint8_t *dst, const uint8_t *src, int32_t y0, int32_t y1) {
    for (int32_t y = y0; y < y1; y++) {
        memcpy(dst + (size_t)y * STRIDE, src + (size_t)y * STRIDE, STRIDE);
    }
}

static void test_dual_buffer_pixel_equivalence(void) {
    struct hkdr_state st;
    memset(&st, 0, sizeof(st));

    uint8_t src[H * STRIDE];
    uint8_t slot[2][H * STRIDE];
    memset(src, 0x11, sizeof(src));
    memset(slot, 0xee, sizeof(slot));

    struct hkdr_geom_key key = {
        .pixel_format = 0x42475241u, /* BGRA */
        .stride = STRIDE,
        .sx = 0, .sy = 0, .sw = W, .sh = H,
        .px0 = 0, .py0 = 0, .px1 = W, .py1 = H,
        .ry0 = 0, .ry1 = H,
        .filter = 1, .unscaled = 1,
    };

    uint32_t active = 0;
    uint64_t now_us = 100000;
    int32_t y0 = 0, y1 = 0;

    /* Frame 0: initial full draw into back slot 1 */
    uint32_t back = active ^ 1u;
    enum hkdr_action act = hkdr_evaluate(&st, src, &key, back, true, now_us, &y0, &y1);
    assert(act == HKDR_FULL && y0 == 0 && y1 == H);
    copy_rows(slot[back], src, y0, y1);
    active = back;
    assert(memcmp(slot[active], src, sizeof(src)) == 0);

    /* Frame 1: unchanged -> HKDR_SKIP, active stays 1 and matches src */
    now_us += 16667;
    back = active ^ 1u;
    act = hkdr_evaluate(&st, src, &key, back, true, now_us, &y0, &y1);
    assert(act == HKDR_SKIP);
    assert(memcmp(slot[active], src, sizeof(src)) == 0);

    /* Frame 2: modify row 20 -> slot 0 had old seq, so full draw into slot 0 */
    now_us += 16667;
    memset(src + 20 * STRIDE, 0x22, STRIDE);
    back = active ^ 1u;
    act = hkdr_evaluate(&st, src, &key, back, true, now_us, &y0, &y1);
    assert(act == HKDR_FULL);
    copy_rows(slot[back], src, y0, y1);
    active = back;
    assert(memcmp(slot[active], src, sizeof(src)) == 0);

    /* Frame 3: modify row 30 -> partial draw into slot 1, must cover row 20..30+margin! */
    now_us += 16667;
    memset(src + 30 * STRIDE, 0x33, STRIDE);
    back = active ^ 1u;
    act = hkdr_evaluate(&st, src, &key, back, true, now_us, &y0, &y1);
    /* Since frame 2 drew full into slot 0 while slot 1 still had row 20 = 0x11,
     * wait: slot 1's seq == all_changed_seq from frame 0, and frame 2 did NOT bump all_changed_seq!
     * Let's verify: slot 1 had row 20 = 0x11; if frame 2 didn't record prev_band because frame 2 took
     * the slot_seq < all_changed_seq full path, WOULD slot 1 miss row 20?! */
    copy_rows(slot[back], src, y0, y1);
    active = back;
    if (memcmp(slot[active], src, sizeof(src)) != 0) {
        fprintf(stderr, "FAIL: stale row detected in dual-buffer slot %u (y0=%d y1=%d)\n", active, y0, y1);
        abort();
    }

    /* 200 random partial/unchanged/format-change frames */
    unsigned seed = 0x12345678u;
    for (int f = 0; f < 200; f++) {
        now_us += 16667;
        seed = seed * 1664525u + 1013904223u;
        int mode = seed % 5;
        if (mode == 0) {
            /* unchanged */
        } else if (mode == 1 || mode == 2) {
            /* small dirty band */
            int r = (seed >> 8) % H;
            int len = 1 + ((seed >> 16) % 6);
            if (r + len > H) len = H - r;
            for (int k = 0; k < len; k++) {
                memset(src + (r + k) * STRIDE, (uint8_t)(f + k + 1), STRIDE);
            }
        } else if (mode == 3) {
            /* full screen change (tests anim bypass too) */
            memset(src, (uint8_t)(f ^ 0x5a), sizeof(src));
        } else {
            /* pixel format toggle BGRA <-> l10r with identical bytes */
            key.pixel_format = (key.pixel_format == 0x42475241u) ? 0x6c313072u : 0x42475241u;
        }
        /* Poison trailing struct padding bytes AND alternate surface stride (e.g. 3008 vs 3072)
         * across frames to verify hkdr_key_equal ignores both padding and source row stride. */
        uint32_t alt_stride = (f & 1) ? (STRIDE + 64u) : STRIDE;
        static uint8_t src_alt[H * (STRIDE + 64)];
        for (int r = 0; r < H; r++) {
            memcpy(src_alt + r * alt_stride, src + r * STRIDE, STRIDE);
        }
        struct hkdr_geom_key padded;
        memset(&padded, (int)(0xA5 ^ f), sizeof(padded));
        padded.pixel_format = key.pixel_format;
        padded.stride = alt_stride;
        padded.sx = key.sx; padded.sy = key.sy; padded.sw = key.sw; padded.sh = key.sh;
        padded.px0 = key.px0; padded.py0 = key.py0; padded.px1 = key.px1; padded.py1 = key.py1;
        padded.ry0 = key.ry0; padded.ry1 = key.ry1;
        padded.filter = key.filter; padded.unscaled = key.unscaled;

        back = active ^ 1u;
        act = hkdr_evaluate(&st, src_alt, &padded, back, true, now_us, &y0, &y1);
        if (act != HKDR_SKIP) {
            copy_rows(slot[back], src, y0, y1);
            active = back;
        }
        assert(memcmp(slot[active], src, sizeof(src)) == 0);
    }

    assert(st.skipped > 0 && st.partial > 0 && st.full > 0 && st.hash_skipped > 0);
    printf("PASS: display-rows-test (frames=%llu skipped=%llu partial=%llu full=%llu hash_skipped=%llu key_chg=%llu catchup=%llu span=%llu, 0 pixel diffs)\n",
        (unsigned long long)st.frames, (unsigned long long)st.skipped,
        (unsigned long long)st.partial, (unsigned long long)st.full,
        (unsigned long long)st.hash_skipped, (unsigned long long)st.key_changes,
        (unsigned long long)st.slot_catchups, (unsigned long long)st.full_span);
}

int main(void) {
    test_dual_buffer_pixel_equivalence();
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
