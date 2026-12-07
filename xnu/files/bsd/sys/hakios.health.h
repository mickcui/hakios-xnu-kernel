/* SPDX-License-Identifier: BSD-2-Clause */
#ifndef HAKIOS_HEALTH_H
#define HAKIOS_HEALTH_H
#include <stdint.h>

/* Software admission leases: two nominal 5 s BQ / 2 s TSENS periods.
 * These are not guarantees about hardware conversion age or recovery. */
#define HAKIOS_HEALTH_BATTERY_MAX_NS UINT64_C(10000000000)
#define HAKIOS_HEALTH_THERMAL_MAX_NS UINT64_C(4000000000)
#define HAKIOS_HEALTH_SDM845_MASK UINT64_C(0x1fffff)
#define HAKIOS_HEALTH_BATTERY_OVERTEMP 1u

enum hakios_health_source {
    HAKIOS_HEALTH_SOURCE_NONE,
    HAKIOS_HEALTH_SOURCE_BQ274XX,
    HAKIOS_HEALTH_SOURCE_TSENS_REFERENCE,
    HAKIOS_HEALTH_SOURCE_TSENS_SDM845
};
enum hakios_health_status {
    HAKIOS_HEALTH_READY,
    HAKIOS_HEALTH_BUSY,
    HAKIOS_HEALTH_CHANGED,
    HAKIOS_HEALTH_BATTERY_UNAVAILABLE,
    HAKIOS_HEALTH_THERMAL_UNAVAILABLE,
    HAKIOS_HEALTH_SOURCE_MISMATCH,
    HAKIOS_HEALTH_BAD_TIME,
    HAKIOS_HEALTH_STALE,
    HAKIOS_HEALTH_BAD_SAMPLE,
    HAKIOS_HEALTH_LOW_BATTERY,
    HAKIOS_HEALTH_BATTERY_HOT,
    HAKIOS_HEALTH_SOC_HOT,
    HAKIOS_HEALTH_GENERATION_FAULT
};
struct hakios_health_battery {
    uint64_t generation, started_ns, completed_ns;
    uint32_t source, sample_valid, safety_flags;
    int32_t soc, temperature_mc;
};
struct hakios_health_thermal {
    uint64_t generation, started_ns, completed_ns;
    uint64_t valid_mask, required_mask;
    uint32_t source, sample_valid;
    int32_t maximum_mc;
};
struct hakios_health_snapshot {
    struct hakios_health_battery battery;
    struct hakios_health_thermal thermal;
    uint64_t checked_ns;
    enum hakios_health_status status;
};
uint64_t hakios_health_now_ns(void);
void hakios_health_battery_invalidate(void);
void hakios_health_battery_publish(uint64_t started_ns, int soc, int temperature_mc, unsigned safety_flags);
void hakios_health_thermal_invalidate(void);
void hakios_health_thermal_publish(uint64_t started_ns, unsigned source,
    uint64_t valid_mask, uint64_t required_mask, int maximum_mc);
/* Only READY satisfies this point-in-time health precondition; it is not
 * hardware authorization or proof of SMMU ownership. A copied sample_valid bit
 * alone is never admission, and this call neither holds a hardware lease nor
 * replaces runtime guards. No hardware access, allocation, sleep or explicit
 * lock-wait loop; this does not promise wait-free atomic execution. */
enum hakios_health_status hakios_health_read(struct hakios_health_snapshot *out);
/* The device consumer supplies its required producer identities and coverage. */
enum hakios_health_status hakios_health_check(unsigned battery_source, unsigned thermal_source,
    uint64_t required_mask, struct hakios_health_snapshot *out);
#endif
