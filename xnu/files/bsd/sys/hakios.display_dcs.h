/*
 * hakios.display_dcs.h - SDM845 DSI0 (6G v2.2.1) DCS 0x51 brightness helpers
 *
 * Hardware basis:
 * - Linux v6.6 drivers/gpu/drm/panel/panel-samsung-s6e3fc2x01.c:
 *     MIPI_DCS_SET_DISPLAY_BRIGHTNESS (0x51), 2-byte big-endian, max_brightness=1023 (0x3ff).
 * - Linux v6.6 dsi_cfg.h / dsi.xml.h:
 *     DSI0 base 0x0ae94000, DSI_6G_REG_SHIFT = 4, major=3, minor=0x20020001.
 * - fajita DT splash@9d400000 (size 0x2400000): command DMA page placed at last 4 KiB
 *     (boot_pa + 0x23ff000 = 0x9f7ff000), inside the bootloader-mapped splash region.
 */
#ifndef HAKIOS_DISPLAY_DCS_H
#define HAKIOS_DISPLAY_DCS_H

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HKDCS_DSI0_BASE           0x0ae94000ULL
#define HKDCS_DSI0_MAP_SIZE       0x4000u
#define HKDCS_DSI_6G_SHIFT        4u

/* Offsets from DSI0 base (already including DSI_6G_REG_SHIFT where applicable). */
#define HKDCS_REG_MINOR           0x000u
#define HKDCS_REG_CTRL            (HKDCS_DSI_6G_SHIFT + 0x000u)
#define HKDCS_REG_STATUS0         (HKDCS_DSI_6G_SHIFT + 0x004u)
#define HKDCS_REG_CMD_DMA_CTRL    (HKDCS_DSI_6G_SHIFT + 0x038u)
#define HKDCS_REG_DMA_BASE        (HKDCS_DSI_6G_SHIFT + 0x044u)
#define HKDCS_REG_DMA_LEN         (HKDCS_DSI_6G_SHIFT + 0x048u)
#define HKDCS_REG_ACK_ERR         (HKDCS_DSI_6G_SHIFT + 0x064u)
#define HKDCS_REG_RDBK0           (HKDCS_DSI_6G_SHIFT + 0x068u)
#define HKDCS_REG_RDBK1           (HKDCS_DSI_6G_SHIFT + 0x06cu)
#define HKDCS_REG_TRIG_CTRL       (HKDCS_DSI_6G_SHIFT + 0x080u)
#define HKDCS_REG_TRIG_DMA        (HKDCS_DSI_6G_SHIFT + 0x08cu)
#define HKDCS_REG_INTR_CTRL       (HKDCS_DSI_6G_SHIFT + 0x10cu)
#define HKDCS_REG_VERSION         (HKDCS_DSI_6G_SHIFT + 0x1f0u)

#define HKDCS_EXPECTED_MAJOR      3u
#define HKDCS_EXPECTED_MINOR      0x20020001u
#define HKDCS_CTRL_CMD_EN_MASK    0x5u   /* EN (bit 0) | CMD_MODE_EN (bit 2) */
#define HKDCS_TRIG_DMA_SW_MASK    0x7u
#define HKDCS_TRIG_DMA_SW_VAL     0x4u   /* trigger_sw */
#define HKDCS_INTR_MASK_KEEP      0x02220202u
#define HKDCS_INTR_CMD_DMA_DONE   0x1u

#define HKDCS_SPLASH_SIZE         0x02400000ULL
#define HKDCS_CMD_PAGE_OFFSET     0x023FF000ULL
#define HKDCS_CMD_PAGE_SIZE       0x1000ULL

#define HKDCS_LEVEL_MIN           2u
#define HKDCS_LEVEL_DEFAULT       512u
#define HKDCS_LEVEL_MAX           1023u
#define HKDCS_DMA_TIMEOUT_US      50000u

enum hkdcs_err {
	HKDCS_OK = 0,
	HKDCS_ERR_VERSION = 1,
	HKDCS_ERR_CTRL = 2,
	HKDCS_ERR_TRIG = 3,
	HKDCS_ERR_ADDR = 4,
	HKDCS_ERR_LEVEL = 5,
};

