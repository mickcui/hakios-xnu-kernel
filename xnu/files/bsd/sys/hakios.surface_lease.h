/* Pure state machine for fb_source_lease. Caller serializes every operation.
 * This is a cooperative backing-storage ownership protocol, not VM protection
 * against arbitrary userspace stores. Physical page sets identify aliases. */
#ifndef HAKIOS_SURFACE_LEASE_H
#define HAKIOS_SURFACE_LEASE_H
#include <stdint.h>
#include <stdbool.h>

struct hksl_state {
	uint64_t identity, generation;
	uint32_t fence, last_reference, readers, write_fault_epoch;
	bool poisoned;
};
struct hksl_ticket {
	uint64_t identity, generation;
	uint32_t fence, fault_epoch;
};
static inline bool hksl_acquire(struct hksl_state *s, uint32_t faults, struct hksl_ticket *t)
{
	if (s->poisoned || s->identity == 0 || s->fence == 0 || s->readers == UINT32_MAX || s->write_fault_epoch != faults) return false;
	s->readers++;
	t->identity = s->identity; t->generation = s->generation; t->fence = s->fence; t->fault_epoch = faults;
	return true;
}
static inline bool hksl_valid(const struct hksl_state *s, const struct hksl_ticket *t, uint32_t faults)
{
	return !s->poisoned && s->readers != 0 && s->identity == t->identity &&
	       s->generation == t->generation && s->fence == t->fence &&
	       s->write_fault_epoch == t->fault_epoch && faults == t->fault_epoch;
}
static inline bool hksl_complete(uint32_t completed, uint32_t fence)
{
	return fence != 0 && (int32_t)(completed - fence) >= 0;
}
static inline bool hksl_reference(struct hksl_state *s, uint32_t fence, bool write, uint32_t faults)
{
	/* Block READs as well: the existing submit path may clean shared cache lines.
	 * No caller may perform that maintenance while a CPU lease is reading them. */
	if (s->poisoned || s->readers != 0 || fence == 0) return false;
	s->last_reference = fence;
	if (write && s->fence != fence) { s->generation++; s->fence = fence; s->write_fault_epoch = faults; }
	return true;
}
static inline bool hksl_release(struct hksl_state *s, const struct hksl_ticket *t)
{
	if (!s->readers || s->identity != t->identity) return false;
	s->readers--;
	return true;
}
/* Non-recursive heapsort; same page ordering for different descriptors/aliases. */
static inline void hksl_sort(uint64_t *a, uint32_t n)
{
	for (uint32_t start = n / 2, end = n; end > 1;) {
		uint32_t root;
		uint64_t value;
		if (start) { root = --start; value = a[root]; }
		else { value = a[--end]; a[end] = a[0]; root = 0; }
		while (root * 2 + 1 < end) {
			uint32_t child = root * 2 + 1;
			if (child + 1 < end && a[child] < a[child + 1]) child++;
			if (value >= a[child]) break;
			a[root] = a[child]; root = child;
		}
		a[root] = value;
	}
}
static inline bool hksl_overlap(const uint64_t *a, uint32_t na, const uint64_t *b, uint32_t nb)
{
	uint32_t i = 0, j = 0;
	while (i < na && j < nb) {
		if (a[i] == b[j]) return true;
		if (a[i] < b[j]) i++; else j++;
	}
	return false;
}
#endif
