/*
 * Fajita ADSP single-file MBN layout validation, not signature verification.
 * Carve-out: both Nura fajita DTs, adsp@8c500000, size 0x01a00000.
 * Metadata layout: Linux v6.6 drivers/soc/qcom/mdt_loader.c.
 * No physical accesses or firmware writes. Only the unrelocated SDM845 layout
 * is accepted; PAS authentication and DSP startup are deliberately separate.
 */
#ifndef _SYS_HAKIOS_ADSP_IMAGE_H_
#define _SYS_HAKIOS_ADSP_IMAGE_H_
#include <stdint.h>
#include <stddef.h>

#define HAKIOS_ADSP_BASE 0x8c500000u
#define HAKIOS_ADSP_SIZE 0x01a00000u
#define HAKIOS_ADSP_MAX_SEGMENTS 48u

struct hakios_adsp_segment {
	uint32_t offset, address, filesz, memsz;
};
struct hakios_adsp_image {
	uint32_t header_bytes, hash_offset, hash_bytes;
	uint32_t segments, image_bytes, file_bytes, zero_bytes;
	struct hakios_adsp_segment segment[HAKIOS_ADSP_MAX_SEGMENTS];
};

static inline uint32_t
hakios_adsp_le32(const uint8_t *p)
{
	return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

/* NULL means structurally valid. Output is replaced only on success. */
static inline const char *
hakios_adsp_image_parse(const uint8_t *data, size_t size, struct hakios_adsp_image *out)
{
	struct hakios_adsp_image image = {0};
	uint32_t low = UINT32_MAX, high = 0, hashes = 0;
	if (!data || !out || size < 52 || size > 64u * 1024u * 1024u) {
		return "file size";
	}
	if (data[0] != 0x7f || data[1] != 'E' || data[2] != 'L' || data[3] != 'F' ||
	    data[4] != 1 || data[5] != 1 || data[6] != 1 || data[16] != 2 || data[17] ||
	    data[18] != 164 || data[19] || hakios_adsp_le32(data + 20) != 1 ||
	    data[40] != 52 || data[41] || data[42] != 32 || data[43]) {
		return "ELF32 little-endian Hexagon header";
	}
	uint32_t count = (uint32_t)data[44] | (uint32_t)data[45] << 8;
	uint32_t phoff = hakios_adsp_le32(data + 28);
	if (phoff != 52 || count < 3 || count > HAKIOS_ADSP_MAX_SEGMENTS ||
	    (size_t)phoff + count * 32u > size) {
		return "program table";
	}
	const uint8_t *first = data + phoff;
	image.header_bytes = hakios_adsp_le32(first + 16);
	if (hakios_adsp_le32(first) != 0 || hakios_adsp_le32(first + 4) != 0 ||
	    image.header_bytes < phoff + count * 32u || image.header_bytes > size || image.header_bytes > 65536u) {
		return "metadata header";
	}
	for (uint32_t i = 1; i < count; ++i) {
		const uint8_t *p = data + phoff + i * 32u;
		uint32_t type = hakios_adsp_le32(p), offset = hakios_adsp_le32(p + 4);
		uint32_t address = hakios_adsp_le32(p + 12), filesz = hakios_adsp_le32(p + 16);
		uint32_t memsz = hakios_adsp_le32(p + 20), flags = hakios_adsp_le32(p + 24);
		if ((flags & 0x07000000u) == 0x02000000u) {
			if (++hashes != 1 || !filesz || offset < image.header_bytes ||
			    offset > size || filesz > size - offset || filesz > 65536u - image.header_bytes) {
				return "hash metadata";
			}
			image.hash_offset = offset;
			image.hash_bytes = filesz;
			continue;
		}
		if (type != 1 || !memsz) {
			return "unsupported segment";
		}
		if (filesz > memsz || (filesz && (offset < image.header_bytes || offset > size || filesz > size - offset))) {
			return "segment file range";
		}
		if (address < HAKIOS_ADSP_BASE || address - HAKIOS_ADSP_BASE >= HAKIOS_ADSP_SIZE ||
		    memsz > HAKIOS_ADSP_SIZE - (address - HAKIOS_ADSP_BASE) || (address & 7u)) {
			return "segment outside ADSP carve-out";
		}
		for (uint32_t j = 0; j < image.segments; ++j) {
			const struct hakios_adsp_segment *s = &image.segment[j];
			if (address < s->address + s->memsz && s->address < address + memsz) {
				return "overlapping memory segments";
			}
			if (filesz && s->filesz && (uint64_t)offset < (uint64_t)s->offset + s->filesz &&
			    (uint64_t)s->offset < (uint64_t)offset + filesz) {
				return "overlapping file segments";
			}
		}
		struct hakios_adsp_segment *s = &image.segment[image.segments++];
		s->offset = offset; s->address = address; s->filesz = filesz; s->memsz = memsz;
		image.file_bytes += filesz;
		image.zero_bytes += memsz - filesz;
		if (address < low) low = address;
		if (address + memsz > high) high = address + memsz;
	}
	if (hashes != 1 || !image.segments || low != HAKIOS_ADSP_BASE) {
		return "missing hash or load segments";
	}
	for (uint32_t i = 0; i < image.segments; ++i) {
		const struct hakios_adsp_segment *s = &image.segment[i];
		if (s->filesz && (uint64_t)s->offset < (uint64_t)image.hash_offset + image.hash_bytes &&
		    (uint64_t)image.hash_offset < (uint64_t)s->offset + s->filesz) {
			return "segment overlaps hash metadata";
		}
	}
	image.image_bytes = (high - HAKIOS_ADSP_BASE + 4095u) & ~4095u;
	if (image.image_bytes > HAKIOS_ADSP_SIZE) return "rounded image outside carve-out";
	*out = image;
	return NULL;
}
#endif