struct hkdcs_state {
	bool     enabled;
	bool     written;
	uint32_t initial_level;
	uint32_t current_level;
	uint32_t cmd_pa;
	uint32_t writes;
	uint32_t errors;
};

static inline int
hkdcs_compute_cmd_pa(uint64_t boot_pa, uint64_t splash_size, uint64_t *cmd_pa_out)
{
	if (boot_pa == 0 || cmd_pa_out == 0 || splash_size < HKDCS_CMD_PAGE_OFFSET + HKDCS_CMD_PAGE_SIZE) {
		return HKDCS_ERR_ADDR;
	}
	uint64_t pa = boot_pa + HKDCS_CMD_PAGE_OFFSET;
	if (pa + HKDCS_CMD_PAGE_SIZE > 0x100000000ULL) {
		return HKDCS_ERR_ADDR;
	}
	*cmd_pa_out = pa;
	return HKDCS_OK;
}

static inline int
hkdcs_validate_dsi0(uint32_t major, uint32_t minor, uint32_t ctrl, uint32_t trig_ctrl)
{
	if (major != HKDCS_EXPECTED_MAJOR || minor != HKDCS_EXPECTED_MINOR) {
		return HKDCS_ERR_VERSION;
	}
	if ((ctrl & HKDCS_CTRL_CMD_EN_MASK) != HKDCS_CTRL_CMD_EN_MASK) {
		return HKDCS_ERR_CTRL;
	}
	if ((trig_ctrl & HKDCS_TRIG_DMA_SW_MASK) != HKDCS_TRIG_DMA_SW_VAL) {
		return HKDCS_ERR_TRIG;
	}
	return HKDCS_OK;
}

static inline int
hkdcs_encode_brightness_51(uint32_t level, uint8_t pk[8])
{
	if (pk == 0 || level < HKDCS_LEVEL_MIN || level > HKDCS_LEVEL_MAX) {
		return HKDCS_ERR_LEVEL;
	}
	pk[0] = 3;                      /* word count: 0x51 + 2-byte big-endian DBV */
	pk[1] = 0;
	pk[2] = 0x39;                   /* MIPI_DSI_DCS_LONG_WRITE, VC 0 */
	pk[3] = 0xc0;                   /* last packet + long packet */
	pk[4] = 0x51;                   /* MIPI_DCS_SET_DISPLAY_BRIGHTNESS */
	pk[5] = (uint8_t)(level >> 8);
	pk[6] = (uint8_t)(level & 0xffu);
	pk[7] = 0xff;
	return HKDCS_OK;
}

static inline void
hkdcs_encode_read_52(uint8_t max_pk[4], uint8_t rd_pk[4])
{
	/* Set Maximum Return Packet Size = 2 bytes */
	max_pk[0] = 2;
	max_pk[1] = 0;
	max_pk[2] = 0x37;
	max_pk[3] = 0x80;
	/* DCS Read 0x52 (RDDISBV) with BTA (bit 5 = 0x20) + last (0x80) */
	rd_pk[0] = 0x52;
	rd_pk[1] = 0;
	rd_pk[2] = 0x06;
	rd_pk[3] = 0xa0;
}

static inline uint32_t
hkdcs_slider_to_level(float slider)
{
	if (slider <= 0.0f) return HKDCS_LEVEL_MIN;
	if (slider >= 1.0f) return HKDCS_LEVEL_MAX;
	float curved = slider * slider;
	uint32_t v = HKDCS_LEVEL_MIN + (uint32_t)(curved * (float)(HKDCS_LEVEL_MAX - HKDCS_LEVEL_MIN) + 0.5f);
	if (v < HKDCS_LEVEL_MIN) v = HKDCS_LEVEL_MIN;
	if (v > HKDCS_LEVEL_MAX) v = HKDCS_LEVEL_MAX;
	return v;
}

#ifdef __cplusplus
}
#endif

#endif /* HAKIOS_DISPLAY_DCS_H */
