/*
 * hakios.display_flip.h - SDM845 DPU 4.0 command-mode splash double-buffer flip
 *
 * Pure C helpers shared by MiniIOMobileFramebuffer.cpp and host ASan/UBSan tests.
 * Hardware constants verified against Linux v6.6 (dpu_4_0_sdm845.h, dpu_hw_ctl.c,
 * dpu_hw_sspp.c), fajita DT (splash@9d400000, size 0x2400000), and hardware
 * diagnostics (logs/221106-run.log, logs/235410-timeline).
 */
#ifndef HAKIOS_DISPLAY_FLIP_H
#define HAKIOS_DISPLAY_FLIP_H

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HKDF_MDSS_BASE           0x0ae00000ULL
#define HKDF_MDSS_MAP_SIZE       0x10000u
#define HKDF_MDSS_HW_VERSION     0x40000001u

/* Offsets relative to MDSS base (0x0ae00000). MDP = MDSS + 0x1000. */
#define HKDF_CTL0_OFF            0x2000u
#define HKDF_CTL_LM0_OFF         0x00u
#define HKDF_CTL_TOP_OFF         0x14u
#define HKDF_CTL_FLUSH_OFF       0x18u
#define HKDF_CTL_FLUSH_VIG0      1u

#define HKDF_VIG0_OFF            0x5000u
#define HKDF_VIG_SRC_SIZE_OFF    0x00u
#define HKDF_VIG_SRC0_ADDR_OFF   0x14u
#define HKDF_VIG_SRC_YSTRIDE_OFF 0x24u

/* Observed fajita command-mode route: CTL0 -> LM0 -> PP0 -> DSI0 (logs/221106-run.log). */
#define HKDF_EXPECTED_CTL0_TOP   0x00020020u
#define HKDF_EXPECTED_CTL0_LM0   0x01000005u

/* fajita DT splash@9d400000 reserved region is 36 MiB (0x2400000). */
#define HKDF_SPLASH_SIZE         0x02400000ULL
#define HKDF_SLOT1_OFFSET        0x00A00000ULL
#define HKDF_FLUSH_TIMEOUT_US    50000u

enum hkdf_err {
	HKDF_OK = 0,
	HKDF_ERR_LAYOUT = 1,
	HKDF_ERR_HW_VER = 2,
	HKDF_ERR_ROUTE = 3,
	HKDF_ERR_PIPE_GEOM = 4,
	HKDF_ERR_PIPE_ADDR = 5,
	HKDF_ERR_FLUSH_BUSY = 6,
};

struct hkdf_state {
	bool     enabled;
	bool     faulted;
	bool     restored;
	uint32_t active_slot;
	uint32_t pending_slot;
	bool     drawing_back;
	uint32_t boot_pa;
	uint32_t slot_pa[2];
	uint64_t fb_bytes;
	uint64_t flips;
	uint64_t waits;
	uint64_t wait_total_us;
	uint32_t wait_max_us;
	uint32_t timeouts;
};

struct hkdf_latch_sample {
	uint64_t counter_us;
	int64_t  uptime_us;
	uint32_t readback_pa;
	uint32_t expected_pa;
};

struct hkdf_first_latch {
	struct hkdf_latch_sample sample;
	bool ready;
};

static inline const struct hkdf_latch_sample *
hkdf_read_first_latch(const struct hkdf_first_latch *first)
{
	return __atomic_load_n(&first->ready, __ATOMIC_ACQUIRE) ? &first->sample : 0;
}

/* The presenter publishes once. Loader return can stop it between field stores. */
static inline void
hkdf_record_first_latch(struct hkdf_first_latch *first, const struct hkdf_latch_sample *sample)
{
	if (!__atomic_load_n(&first->ready, __ATOMIC_RELAXED)) {
		first->sample = *sample;
		__atomic_store_n(&first->ready, true, __ATOMIC_RELEASE);
	}
}

static inline int
hkdf_compute_slot1_pa(uint64_t boot_pa, uint32_t panel_w, uint32_t panel_h,
    uint32_t row_bytes, uint64_t splash_size, uint64_t *slot1_pa_out,
    uint64_t *fb_bytes_out)
{
	if (boot_pa == 0 || panel_w == 0 || panel_h == 0 || row_bytes == 0 ||
	    slot1_pa_out == 0 || fb_bytes_out == 0) {
		return HKDF_ERR_LAYOUT;
	}
	if ((uint64_t)panel_w * 4ULL > (uint64_t)row_bytes) {
		return HKDF_ERR_LAYOUT;
	}
	uint64_t fb_bytes = (uint64_t)row_bytes * (uint64_t)panel_h;
	if (fb_bytes == 0 || fb_bytes > HKDF_SLOT1_OFFSET) {
		return HKDF_ERR_LAYOUT;
	}
	if (HKDF_SLOT1_OFFSET + fb_bytes > splash_size) {
		return HKDF_ERR_LAYOUT;
	}
	/* DPU SRC0_ADDR is a 32-bit register; both buffers must stay below 4 GiB. */
	if (boot_pa > 0xFFFFFFFFULL - splash_size) {
		return HKDF_ERR_LAYOUT;
	}
	*slot1_pa_out = boot_pa + HKDF_SLOT1_OFFSET;
	*fb_bytes_out = fb_bytes;
	return HKDF_OK;
}

