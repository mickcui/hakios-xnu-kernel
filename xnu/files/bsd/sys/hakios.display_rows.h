/*
 * hakios.display_rows.h - Four-way scalar FNV-1a row hashing and dual-buffer dirty band tracker
 *
 * Pure C helpers shared by MiniIOMobileFramebuffer.cpp and host ASan/UBSan tests.
 * Designed for fb_flip=2 dual-buffer safety:
 * - Unchanged frames return HKDR_SKIP (keep current active scanout slot untouched).
 * - Partial updates on a back buffer draw the union of the current dirty band and
 *   the previous frame's dirty band (so the back slot never retains stale rows from
 *   two frames ago).
 * - Geometry, stride, filter, pixelFormat, multi-layer, or clear changes bump
 *   all_changed_seq so both slots get a full redraw before partial mode resumes.
 * - Sustained full-screen animations (>90% rows changed twice within 25 ms) skip
 *   hashing for 6 consecutive frames to avoid wasted hash CPU.
 */
#ifndef HAKIOS_DISPLAY_ROWS_H
#define HAKIOS_DISPLAY_ROWS_H

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HKDR_MAX_SRC_ROWS    4096u
#define HKDR_FNV_OFFSET      0xcbf29ce484222325ULL
#define HKDR_FNV_PRIME       0x100000001b3ULL
#define HKDR_SKIP_ANIM_RUNS  6u
#define HKDR_ANIM_GAP_US     40000ULL

enum hkdr_action {
	HKDR_FULL = 0,     /* draw entire layer [ry0, ry1) */
	HKDR_PARTIAL = 1,  /* draw dirty panel row range [draw_y0, draw_y1) */
	HKDR_SKIP = 2,     /* source unchanged vs currently displayed frame; skip draw & flip */
};

struct hkdr_geom_key {
	uint32_t pixel_format;
	uint32_t stride;
	int32_t  sx, sy, sw, sh;
	int32_t  px0, py0, px1, py1;
	int32_t  ry0, ry1;
	uint8_t  filter;
	uint8_t  unscaled;
};

struct hkdr_state {
	bool                 initialized;
	struct hkdr_geom_key last_key;
	uint32_t             src_rows;
	uint64_t             row_hash[HKDR_MAX_SRC_ROWS];
	uint64_t             all_changed_seq;
	uint64_t             slot_seq[2];
	bool                 prev_band_valid;
	int32_t              prev_y0, prev_y1;
	uint32_t             full_streak;
	uint32_t             hash_skip_left;
	uint64_t             last_full_us;
	/* Telemetry */
	uint64_t             frames;
	uint64_t             skipped;
	uint64_t             partial;
	uint64_t             full;
	uint64_t             hash_skipped;
	uint64_t             rows_drawn;
	uint64_t             key_changes;
	uint64_t             slot_catchups;
	uint64_t             full_span;
};

static inline bool
hkdr_key_equal(const struct hkdr_geom_key *a, const struct hkdr_geom_key *b)
{
	/* Note: stride is intentionally excluded from equality because backboardd
	 * alternates default surface (stride=3008) and GPU-aligned surface (stride=3072)
	 * with identical visible sw*4 row pixels and output geometry. */
	return a->pixel_format == b->pixel_format &&
	    a->sx == b->sx && a->sy == b->sy &&
	    a->sw == b->sw && a->sh == b->sh &&
	    a->px0 == b->px0 && a->py0 == b->py0 &&
	    a->px1 == b->px1 && a->py1 == b->py1 &&
	    a->ry0 == b->ry0 && a->ry1 == b->ry1 &&
	    a->filter == b->filter && a->unscaled == b->unscaled;
}

