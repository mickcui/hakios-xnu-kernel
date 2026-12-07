/* Native write protocol. CDB layout and opcodes follow Linux v6.12
 * include/scsi/scsi_proto.h and drivers/target/target_core_sbc.c. UPIU/UTRD
 * encoding is the same as in hakios.ufshc.c (see also Linux include/ufs/).
 * Current boot profiles supply no write extent to this backend. */
#include "hakios.ufs_write.h"
#include <sys/errno.h>
#ifdef KERNEL
#include <libkern/libkern.h>
#else
#include <string.h>
#endif

enum {
	SCSI_WRITE_10 = 0x2a, SCSI_WRITE_16 = 0x8a,
	SCSI_SYNC_10 = 0x35, SCSI_SYNC_16 = 0x91,
	UPIU_COMMAND = 0x01, UPIU_WRITE = 0x20,
	UTRD_UFS = 1u << 28, UTRD_DATA_OUT = 1u << 25,
};

static bool
valid_range(const struct ufs_write_range *range)
{
	return range != NULL && range->lun < 8 && range->first_lba != 0 && range->block_count != 0 &&
	       range->first_lba < range->lun_blocks && range->block_count <= range->lun_blocks - range->first_lba;
}

static bool
contains(const struct ufs_write_range *range, uint64_t lba, uint64_t blocks)
{
	return valid_range(range) && blocks != 0 && lba >= range->first_lba &&
	       lba - range->first_lba < range->block_count && blocks <= range->block_count - (lba - range->first_lba);
}

static void
store_be(uint8_t *bytes, unsigned count, uint64_t value)
{
	for (unsigned i = count; i != 0; value >>= 8) {
		bytes[--i] = (uint8_t)value;
	}
}

static uint64_t
load_be(const uint8_t *bytes, unsigned count)
{
	uint64_t value = 0;
	for (unsigned i = 0; i < count; i++) {
		value = (value << 8) | bytes[i];
	}
	return value;
}

static void
make_command(struct ufs_scsi_command *command, uint8_t lun, uint8_t tag, bool sync, bool wide,
    uint64_t lba, uint32_t blocks)
{
	memset(command, 0, sizeof(*command));
	command->upiu[0] = UPIU_COMMAND;
	command->upiu[1] = sync ? 0 : UPIU_WRITE;
	command->upiu[2] = lun;
	command->upiu[3] = tag;
	store_be(command->upiu + 12, 4, sync ? 0 : (uint64_t)blocks * UFS_WRITE_BLOCK_BYTES);
	command->dw0 = UTRD_UFS | (sync ? 0 : UTRD_DATA_OUT);
	uint8_t *cdb = command->upiu + 16;
	if (wide) {
		cdb[0] = sync ? SCSI_SYNC_16 : SCSI_WRITE_16;
		store_be(cdb + 2, 8, lba);
		store_be(cdb + 10, 4, blocks);
	} else {
		cdb[0] = sync ? SCSI_SYNC_10 : SCSI_WRITE_10;
		store_be(cdb + 2, 4, lba);
		store_be(cdb + 7, 2, blocks);
	}
}

bool
ufs_write_command_allowed(const struct ufs_write_range *range, const struct ufs_scsi_command *command, size_t bytes)
{
	struct ufs_scsi_command canonical;
	const uint8_t *cdb = command->upiu + 16;
	bool wide = cdb[0] == SCSI_WRITE_16 || cdb[0] == SCSI_SYNC_16;
	bool sync = cdb[0] == SCSI_SYNC_10 || cdb[0] == SCSI_SYNC_16;
	if ((!sync && cdb[0] != SCSI_WRITE_10 && cdb[0] != SCSI_WRITE_16) || command->upiu[3] >= 32) {
		return false;
	}
	uint64_t lba = load_be(cdb + 2, wide ? 8 : 4);
	uint32_t blocks = (uint32_t)load_be(cdb + (wide ? 10 : 7), wide ? 4 : 2);
	if (!contains(range, lba, blocks) || (!wide && blocks - 1 > UINT32_MAX - lba) ||
	    (!sync && blocks > UFS_WRITE_SLOT_BLOCKS) || bytes != (sync ? 0 : (uint64_t)blocks * UFS_WRITE_BLOCK_BYTES)) {
		return false;
	}
	/* Comparing the descriptor as well as the UPIU rejects altered directions,
	 * lengths, task attributes, IMMED, FUA/PROTECT, group and control fields. */
	make_command(&canonical, range->lun, command->upiu[3], sync, wide, lba, blocks);
	return command->dw0 == canonical.dw0 && memcmp(command->upiu, canonical.upiu, sizeof(canonical.upiu)) == 0;
}