static inline int
hkdf_validate_hw(uint32_t hw_ver, uint32_t ctl_top, uint32_t ctl_lm0,
    uint32_t ctl_flush, uint32_t vig_size, uint32_t vig_stride,
    uint32_t vig_addr, uint32_t panel_w, uint32_t panel_h,
    uint32_t row_bytes, uint32_t boot_pa)
{
	if (hw_ver != HKDF_MDSS_HW_VERSION) {
		return HKDF_ERR_HW_VER;
	}
	if (ctl_top != HKDF_EXPECTED_CTL0_TOP || ctl_lm0 != HKDF_EXPECTED_CTL0_LM0) {
		return HKDF_ERR_ROUTE;
	}
	uint32_t expected_size = (panel_h << 16) | (panel_w & 0xFFFFu);
	if (vig_size != expected_size || vig_stride != row_bytes) {
		return HKDF_ERR_PIPE_GEOM;
	}
	if (vig_addr != boot_pa) {
		return HKDF_ERR_PIPE_ADDR;
	}
	if ((ctl_flush & HKDF_CTL_FLUSH_VIG0) != 0) {
		return HKDF_ERR_FLUSH_BUSY;
	}
	return HKDF_OK;
}

static inline void
hkdf_init_state(struct hkdf_state *st, uint32_t boot_pa, uint32_t slot1_pa,
    uint64_t fb_bytes)
{
	st->enabled = true;
	st->faulted = false;
	st->restored = false;
	st->active_slot = 0;
	st->pending_slot = 0;
	st->drawing_back = false;
	st->boot_pa = boot_pa;
	st->slot_pa[0] = boot_pa;
	st->slot_pa[1] = slot1_pa;
	st->fb_bytes = fb_bytes;
	st->flips = 0;
	st->waits = 0;
	st->wait_total_us = 0;
	st->wait_max_us = 0;
	st->timeouts = 0;
}

static inline uint32_t
hkdf_back_slot(const struct hkdf_state *st)
{
	return st->active_slot ^ 1u;
}

static inline bool
hkdf_begin_frame(struct hkdf_state *st, bool prev_flush_cleared, uint32_t waited_us)
{
	if (!st->enabled || st->faulted) {
		return false;
	}
	if (waited_us > 0) {
		st->waits++;
		st->wait_total_us += waited_us;
		if (waited_us > st->wait_max_us) {
			st->wait_max_us = waited_us;
		}
	}
	if (!prev_flush_cleared) {
		st->timeouts++;
		st->faulted = true;
		st->enabled = false;
		st->drawing_back = false;
		return false;
	}
	st->pending_slot = hkdf_back_slot(st);
	st->drawing_back = true;
	return true;
}

static inline bool
hkdf_commit_frame(struct hkdf_state *st, bool valid_frame, uint32_t *next_pa_out)
{
	if (!st->drawing_back) {
		return false;
	}
	st->drawing_back = false;
	if (!valid_frame || !st->enabled || st->faulted || next_pa_out == 0) {
		return false;
	}
	uint32_t slot = st->pending_slot & 1u;
	st->active_slot = slot;
	st->flips++;
	*next_pa_out = st->slot_pa[slot];
	return true;
}

static inline bool
hkdf_mark_quiesce(struct hkdf_state *st, uint32_t *restore_pa_out)
{
	bool had_activity = st->enabled || st->flips > 0 || st->active_slot != 0;
	st->enabled = false;
	st->drawing_back = false;
	if (!had_activity || st->boot_pa == 0 || restore_pa_out == 0) {
		return false;
	}
	*restore_pa_out = st->boot_pa;
	st->restored = false;
	return true;
}

static inline bool
hkdf_verify_restore(struct hkdf_state *st, uint32_t src_addr, uint32_t ctl_flush)
{
	st->restored = st->boot_pa != 0 && src_addr == st->boot_pa &&
	    (ctl_flush & HKDF_CTL_FLUSH_VIG0) == 0;
	if (st->restored) {
		st->active_slot = 0;
	}
	return st->restored;
}

#ifdef __cplusplus
}
#endif

#endif /* HAKIOS_DISPLAY_FLIP_H */