/* Four-way scalar 64-bit FNV-1a: avoids ARM64 NEON<->GPR transfer penalties. */
static inline uint64_t
hkdr_hash_row(const uint8_t *row, uint32_t bytes)
{
	uint64_t h0 = HKDR_FNV_OFFSET ^ 0x01ULL;
	uint64_t h1 = HKDR_FNV_OFFSET ^ 0x02ULL;
	uint64_t h2 = HKDR_FNV_OFFSET ^ 0x03ULL;
	uint64_t h3 = HKDR_FNV_OFFSET ^ 0x04ULL;
	uint32_t i = 0;

	while (i + 32u <= bytes) {
		uint64_t w0, w1, w2, w3;
		memcpy(&w0, row + i, 8);
		memcpy(&w1, row + i + 8, 8);
		memcpy(&w2, row + i + 16, 8);
		memcpy(&w3, row + i + 24, 8);
		h0 = (h0 ^ w0) * HKDR_FNV_PRIME;
		h1 = (h1 ^ w1) * HKDR_FNV_PRIME;
		h2 = (h2 ^ w2) * HKDR_FNV_PRIME;
		h3 = (h3 ^ w3) * HKDR_FNV_PRIME;
		i += 32u;
	}
	while (i + 8u <= bytes) {
		uint64_t w;
		memcpy(&w, row + i, 8);
		h0 = (h0 ^ w) * HKDR_FNV_PRIME;
		i += 8u;
	}
	while (i < bytes) {
		h1 = (h1 ^ (uint64_t)row[i]) * HKDR_FNV_PRIME;
		i++;
	}
	uint64_t h = h0 ^ (h1 * 0x9e3779b97f4a7c15ULL) ^ (h2 * 0xbf58476d1ce4e5b9ULL) ^ (h3 * 0x94d049bb133111ebULL);
	return h ^ (h >> 33);
}

static inline void
hkdr_invalidate_all(struct hkdr_state *st)
{
	st->all_changed_seq++;
	st->prev_band_valid = false;
	st->full_streak = 0;
	st->hash_skip_left = 0;
}

static inline int32_t
hkdr_src_to_panel_y0(int32_t src_row, int32_t sh, int32_t py0, int32_t py1, int32_t ry0, int32_t ry1, bool filter)
{
	int64_t out_h = (int64_t)py1 - (int64_t)py0;
	if (sh <= 0 || out_h <= 0) return ry0;
	int64_t y = (int64_t)py0 + ((int64_t)src_row * out_h) / (int64_t)sh;
	if (filter) y -= 2; /* bilinear vertical filter tap margin */
	if (y < ry0) y = ry0;
	if (y > ry1) y = ry1;
	return (int32_t)y;
}

static inline int32_t
hkdr_src_to_panel_y1(int32_t src_row_end, int32_t sh, int32_t py0, int32_t py1, int32_t ry0, int32_t ry1, bool filter)
{
	int64_t out_h = (int64_t)py1 - (int64_t)py0;
	if (sh <= 0 || out_h <= 0) return ry1;
	int64_t y = (int64_t)py0 + (((int64_t)src_row_end * out_h + sh - 1) / (int64_t)sh);
	if (filter) y += 2; /* bilinear vertical filter tap margin */
	if (y < ry0) y = ry0;
	if (y > ry1) y = ry1;
	return (int32_t)y;
}

