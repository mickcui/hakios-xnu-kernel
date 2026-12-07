/*
 * hakios.cpufreq_gov.h - Pure-C load-based dynamic CPU frequency governor helper
 *
 * Shared by drivers/power/hakios.cpufreq.c (cpufreq=2) and host ASan/UBSan tests.
 * Uses fast ramp-up on load spikes (>=55% -> top row) and hysteresis ramp-down
 * on sustained idle (<25% for 4 consecutive 50 ms ticks -> smooth step down to
 * floor row ~1/3 of the frequency table) to reduce idle heat without hurting
 * interactive responsiveness.
 */
#ifndef HAKIOS_CPUFREQ_GOV_H
#define HAKIOS_CPUFREQ_GOV_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HKCG_HIGH_BUSY_PCT     55u
#define HKCG_MID_BUSY_PCT      25u
#define HKCG_IDLE_HOLD_TICKS   4u

static inline uint32_t
hkcg_choose_row(uint32_t cur_row, uint32_t num_rows, uint32_t busy_pct, uint32_t *low_streak)
{
	if (num_rows <= 1u) {
		if (low_streak) *low_streak = 0;
		return 0u;
	}
	uint32_t top = num_rows - 1u;
	uint32_t mid = (top * 2u) / 3u;
	uint32_t floor_row = top / 3u;
	if (cur_row > top) cur_row = top;

	if (busy_pct >= HKCG_HIGH_BUSY_PCT) {
		if (low_streak) *low_streak = 0;
		return top;
	}
	if (busy_pct >= HKCG_MID_BUSY_PCT) {
		if (low_streak) *low_streak = 0;
		return cur_row < mid ? mid : cur_row;
	}
	/* Low load: hold for HKCG_IDLE_HOLD_TICKS before stepping down */
	if (low_streak) {
		if (*low_streak < HKCG_IDLE_HOLD_TICKS) {
			(*low_streak)++;
			return cur_row;
		}
	}
	if (cur_row > floor_row) {
		uint32_t step = (cur_row - floor_row + 1u) / 2u;
		return cur_row - step;
	}
	return floor_row;
}

#ifdef __cplusplus
}
#endif

#endif /* HAKIOS_CPUFREQ_GOV_H */
