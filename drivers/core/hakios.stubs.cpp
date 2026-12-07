/*
 * The IOKit half of drivers/core/hakios.stubs.c: what the rest of the kernel calls in a driver that is left out of it,
 * for the calls that are C++ (docs/drivers-config.md).
 */
#include "MiniIOSurface.h"

#ifndef HAKIOS_ADRENO
bool MiniSurfaceLeaseEnabled(void) { return false; }
bool MiniSurfaceLeaseAcquire(__unused MiniIOSurface *s, __unused uint32_t swap, __unused uint32_t layer,
    __unused struct minisurf_lease *lease) { return false; }
bool MiniSurfaceLeaseWait(__unused struct minisurf_lease *lease, __unused uint32_t ms) { return false; }
bool MiniSurfaceLeaseValidate(__unused struct minisurf_lease *lease) { return false; }
void MiniSurfaceLeaseRelease(__unused struct minisurf_lease *lease) {}
void MiniSurfaceLeaseReport(void) {}
/* the display's driver asks whether the GPU is done with a surface before it shows it: with no GPU nothing draws into one */
bool
MiniIOSurfaceDrawn(__unused MiniIOSurface * surface, __unused uint64_t milliseconds,
    __unused uint32_t swap, __unused uint32_t layer)
{
	return true;
}
void
MiniIOSurfaceGPUSnapshot(MiniIOSurface * surface, struct minisurf_gpu_snapshot * out)
{
	*out = {};
	out->drawn = surface != NULL ? surface->drawn : 0;
}
void
MiniIOSurfaceTrace(MiniIOSurface * surface, struct hkdt_record * record, __unused const struct minisurf_lease *lease)
{
	if (surface != NULL) {
		record->data.gpu.object_id = surface->diagObjectID;
		record->data.gpu.sid = surface->sid;
		record->data.gpu.seed = surface->shared()->seed;
	}
	MiniDisplayTraceAppend(record); /* no GPU_READY flag: unknown, not success */
}
#endif