static inline enum hkdr_action
hkdr_evaluate(struct hkdr_state *st, const uint8_t *pixels, const struct hkdr_geom_key *key,
    uint32_t target_slot, bool dual_buffer, uint64_t now_us, int32_t *draw_y0_out, int32_t *draw_y1_out)
{
	uint32_t slot = target_slot & 1u;
	st->frames++;
	*draw_y0_out = key->ry0;
	*draw_y1_out = key->ry1;

	if (pixels == 0 || key->sw <= 0 || key->sh <= 0 || key->ry1 <= key->ry0 ||
	    (uint32_t)key->sh > HKDR_MAX_SRC_ROWS || (uint64_t)key->sw * 4ULL > (uint64_t)key->stride) {
		hkdr_invalidate_all(st);
		st->slot_seq[slot] = st->all_changed_seq;
		st->full++;
		st->rows_drawn += (uint64_t)(key->ry1 > key->ry0 ? (key->ry1 - key->ry0) : 0);
		return HKDR_FULL;
	}

	bool key_changed = !st->initialized || !hkdr_key_equal(&st->last_key, key);
	if (key_changed) {
		st->initialized = true;
		st->last_key = *key;
		st->src_rows = (uint32_t)key->sh;
		st->key_changes++;
		hkdr_invalidate_all(st);
	}

	/* Sustained full-screen animation bypass: skip hashing for a few frames. */
	if (!key_changed && st->hash_skip_left > 0) {
		st->hash_skip_left--;
		st->hash_skipped++;
		st->all_changed_seq++;
		st->slot_seq[slot] = st->all_changed_seq;
		st->prev_band_valid = false;
		st->full++;
		st->rows_drawn += (uint64_t)(key->ry1 - key->ry0);
		return HKDR_FULL;
	}

	uint32_t row_bytes = (uint32_t)key->sw * 4u;
	uint32_t first_dirty = (uint32_t)key->sh;
	uint32_t last_dirty = 0;
	uint32_t dirty_count = 0;

	for (uint32_t r = 0; r < (uint32_t)key->sh; r++) {
		const uint8_t *src_row = pixels + ((uint64_t)(key->sy + (int32_t)r) * (uint64_t)key->stride) +
		    (uint64_t)key->sx * 4ULL;
		uint64_t h = hkdr_hash_row(src_row, row_bytes);
		if (key_changed || st->row_hash[r] != h) {
			st->row_hash[r] = h;
			if (first_dirty == (uint32_t)key->sh) first_dirty = r;
			last_dirty = r + 1u;
			dirty_count++;
		}
	}

	/* If nothing changed and this isn't a forced full redraw: skip draw and keep active slot. */
	if (!key_changed && dirty_count == 0) {
		st->full_streak = 0;
		st->skipped++;
		return HKDR_SKIP;
	}

	/* Track >90% full-screen animation streak. */
	if (dirty_count * 10u >= (uint32_t)key->sh * 9u) {
		if (st->last_full_us != 0 && now_us >= st->last_full_us &&
		    (now_us - st->last_full_us) <= HKDR_ANIM_GAP_US) {
			st->full_streak++;
		} else {
			st->full_streak = 1;
		}
		st->last_full_us = now_us;
		if (st->full_streak >= 2) {
			st->hash_skip_left = HKDR_SKIP_ANIM_RUNS;
			st->full_streak = 0;
		}
	} else {
		st->full_streak = 0;
	}

	int32_t cur_y0 = hkdr_src_to_panel_y0((int32_t)first_dirty, key->sh, key->py0, key->py1,
	    key->ry0, key->ry1, key->filter != 0);
	int32_t cur_y1 = hkdr_src_to_panel_y1((int32_t)last_dirty, key->sh, key->py0, key->py1,
	    key->ry0, key->ry1, key->filter != 0);

	/* If this target slot has not yet received the latest full-frame epoch, draw full,
	 * while still recording this frame's dirty band so the OTHER slot catches up next frame. */
	if (key_changed || st->slot_seq[slot] < st->all_changed_seq) {
		if (!key_changed) st->slot_catchups++;
		st->slot_seq[slot] = st->all_changed_seq;
		st->prev_band_valid = !key_changed;
		st->prev_y0 = cur_y0;
		st->prev_y1 = cur_y1;
		st->full++;
		st->rows_drawn += (uint64_t)(key->ry1 - key->ry0);
		return HKDR_FULL;
	}

	int32_t eff_y0 = cur_y0;
	int32_t eff_y1 = cur_y1;
	if (dual_buffer && st->prev_band_valid) {
		if (st->prev_y0 < eff_y0) eff_y0 = st->prev_y0;
		if (st->prev_y1 > eff_y1) eff_y1 = st->prev_y1;
	}
	st->prev_band_valid = true;
	st->prev_y0 = cur_y0;
	st->prev_y1 = cur_y1;
	st->slot_seq[slot] = st->all_changed_seq;

	if (eff_y0 <= key->ry0 && eff_y1 >= key->ry1) {
		st->full_span++;
		st->full++;
		st->rows_drawn += (uint64_t)(key->ry1 - key->ry0);
		return HKDR_FULL;
	}
	*draw_y0_out = eff_y0;
	*draw_y1_out = eff_y1;
	st->partial++;
	st->rows_drawn += (uint64_t)(eff_y1 - eff_y0);
	return HKDR_PARTIAL;
}

#ifdef __cplusplus
}
#endif

#endif /* HAKIOS_DISPLAY_ROWS_H */