int
ufs_writer_start(struct ufs_writer *writer, const struct ufs_write_range *range, uint32_t slot_blocks,
    ufs_write_submit submit, void *context)
{
	if (writer->submit != NULL) {
		return EBUSY;
	}
	if (!valid_range(range) || submit == NULL || slot_blocks == 0 || slot_blocks > UFS_WRITE_SLOT_BLOCKS) {
		return EINVAL;
	}
	*writer = (struct ufs_writer){ .range = *range, .submit = submit, .context = context, .slot_blocks = slot_blocks };
	return 0;
}

static int
submit_command(struct ufs_writer *writer, uint64_t lba, uint32_t blocks, const uint8_t *data, size_t bytes)
{
	struct ufs_scsi_command command;
	bool wide = blocks > UINT16_MAX || lba > UINT32_MAX || blocks - 1 > UINT32_MAX - lba;
	make_command(&command, writer->range.lun, 0, data == NULL, wide, lba, blocks);
	if (!ufs_write_command_allowed(&writer->range, &command, bytes)) {
		writer->failed = true;
		return EINVAL;
	}
	int error = writer->submit(writer->context, &command, data, bytes);
	if (error != 0) {
		writer->failed = true;
	}
	return error;
}

int
ufs_writer_write(struct ufs_writer *writer, uint64_t lba, const uint8_t *data, size_t bytes)
{
	if (writer->submit == NULL) {
		return EROFS;
	}
	if (writer->failed) {
		return EIO;
	}
	uint64_t blocks = bytes / UFS_WRITE_BLOCK_BYTES;
	if (data == NULL || bytes % UFS_WRITE_BLOCK_BYTES != 0 || !contains(&writer->range, lba, blocks)) {
		return EINVAL;
	}
	/* Track the union before issuing the first write. A partial or uncertain
	 * completion still leaves this span dirty. */
	if (writer->dirty_end == 0 || lba < writer->dirty_first) {
		writer->dirty_first = lba;
	}
	if (lba + blocks > writer->dirty_end) {
		writer->dirty_end = lba + blocks;
	}
	while (blocks != 0) {
		uint32_t count = blocks > writer->slot_blocks ? writer->slot_blocks : (uint32_t)blocks;
		size_t chunk = (size_t)count * UFS_WRITE_BLOCK_BYTES;
		int error = submit_command(writer, lba, count, data, chunk);
		if (error != 0) {
			return error;
		}
		lba += count;
		blocks -= count;
		data += chunk;
	}
	return 0;
}

int
ufs_writer_sync(struct ufs_writer *writer)
{
	if (writer->submit == NULL) {
		return EROFS;
	}
	if (writer->failed) {
		return EIO;
	}
	/* Synchronous completion is the ordering barrier. A nonzero count
	 * keeps the command within the extent rather than synchronizing the LUN. */
	for (uint64_t lba = writer->dirty_first; lba < writer->dirty_end;) {
		uint64_t blocks = writer->dirty_end - lba;
		uint32_t count = blocks > UINT32_MAX ? UINT32_MAX : (uint32_t)blocks;
		int error = submit_command(writer, lba, count, NULL, 0);
		if (error != 0) {
			return error;
		}
		lba += count;
	}
	writer->dirty_first = writer->dirty_end = 0;
	return 0;
}

bool
ufs_writer_clean(const struct ufs_writer *writer)
{
	return writer->submit != NULL && !writer->failed && writer->dirty_end == 0;
}
