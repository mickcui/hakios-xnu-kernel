/* Phase 2 CPU target-copy policy. No MMIO, source ownership, or scanout switching.
 * Rectangles are half-open in FINAL panel pixels, after clipping/scaling/composition.
 * Strided ranges are not a single contiguous byte write. */
#ifndef HAKIOS_TARGET_COPY_H
#define HAKIOS_TARGET_COPY_H
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#define HKTC_MAX_BYTES (64ULL << 20)
struct hktc_rect { uint32_t x0, y0, x1, y1; };
static inline bool hktc_source_fits(int32_t x, int32_t y, int32_t w, int32_t h, uint32_t width, uint32_t height)
{
	return x >= 0 && y >= 0 && w > 0 && h > 0 &&
	       (uint64_t)x + (uint32_t)w <= width && (uint64_t)y + (uint32_t)h <= height;
}
static inline bool hktc_layout(uint32_t w, uint32_t h, uint32_t stride, uint64_t bytes)
{
	return w && h && !(stride & 3) && (uint64_t)w * 4 <= stride &&
	       (uint64_t)stride * h <= bytes && bytes <= HKTC_MAX_BYTES;
}
static inline bool hktc_rect_valid(struct hktc_rect r, uint32_t w, uint32_t h)
{
	return r.x0 <= r.x1 && r.x1 <= w && r.y0 <= r.y1 && r.y1 <= h;
}
static inline bool hktc_empty(struct hktc_rect r) { return r.x0 == r.x1 || r.y0 == r.y1; }
static inline uint64_t hktc_offset(struct hktc_rect r, uint32_t stride)
{ return (uint64_t)r.y0 * stride + (uint64_t)r.x0 * 4; }
static inline uint64_t hktc_bytes(struct hktc_rect r)
{ return (uint64_t)(r.x1-r.x0) * (r.y1-r.y0) * 4; }
static inline uint64_t hktc_span(struct hktc_rect r, uint32_t stride)
{ return hktc_empty(r) ? 0 : (uint64_t)(r.y1-r.y0-1) * stride + (uint64_t)(r.x1-r.x0) * 4; }
/* -1 invalid, 0 unchanged, 1 nonempty bounding damage rectangle.
 * Compare actual output pixels, not hashes, source rectangles, or sampled pixels. */
static inline int hktc_damage(const void *now, const void *previous, uint32_t w, uint32_t h,
    uint32_t stride, uint64_t bytes, struct hktc_rect *out)
{
	if (!out || !now || !previous || ((uintptr_t)now & 3) || ((uintptr_t)previous & 3) ||
	    !hktc_layout(w,h,stride,bytes) || (uintptr_t)now > UINTPTR_MAX-bytes ||
	    (uintptr_t)previous > UINTPTR_MAX-bytes) return -1;
	struct hktc_rect r = {w,h,0,0};
	bool changed = false;
	for (uint32_t y=0; y<h; y++) {
		const uint32_t *a=(const uint32_t *)((const uint8_t *)now+(size_t)y*stride);
		const uint32_t *b=(const uint32_t *)((const uint8_t *)previous+(size_t)y*stride);
		uint32_t left=0, right=w;
		while (left<w && a[left]==b[left]) left++;
		if (left==w) continue;
		while (right>left+1 && a[right-1]==b[right-1]) right--;
		if (left<r.x0) r.x0=left;
		if (right>r.x1) r.x1=right;
		if (y<r.y0) r.y0=y;
		r.y1=y+1; changed=true;
	}
	if (!changed) { struct hktc_rect empty={0,0,0,0}; *out=empty; return 0; }
	*out=r; return 1;
}
/* Same row-copy implementation for A and B; only r differs. Padding is untouched. */
static inline bool hktc_copy(void *dst, const void *src, uint32_t w, uint32_t h,
    uint32_t stride, uint64_t bytes, struct hktc_rect r)
{
	if (!dst || !src || ((uintptr_t)dst & 3) || ((uintptr_t)src & 3) ||
	    !hktc_layout(w,h,stride,bytes) || !hktc_rect_valid(r,w,h)) return false;
	uintptr_t d=(uintptr_t)dst, s=(uintptr_t)src;
	if (d>UINTPTR_MAX-bytes || s>UINTPTR_MAX-bytes) return false;
	if (d!=s && d<s+bytes && s<d+bytes) return false;
	for (uint32_t y=r.y0; y<r.y1; y++) {
		uint32_t *to=(uint32_t *)((uint8_t *)dst+(size_t)y*stride);
		const uint32_t *from=(const uint32_t *)((const uint8_t *)src+(size_t)y*stride);
		for (uint32_t x=r.x0; x<r.x1; x++) to[x]=from[x];
	}
	return true;
}
#endif
