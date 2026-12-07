/* Native UFS write CDBs and ordered writes for one externally qualified extent. */
#ifndef _HAKIOS_UFS_WRITE_H_
#define _HAKIOS_UFS_WRITE_H_

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define UFS_WRITE_BLOCK_BYTES 4096u
#define UFS_WRITE_SLOT_BLOCKS (4u * 1024 * 1024 / UFS_WRITE_BLOCK_BYTES)

/* Absolute LBAs on a normal LUN. The caller supplies the extent and capacity
 * verified for this session. Neither a partition name nor a boot argument
 * alone establishes authority. The zero-initialized extent admits no writes. */
struct ufs_write_range {
	uint64_t first_lba, block_count, lun_blocks;
	uint8_t lun;
};

struct ufs_scsi_command {
	uint8_t upiu[32];
	uint32_t dw0;
};

/* The transport must revalidate the CDB and byte count against its own
 * authorized extent before ringing the doorbell. It must copy to an owned DMA
 * buffer, perform cache maintenance, and report the verified completion. On
 * timeout it must quarantine the DMA slot. It may not retain the caller's data. */
typedef int (*ufs_write_submit)(void *, const struct ufs_scsi_command *, const uint8_t *, size_t);

/* Zero initialize once. The caller serializes all operations with the data
 * device's I/O lock. A failed session is never rearmed. */
struct ufs_writer {
	struct ufs_write_range range;
	ufs_write_submit submit;
	void *context;
	uint64_t dirty_first, dirty_end;
	uint32_t slot_blocks;
	bool failed;
};

bool ufs_write_command_allowed(const struct ufs_write_range *, const struct ufs_scsi_command *, size_t);
int ufs_writer_start(struct ufs_writer *, const struct ufs_write_range *, uint32_t, ufs_write_submit, void *);
int ufs_writer_write(struct ufs_writer *, uint64_t lba, const uint8_t *, size_t);
int ufs_writer_sync(struct ufs_writer *);
bool ufs_writer_clean(const struct ufs_writer *);

#endif
