#!/usr/bin/env python3
"""Host ASan/UBSan test for Fajita rear IMX519 C-PHY sensor & CAMSS C-PHY 3-trio."""
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "devices/fajita/drivers/camera"

TEST = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "hakios.camera_imx519.h"
#include "hakios.camera_camss845.h"

/* ---- Mock CCI bus 0 (tracks slave 0x1a register memory & group hold) ---- */
static struct {
    uint32_t cci[0x1000];
    uint8_t sensor[0x10000];
    uint16_t chip_id_le;
    uint32_t slave;
    uint32_t fifo_word;
    unsigned fifo_level;
    unsigned writes;
    unsigned hold_starts, hold_ends;
    uint32_t q[16];
    unsigned qn;
} cci_m;

static void cci_reset_mock(uint16_t id_le)
{
    memset(&cci_m, 0, sizeof(cci_m));
    cci_m.chip_id_le = id_le;
    cci_m.cci[0x004 / 4] = 0x10060000u; /* HW version */
}

static int mock_cci_r(void *ctx, uint32_t off, uint32_t *v)
{
    (void)ctx;
    if (off == 0x0c0cu) { *v = (1u << 24) | (1u << 25) | (1u << 4) | 1u; return 0; }
    if (off == 0x0304u || off == 0x0404u) { *v = cci_m.qn; return 0; }
    if (off == 0x011cu) { *v = cci_m.fifo_level; return 0; }
    if (off == 0x0118u) {
        *v = cci_m.fifo_word;
        if (cci_m.fifo_level) cci_m.fifo_level--;
        return 0;
    }
    *v = (off < sizeof(cci_m.cci)) ? cci_m.cci[off / 4] : 0;
    return 0;
}

static int mock_cci_w(void *ctx, uint32_t off, uint32_t v)
{
    (void)ctx;
    if (off < sizeof(cci_m.cci)) cci_m.cci[off / 4] = v;
    if (off == 0x0310u || off == 0x0410u) {
        if (cci_m.qn < 16) cci_m.q[cci_m.qn++] = v;
    }
    if (off == 0x0008u && (v & 3u)) { /* CCI_START */
        for (unsigned i = 0; i < cci_m.qn; ++i) {
            uint32_t w = cci_m.q[i];
            unsigned cmd = w & 0xfu;
            if (cmd == 1u) { /* SET_PARAM */
                cci_m.slave = (w >> 4) & 0x7fu;
            } else if (cmd == 9u) { /* WRITE */
                unsigned len = (w >> 4) & 0xfu;
                uint16_t reg = (uint16_t)((((w >> 8) & 0xffu) << 8) | ((w >> 16) & 0xffu));
                if (cci_m.slave == FAJITA_IMX519_SLAVE) {
                    if (len == 3u) {
                        uint8_t val = (uint8_t)((w >> 24) & 0xffu);
                        cci_m.sensor[reg] = val;
                        cci_m.writes++;
                        if (reg == 0x0104u && val == 1u) cci_m.hold_starts++;
                        if (reg == 0x0104u && val == 0u) cci_m.hold_ends++;
                    } else if (len == 4u && i + 1 < cci_m.qn) {
                        uint8_t vh = (uint8_t)((w >> 24) & 0xffu);
                        uint8_t vl = (uint8_t)(cci_m.q[++i] & 0xffu);
                        cci_m.sensor[reg] = vh;
                        cci_m.sensor[reg + 1] = vl;
                        cci_m.writes++;
                    }
                }
            } else if (cmd == 10u) { /* READ (0x2a) */
                if (cci_m.slave == FAJITA_IMX519_SLAVE) {
                    cci_m.fifo_word = ((uint32_t)cci_m.chip_id_le) << 8;
                    cci_m.fifo_level = 1;
                } else {
                    cci_m.fifo_word = 0;
                    cci_m.fifo_level = 1;
                }
            }
        }
        cci_m.qn = 0;
    }
    return 0;
}

static void mock_sleep(void *ctx, uint32_t us) { (void)ctx; (void)us; }

/* ---- Mock CAMSS (CSIPHY0 + CSID0 + VFE0) ---- */
static struct {
    uint32_t phy[0x1000 / 4];
    uint32_t csid[0x1000 / 4];
    uint32_t vfe[0x4000 / 4];
    unsigned phy_writes, csid_writes, vfe_writes;
} cam_m;

static int mock_cam_r(void *ctx, unsigned b, uint32_t off, uint32_t *v)
{
    (void)ctx;
    if (b == FC_CSIPHY2) { *v = cam_m.phy[off / 4]; return 0; }
    if (b == FC_CSID0) {
        if (off == 0x070u) { *v = 1u; return 0; } /* reset done */
        *v = cam_m.csid[off / 4]; return 0;
    }
    if (b == FC_VFE0) {
        if (off == 0x06cu && (cam_m.vfe[0x018 / 4] == 0x3f9fu)) {
            *v = cam_m.vfe[0x06c / 4] | 0x80000000u;
            return 0;
        }
        *v = cam_m.vfe[off / 4]; return 0;
    }
    return -1;
}

