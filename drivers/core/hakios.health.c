/* SPDX-License-Identifier: BSD-2-Clause
 * Hardware-free admission state. Measurement drivers remain separately gated.
 * A dropped publication advances its source epoch, so another producer cannot
 * accidentally make that source's older sample eligible again.
 */
#include <kern/clock.h>
#include <sys/hakios.health.h>
#include <sys/sysctl.h>

static struct hakios_health_snapshot health_state;
static uint64_t battery_epoch, thermal_epoch;
static unsigned health_lock, generation_fault;

uint64_t hakios_health_now_ns(void)
{
    uint64_t ns;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns;
}
static int health_try_lock(void)
{
    unsigned expected = 0;
    return __atomic_compare_exchange_n(&health_lock, &expected, 1, 0,
        __ATOMIC_ACQUIRE, __ATOMIC_RELAXED);
}
static void health_unlock(void)
{
    __atomic_store_n(&health_lock, 0, __ATOMIC_RELEASE);
}
static uint64_t next_epoch(uint64_t *epoch)
{
    uint64_t next = __atomic_add_fetch(epoch, 1, __ATOMIC_ACQ_REL);
    if (!next) __atomic_store_n(&generation_fault, 1, __ATOMIC_RELEASE);
    return next;
}
void hakios_health_battery_invalidate(void)
{
    uint64_t generation = next_epoch(&battery_epoch);
    if (!health_try_lock()) return;
    health_state.battery = (struct hakios_health_battery){ .generation = generation };
    health_unlock();
}
void hakios_health_battery_publish(uint64_t started_ns, int soc, int temperature_mc, unsigned safety_flags)
{
    uint64_t generation = next_epoch(&battery_epoch);
    uint64_t completed_ns = hakios_health_now_ns();
    if (!health_try_lock()) return;
    health_state.battery = (struct hakios_health_battery){
        .generation = generation, .started_ns = started_ns, .completed_ns = completed_ns,
        .source = HAKIOS_HEALTH_SOURCE_BQ274XX, .sample_valid = 1,
        .soc = soc, .temperature_mc = temperature_mc, .safety_flags = safety_flags
    };
    health_unlock();
}
void hakios_health_thermal_invalidate(void)
{
    uint64_t generation = next_epoch(&thermal_epoch);
    if (!health_try_lock()) return;
    health_state.thermal = (struct hakios_health_thermal){ .generation = generation };
    health_unlock();
}
void hakios_health_thermal_publish(uint64_t started_ns, unsigned source,
    uint64_t valid_mask, uint64_t required_mask, int maximum_mc)
{
    uint64_t generation = next_epoch(&thermal_epoch);
    uint64_t completed_ns = hakios_health_now_ns();
    if (!health_try_lock()) return;
    health_state.thermal = (struct hakios_health_thermal){
        .generation = generation, .started_ns = started_ns, .completed_ns = completed_ns,
        .source = source, .sample_valid = required_mask && valid_mask == required_mask,
        .valid_mask = valid_mask, .required_mask = required_mask, .maximum_mc = maximum_mc
    };
    health_unlock();
}
static enum hakios_health_status evaluate(const struct hakios_health_snapshot *s)
{
    const struct hakios_health_battery *b = &s->battery;
    const struct hakios_health_thermal *t = &s->thermal;
    if (__atomic_load_n(&generation_fault, __ATOMIC_ACQUIRE))
        return HAKIOS_HEALTH_GENERATION_FAULT;
    if (b->generation != __atomic_load_n(&battery_epoch, __ATOMIC_ACQUIRE) ||
        t->generation != __atomic_load_n(&thermal_epoch, __ATOMIC_ACQUIRE))
        return HAKIOS_HEALTH_CHANGED;
    if (!b->sample_valid) return HAKIOS_HEALTH_BATTERY_UNAVAILABLE;
    if (!t->sample_valid) return HAKIOS_HEALTH_THERMAL_UNAVAILABLE;
    if (b->source != HAKIOS_HEALTH_SOURCE_BQ274XX ||
        (t->source != HAKIOS_HEALTH_SOURCE_TSENS_REFERENCE && t->source != HAKIOS_HEALTH_SOURCE_TSENS_SDM845) ||
        !t->required_mask || t->valid_mask != t->required_mask)
        return HAKIOS_HEALTH_SOURCE_MISMATCH;
    if (!s->checked_ns || !b->started_ns || !t->started_ns ||
        b->completed_ns < b->started_ns || t->completed_ns < t->started_ns ||
        s->checked_ns < b->completed_ns || s->checked_ns < t->completed_ns)
        return HAKIOS_HEALTH_BAD_TIME;
    if (s->checked_ns - b->started_ns >= HAKIOS_HEALTH_BATTERY_MAX_NS ||
        s->checked_ns - t->started_ns >= HAKIOS_HEALTH_THERMAL_MAX_NS)
        return HAKIOS_HEALTH_STALE;
    if ((b->safety_flags & ~HAKIOS_HEALTH_BATTERY_OVERTEMP) ||
        b->soc < 0 || b->soc > 100 || b->temperature_mc < -40000 || b->temperature_mc > 85000 ||
        t->maximum_mc < -40000 || t->maximum_mc > 160000)
        return HAKIOS_HEALTH_BAD_SAMPLE;
    if (b->soc <= 20) return HAKIOS_HEALTH_LOW_BATTERY;
    if (b->temperature_mc >= 60000 || (b->safety_flags & HAKIOS_HEALTH_BATTERY_OVERTEMP))
        return HAKIOS_HEALTH_BATTERY_HOT;
    if (t->maximum_mc >= 95000) return HAKIOS_HEALTH_SOC_HOT;
    return HAKIOS_HEALTH_READY;
}
enum hakios_health_status hakios_health_read(struct hakios_health_snapshot *out)
{
    struct hakios_health_snapshot local = { 0 };
    if (!health_try_lock()) {
        local.status = HAKIOS_HEALTH_BUSY;
    } else {
        local = health_state;
        health_unlock();
        local.checked_ns = hakios_health_now_ns();
        local.status = evaluate(&local);
    }
    if (out) *out = local;
    return local.status;
}
enum hakios_health_status hakios_health_check(unsigned battery_source, unsigned thermal_source,
    uint64_t required_mask, struct hakios_health_snapshot *out)
{
    struct hakios_health_snapshot local;
    enum hakios_health_status status = hakios_health_read(&local);
    if (status == HAKIOS_HEALTH_READY &&
        (local.battery.source != battery_source || local.thermal.source != thermal_source ||
         !required_mask || local.thermal.required_mask != required_mask || local.thermal.valid_mask != required_mask))
        status = HAKIOS_HEALTH_SOURCE_MISMATCH;
    local.status = status;
    if (out) *out = local;
    return status;
}
#ifndef HAKIOS_HEALTH_HOST_TEST
SYSCTL_DECL(_kern_hakios);
static int health_status_sysctl SYSCTL_HANDLER_ARGS
{
    (void)oidp; (void)arg1; (void)arg2;
    int status = hakios_health_read(NULL);
    return SYSCTL_OUT(req, &status, sizeof(status));
}
SYSCTL_PROC(_kern_hakios, OID_AUTO, health_status,
    CTLTYPE_INT | CTLFLAG_RD | CTLFLAG_LOCKED | CTLFLAG_KERN,
    0, 0, health_status_sysctl, "I", "Common telemetry health status; device consumers must additionally verify source and coverage");
#endif
