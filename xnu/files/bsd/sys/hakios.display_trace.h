/* Display diagnostic transport v1. Little-endian, fixed-size RAM records.
 * No register definitions here. Never confuse observed fence/IRQ state with
 * an exact hardware completion timestamp. Shared by XNU, loader and decoder. */
#ifndef HAKIOS_DISPLAY_TRACE_H
#define HAKIOS_DISPLAY_TRACE_H
#include <stdint.h>

#define HKDT_MAGIC 0x3145434152544448ULL /* HDTRACE1 */
#define HKDT_LIVE_MAGIC 0x334556494c554e58ULL /* XNULIVE3, additive loader ABI */
#define HKDT_MAX_BYTES (128ULL << 20)
#define HKDT_HEADER_BYTES 256u
#define HKDT_RECORD_BYTES 128u

enum hkdt_type {
	HKDT_START = 1, HKDT_HW, HKDT_ENQUEUE, HKDT_GPU_REF,
	HKDT_WAIT_BEGIN, HKDT_WAIT_END, HKDT_COPY_BEGIN, HKDT_COPY_END,
	HKDT_SETTLE_SKIP, HKDT_CLEAR_BEGIN, HKDT_CLEAR_END, HKDT_END,
	HKDT_CPU_SEED, HKDT_GPU_PROGRESS,
	HKDT_LEASE_ACQUIRE, HKDT_LEASE_RELEASE, HKDT_LEASE_READY, HKDT_LEASE_INVALID,
	HKDT_REUSE_BLOCKED, HKDT_REUSE_ALLOWED, HKDT_LEASE_WRITE_SUBMIT,
	HKDT_TARGET_BEGIN, HKDT_TARGET_END, HKDT_TARGET_SKIP, HKDT_TARGET_LAYER,
	HKDT_TARGET_INVALID, HKDT_TARGET_EXTERNAL_BEGIN, HKDT_TARGET_EXTERNAL_END
};
#define HKDT_GPU_READY 1u
#define HKDT_WAIT_OK 2u
#define HKDT_WAIT_SKIPPED 4u
#define HKDT_SETTLE 8u
#define HKDT_SOURCE_UNTRACKED 16u
#define HKDT_LEASED_COPY 32u /* COPY: source_va=lease ID, destination_va=backing ID; drawn=bound fence */
#define HKDT_STAGING_COPY 64u /* source copy writes CPU-only staging, not the scanout buffer */
#define HKDT_TGT_INITIAL 1u
#define HKDT_TGT_EXTERNAL 2u
#define HKDT_TGT_SETTLE 4u
#define HKDT_TGT_ERROR 8u
#define HKDT_TGT_CLEAR 16u
#define HKDT_GEOM_APPLIED 1u
#define HKDT_GEOM_INPUT 2u
#define HKDT_GEOM_FILTER 4u
#define HKDT_GEOM_UNSCALED 8u
#define HKDT_TARGET_META_MAGIC 0x32544754u /* TGT2 in header.reserved: magic, actual policy, logical W/H, requested policy */
#define HKDT_HW_DSI_VALID 1u
#define HKDT_HW_ROUTE_VALID 2u
#define HKDT_FULL 1u
#define HKDT_EARLY_RETURN 2u

struct hkdt_header {
	uint64_t magic;
	uint32_t version, header_bytes, record_bytes, capacity;
	uint64_t reserved_records, committed_records, dropped_records;
	uint64_t begin_us, end_us, cpu_fb_pa;
	uint32_t state; /* 0: prepared, 1: recording, 2: frozen */
	uint32_t flags, width, height, row_bytes, sample_us;
	uint64_t buffer_bytes;
	uint8_t reserved[152];
};

struct hkdt_gpu_data {
	uint64_t object_id, ref_generation, write_generation;
	uint64_t source_va, destination_va;
	uint32_t swap, layer, sid, drawn, write_fence, submitted, completed, faults, seed, target;
	uint32_t aux[4]; /* REF: BO flags; COPY: y0,y1,source stride,dest stride; WAIT: timeout ms */
};

struct hkdt_hw_data {
	uint64_t cpu_fb_pa, sspp_address; /* SSPP address is programmed device address, NOT necessarily a PA */
	uint32_t pp_rd, pp_wr, pp_tear, pp_sync, pp_autorefresh;
	uint32_t irq, irq2, irq_enable, irq_enable2, ctl_start;
	uint32_t sspp_stride, sspp_format, sspp_op;
	uint32_t dsi_status, dsi_irq, dsi_major, dsi_minor;
	uint32_t ctl_top, lm_route, valid;
};

struct hkdt_target_data {
	uint64_t present_id, write_generation, buffer_pa, offset, span_bytes, copied_bytes;
	uint32_t swap, policy, x0, y0, x1, y1, stride, row_bytes, rows, reason, external_epoch, reserved;
};
struct hkdt_geometry_data {
	uint64_t present_id, object_id;
	int32_t src[4], dst[4], clip[4]; /* normalized source/logical destination; clip is panel x0,y0,x1,y1 */
	uint32_t swap, layer, sid, source_stride, target_stride, surface_width, surface_height, reserved;
};

struct hkdt_record {
	uint64_t sequence; /* committed LAST with release; 0 means not committed */
	uint64_t begin_us, end_us; /* actual observation interval; units mach_absolute_time converted to us */
	uint32_t type, flags;
	union {
		struct hkdt_gpu_data gpu;
		struct hkdt_hw_data hw;
		struct hkdt_target_data target_copy;
		struct hkdt_geometry_data geometry;
		uint8_t raw[96];
	} data;
};

/* Transport bounds only. A valid envelope may still report dropped/incomplete events. */
static inline int
hkdt_range_valid(uint64_t pa, uint64_t bytes, uint64_t window, uint64_t window_bytes)
{
	return bytes >= HKDT_HEADER_BYTES && bytes <= HKDT_MAX_BYTES && bytes <= window_bytes &&
	       window_bytes <= UINT64_MAX - window && pa >= window && pa - window <= window_bytes - bytes;
}

static inline int
hkdt_header_valid(const struct hkdt_header *h, uint64_t bytes)
{
	return bytes >= HKDT_HEADER_BYTES && bytes <= HKDT_MAX_BYTES && h->magic == HKDT_MAGIC &&
	       h->version == 1 && h->header_bytes == HKDT_HEADER_BYTES && h->record_bytes == HKDT_RECORD_BYTES &&
	       h->buffer_bytes == bytes && h->state == 2 &&
	       h->capacity == (bytes - HKDT_HEADER_BYTES) / HKDT_RECORD_BYTES &&
	       h->committed_records <= h->capacity && h->committed_records <= h->reserved_records;
}

#if defined(__cplusplus)
static_assert(sizeof(hkdt_header) == HKDT_HEADER_BYTES, "trace header ABI");
static_assert(sizeof(hkdt_record) == HKDT_RECORD_BYTES, "trace record ABI");
#else
_Static_assert(sizeof(struct hkdt_header) == HKDT_HEADER_BYTES, "trace header ABI");
_Static_assert(sizeof(struct hkdt_record) == HKDT_RECORD_BYTES, "trace record ABI");
#endif
#endif