static int mock_cam_w(void *ctx, unsigned b, uint32_t off, uint32_t v)
{
    (void)ctx;
    if (b == FC_CSIPHY2) { cam_m.phy[off / 4] = v; cam_m.phy_writes++; return 0; }
    if (b == FC_CSID0) {
        cam_m.csid[off / 4] = v; cam_m.csid_writes++;
        if (off == 0x028u) cam_m.csid[0x020 / 4] &= ~v;
        if (off == 0x048u) cam_m.csid[0x040 / 4] &= ~v;
        return 0;
    }
    if (b == FC_VFE0) {
        cam_m.vfe[off / 4] = v; cam_m.vfe_writes++;
        if (off == 0x064u) cam_m.vfe[0x06c / 4] &= ~v;
        if (off == 0x2054u) cam_m.vfe[0x2060 / 4] &= ~v;
        return 0;
    }
    return -1;
}

int main(void)
{
    unsigned cases = 0;
    struct fajita_cci cci = {0};
    struct fajita_cci_io cio = { NULL, mock_cci_r, mock_cci_w, mock_sleep };

    /* 1. Reject NULL / unopened / wrong chip ID */
    assert(fajita_imx519_configure(NULL) == FC_INVALID); ++cases;
    assert(fajita_imx519_configure(&cci) == FC_INVALID); ++cases;
    cci_reset_mock(0x7103u); /* IMX371 ID on IMX519 addr -> must reject */
    assert(fajita_cci_open(&cci, &cio) == FC_OK);
    assert(fajita_imx519_configure(&cci) == FC_ID); ++cases;
    assert(fajita_cci_close(&cci) == FC_OK);

    /* 2. Valid IMX519 configure: 272 common + 28 cphy + 23 mode + 5 ctrls = 328 writes */
    cci_reset_mock(FAJITA_IMX519_CHIP_ID_LE);
    assert(fajita_cci_open(&cci, &cio) == FC_OK);
    assert(fajita_imx519_configure(&cci) == FC_OK); ++cases;
    assert(cci_m.writes == 328u); ++cases;
    assert(cci_m.sensor[0x0136] == 0x18u && cci_m.sensor[0x0137] == 0x00u); ++cases;
    assert(cci_m.sensor[0x0111] == 0x03u); /* C-PHY */ ++cases;
    assert(cci_m.sensor[0x0114] == 0x02u); /* 3-trio */ ++cases;
    assert(cci_m.sensor[0x0820] == 0x0cu && cci_m.sensor[0x0821] == 0xe4u); ++cases;
    assert(cci_m.sensor[0x0822] == 0x00u && cci_m.sensor[0x0823] == 0x00u); ++cases;
    assert(cci_m.sensor[0x0342] == 0x24u && cci_m.sensor[0x0343] == 0x12u); ++cases;
    assert(cci_m.sensor[0x0340] == 0x09u && cci_m.sensor[0x0341] == 0xacu); ++cases;
    assert(cci_m.sensor[0x034c] == 0x09u && cci_m.sensor[0x034d] == 0x18u); /* 2328 */ ++cases;
    assert(cci_m.sensor[0x034e] == 0x06u && cci_m.sensor[0x034f] == 0xd4u); /* 1748 */ ++cases;
    assert(cci_m.sensor[0x0101] == 0x00u); /* RGGB */ ++cases;

    /* 3. Stream on/off */
    assert(fajita_imx519_stream(&cci, 1) == FC_OK && cci_m.sensor[0x0100] == 1u); ++cases;
    assert(fajita_imx519_stream(&cci, 0) == FC_OK && cci_m.sensor[0x0100] == 0u); ++cases;

    /* 4. Exposure & Sony 1024-base gain clamping + group hold */
    assert(fajita_imx519_set_exposure(&cci, 1u, 100u) == FC_OK); ++cases;
    assert(((cci_m.sensor[0x0340] << 8) | cci_m.sensor[0x0341]) == 2476u); ++cases;
    assert(((cci_m.sensor[0x0202] << 8) | cci_m.sensor[0x0203]) == 20u); ++cases;
    assert(((cci_m.sensor[0x0204] << 8) | cci_m.sensor[0x0205]) == 0u); ++cases;
    assert(cci_m.hold_starts == 1u && cci_m.hold_ends == 1u); ++cases;

    assert(fajita_imx519_set_exposure(&cci, 3000u, 512u) == FC_OK); ++cases;
    assert(((cci_m.sensor[0x0340] << 8) | cci_m.sensor[0x0341]) == 3032u); ++cases;
    assert(((cci_m.sensor[0x0202] << 8) | cci_m.sensor[0x0203]) == 3000u); ++cases;
    assert(((cci_m.sensor[0x0204] << 8) | cci_m.sensor[0x0205]) == 512u); ++cases;

    assert(fajita_imx519_set_exposure(&cci, 70000u, 9999u) == FC_OK); ++cases;
    assert(((cci_m.sensor[0x0340] << 8) | cci_m.sensor[0x0341]) == 65500u); ++cases;
    assert(((cci_m.sensor[0x0202] << 8) | cci_m.sensor[0x0203]) == 65468u); ++cases;
    assert(((cci_m.sensor[0x0204] << 8) | cci_m.sensor[0x0205]) == 960u); ++cases;
    assert(cci_m.hold_starts == 3u && cci_m.hold_ends == 3u); ++cases;
    assert(fajita_cci_close(&cci) == FC_OK);

    /* 5. CAMSS C-PHY 3-trio arm / wait / rearm / stop */
    memset(&cam_m, 0, sizeof(cam_m));
    struct fajita_camss camss = {0};
    struct fajita_cam_io camio = { NULL, mock_cam_r, mock_cam_w, mock_sleep };
    struct fajita_raw_format bad_fmt = { 4656, 3456, 5824, 5824u * 3456u, FC_RAW10_CSI2, FC_BAYER_BGGR };
    assert(fajita_camss_arm_cphy(&camss, &camio, &bad_fmt, 0x20000000u, bad_fmt.bytes) == FC_INVALID); ++cases;

    struct fajita_raw_format fmt = {
        FAJITA_IMX519_WIDTH, FAJITA_IMX519_HEIGHT,
        FAJITA_IMX519_STRIDE, FAJITA_IMX519_BYTES,
        FC_RAW10_CSI2, FC_BAYER_RGGB
    };
    assert(fajita_camss_arm_cphy(&camss, &camio, &fmt, 0x20000000u, fmt.bytes) == FC_OK); ++cases;
    assert(cam_m.phy[0x814 / 4] == 0x2au); ++cases;
    assert(cam_m.phy[0x818 / 4] == 1u && cam_m.phy[0x81c / 4] == 2u); ++cases;
    for (unsigned t = 0; t < 3; ++t) {
        uint32_t base = 0x100u + t * 0x200u;
        assert(cam_m.phy[(base + 0x0cu) / 4] == 0x0fu); /* settle_cnt=15 */
        assert(cam_m.phy[(base + 0x5cu) / 4] == 0x43u);
        assert(cam_m.phy[(base + 0xdcu) / 4] == 0x51u);
        ++cases;
    }
    assert(cam_m.csid[0x100 / 4] == 0x01032102u); /* C-PHY, CSIPHY0, 3 trios */ ++cases;
    assert(cam_m.csid[0x300 / 4] == 0x802bf007u); ++cases;
    assert(cam_m.vfe[0x2214 / 4] == 0x20000000u); ++cases;
    assert(cam_m.vfe[0x2258 / 4] == FAJITA_IMX519_BYTES); ++cases;
    assert(cam_m.vfe[0x2208 / 4] == 3u); ++cases;

    /* Simulate WM0 + SOF/EOF completion with UNMAPPED_VC_DT (bit 22) tolerated */
    cam_m.csid[0x020 / 4] = (1u << 22);
    cam_m.csid[0x040 / 4] = 0x1200u;
    cam_m.vfe[0x018 / 4] = 0;
    cam_m.vfe[0x06c / 4] = (1u << 9);
    cam_m.vfe[0x2060 / 4] = 1u;
    assert(fajita_camss_wait_wm(&camss, 1000u) == FC_OK); ++cases;
    assert(fajita_camss_rearm_wm(&camss, 0x20000000u, fmt.bytes) == FC_OK); ++cases;
    assert(cam_m.csid[0x040 / 4] == 0u && cam_m.vfe[0x2060 / 4] == 0u && cam_m.vfe[0x2068 / 4] == 1u); ++cases;
    assert(fajita_camss_stop(&camss) == FC_OK); ++cases;
    assert(cam_m.phy[0x814 / 4] == 0u && cam_m.phy[0x818 / 4] == 0u); ++cases;

    printf("IMX519+CPHY: %u host cases passed; NO real DMA or phone validation\n", cases);
    return 0;
}
'''


def main():
    with tempfile.TemporaryDirectory(prefix="hakios-imx519-host-") as td:
        tmp = Path(td)
        (tmp / "test.c").write_text(TEST, encoding="utf-8")
        exe = tmp / "imx519-test"
        cmd = [
            os.environ.get("CC", "clang"), "-std=c11", "-g", "-O1",
            "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
            "-fno-omit-frame-pointer", "-I", str(DIR),
            str(DIR / "hakios.camera_imx371.c"),
            str(DIR / "hakios.camera_imx519.c"),
            str(DIR / "hakios.camera_camss845.c"),
            str(tmp / "test.c"), "-o", str(exe),
        ]
        subprocess.run(cmd, check=True, cwd=tmp)
        subprocess.run([str(exe)], check=True, cwd=tmp)


if __name__ == "__main__":
    main()
