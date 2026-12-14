/* SPDX-License-Identifier: BSD-2-Clause
 * Fajita-only XNU 12377 RAM diagnostic. No SPMI, charger reporting or
 * userspace dependencies. The diagnostic loader is still QEMU-only.
 */
#ifndef FAJITA_HEALTH_TEST
#include <kern/clock.h>
#include <kern/thread_call.h>
#include <libkern/libkern.h>
#include <machine/machine_routines.h>
#include <pexpert/pexpert.h>
#include <sys/board/input.h>
#include <sys/systm.h>
#include "board.h"
#include "kernel.h"
#include "log.h"
static uint64_t read_midr(void) { return __builtin_arm_rsr64("MIDR_EL1"); }
static void sync_pins(void) { __asm__ volatile("dsb sy" ::: "memory"); }
#endif
#include <sys/hakios.health.h>
#include <sys/hakios.thermal.h>

extern bool loader_health_ready(void);
extern void loader_health_stop(void);
void fajita_health_init(void);
bool fajita_health_quiesce(void);

static vm_offset_t pins, tm[2];
static uint32_t saved_cfg[2], saved_io[2];
static bool owned, restoring, restore_failed, stop_failed, halted;
static thread_call_t poll_call;
static uint64_t last_check;
static unsigned samples;

/* Pinned hardware definitions, bit transactions, allowlist and BQ decoder. */
#include "fajita_sensors.inc"

/* Require a single exact token. PE_parse_boot_argn alone accepts a later
 * duplicate, suffixes, truncation and bare keys. */
static bool
argument(const char *name, const char *value)
{
	size_t len = strlen(name);
	bool found = false;
	const char *next;
	for (const char *p = PE_boot_args(); *p; p = next) {
		next = p;
		while (*next && *next != ' ' && *next != '\t') {
			next++;
		}
		size_t n = (size_t)(next - p);
		if (n >= len && !memcmp(p, name, len) && (n == len || p[len] == '=')) {
			if (!value || found || n != len + 1 + strlen(value) ||
			    memcmp(p + len + 1, value, strlen(value))) {
				return false;
			}
			found = true;
		}
		if (*next) {
			next++;
		}
	}
	return value ? found : true;
}

static bool
profile(void)
{
	return argument("health_diag", "1") && argument("cpus", "1") &&
	       argument("loader_return_after", "60") && argument("ufs", "0") &&
	       argument("battery", "1") && argument("battery_bq", "1") &&
	       argument("battery_stop", "20") && argument("battery_stop_poll", "5") &&
	       argument("thermal", "1") && argument("thermal_stop", "95") &&
	       argument("thermal_tm0", NULL) && argument("thermal_tm1", NULL) &&
	       argument("thermal_poll", NULL) && argument("return_cpu", NULL) &&
	       argument("return_panic", NULL) && argument("ufs_native", NULL);
}

/* Only after both snapshots and before any write is the bus marked owned.
 * Never repeat a partially completed restore or synthesize a STOP over a
 * restored mux if the timer interrupted the restore itself. */
static bool
release_bus(void)
{
	__atomic_store_n(&restoring, true, __ATOMIC_RELEASE);
	line(SDA, true);
	line(SCL, true);
	for (unsigned i = 0; i < 2; i++) {
		wr(cfg(i) + 4, saved_io[i] & 2);
		wr(cfg(i), saved_cfg[i]);
	}
	sync_pins();
	for (unsigned i = 0; i < 2; i++) {
		uint32_t c = rd(cfg(i)), io = rd(cfg(i) + 4);
		if (c != saved_cfg[i] || io == UINT32_MAX || ((io ^ saved_io[i]) & 2)) {
			restore_failed = true;
		}
	}
	__atomic_store_n(&owned, false, __ATOMIC_RELEASE);
	__atomic_store_n(&restoring, false, __ATOMIC_RELEASE);
	return !restore_failed && !stop_failed;
}

bool
fajita_health_quiesce(void)
{
	/* Called after CPU park with interrupts masked. No console or sleep. */
	halted = true;
	if (__atomic_load_n(&owned, __ATOMIC_ACQUIRE)) {
		if (__atomic_load_n(&restoring, __ATOMIC_ACQUIRE)) {
			return false;
		}
		if (!stop()) {
			stop_failed = true;
		}
		release_bus();
	}
	return !restore_failed && !stop_failed;
}

static bool
measure_battery(void)
{
	const uint8_t regs[] = { 0x02, 0x04, 0x06, 0x0c, 0x0e, 0x10, 0x1c, 0x3c, 0x06 };
	uint16_t w[9] = { 0 };
	struct hakios_battery_state b;
	uint64_t start_ns = hakios_health_now_ns();
	hakios_health_battery_invalidate();
	for (unsigned i = 0; i < 2; i++) {
		saved_cfg[i] = rd(cfg(i));
		saved_io[i] = rd(cfg(i) + 4);
		if (saved_cfg[i] == UINT32_MAX || saved_io[i] == UINT32_MAX) {
			return false;
		}
	}
	if (!loader_health_ready()) {
		return false;
	}
	__atomic_store_n(&owned, true, __ATOMIC_RELEASE);
	sync_pins();
	line(SDA, true);
	line(SCL, true);
	spin_us(10);
	bool ok = level(SDA) && level(SCL);
	for (unsigned i = 0; ok && i < sizeof(regs); i++) {
		ok = read_word(regs[i], &w[i]);
	}
	if (!release_bus() || !ok || w[2] != w[8]) {
		return false;
	}
	struct bq_raw r = { w[0], w[1], w[2], w[3], w[4], w[5], w[6], w[7] };
	/* Only consume the gauge fields. Do not export the decoder's USB field. */
	if (!bq_decode(&r, false, &b)) {
		return false;
	}
	hakios_health_battery_publish(start_ns, r.soc, b.temperature_hundredths * 10,
	    (r.flags & (1u << 15)) ? HAKIOS_HEALTH_BATTERY_OVERTEMP : 0);
	return true;
}

static const char *
measure_thermal(void)
{
	uint64_t mask = 0, start_ns = hakios_health_now_ns();
	const struct hakios_thermal_profile *p = &hakios_thermal_sdm845;
	int32_t hottest = INT32_MIN;
	hakios_health_thermal_invalidate();
	if (p->count != 21) {
		return "tsens-profile";
	}
	for (unsigned i = 0; i < p->count; i++) {
		const struct hakios_thermal_sensor *s = &p->sensors[i];
		if (s->block > 1 || s->number >= (s->block ? 8u : 13u) ||
		    i != (s->block ? 13u : 0u) + s->number) {
			return "tsens-profile";
		}
		uint32_t word = rd(tm[s->block] + TM_STATUS(s->number));
		int32_t v = (int32_t)(word << 20) >> 20;
		if (word == UINT32_MAX || !(word & TM_VALID) || v < TEMP_MIN_TENTHS || v > TEMP_MAX_TENTHS) {
			continue;
		}
		mask |= UINT64_C(1) << i;
		if (v > hottest) {
			hottest = v;
		}
	}
	if (mask != HAKIOS_HEALTH_SDM845_MASK || hottest >= 950) {
		hakios_say("health26: TSENS mask=%llx maximum_mc=%d\n",
		    (unsigned long long)mask, mask ? hottest * 100 : -273000);
		return hottest >= 950 ? "tsens-hot" : "tsens-incomplete";
	}
	hakios_health_thermal_publish(start_ns, HAKIOS_HEALTH_SOURCE_TSENS_SDM845,
	    mask, HAKIOS_HEALTH_SDM845_MASK, hottest * 100);
	return NULL;
}

static void
end_diag(const char *why)
{
	if (halted) {
		return;
	}
	halted = true;
	hakios_health_battery_invalidate();
	hakios_health_thermal_invalidate();
	hakios_say("health26: stop reason=%s samples=%u stop_failed=%u restore_failed=%u\n",
	    why, samples, (unsigned)stop_failed, (unsigned)restore_failed);
	loader_health_stop();
}

static enum hakios_health_status
check(struct hakios_health_snapshot *s)
{
	return hakios_health_check(HAKIOS_HEALTH_SOURCE_BQ274XX,
	           HAKIOS_HEALTH_SOURCE_TSENS_SDM845, HAKIOS_HEALTH_SDM845_MASK, s);
}

static void
health_tick(__unused thread_call_param_t p0, __unused thread_call_param_t p1)
{
	struct hakios_health_snapshot s;
	uint64_t now = hakios_health_now_ns(), deadline;
	if (halted) {
		return;
	}
	if (!loader_health_ready() || !now || now <= last_check) {
		end_diag("return-or-clock");
		return;
	}
	/* Check the previous lease before replacement, including delayed polls. */
	if (samples && (check(&s) != HAKIOS_HEALTH_READY || now < s.thermal.started_ns || now < s.battery.started_ns)) {
		end_diag("expired-or-unavailable");
		return;
	}
	if (!samples || now - s.thermal.started_ns >= 2 * NSEC_PER_SEC) {
		const char *why = measure_thermal();
		if (why) {
			end_diag(why);
			return;
		}
	}
	if ((!samples || now - s.battery.started_ns >= (uint64_t)SAMPLE_MS * NSEC_PER_MSEC) &&
	    !measure_battery()) {
		end_diag("gauge-or-restore");
		return;
	}
	enum hakios_health_status status = check(&s);
	hakios_say("health26: seq=%u status=%u soc=%d battery_mc=%d battery_flags=%x maximum_mc=%d mask=%llx bq_gen=%llu tm_gen=%llu\n",
	    samples, (unsigned)status, s.battery.sample_valid ? s.battery.soc : -1,
	    s.battery.sample_valid ? s.battery.temperature_mc : -273000, s.battery.safety_flags,
	    s.thermal.sample_valid ? s.thermal.maximum_mc : -273000, (unsigned long long)s.thermal.valid_mask,
	    (unsigned long long)s.battery.generation, (unsigned long long)s.thermal.generation);
	if (status != HAKIOS_HEALTH_READY) {
		end_diag("health-check");
		return;
	}
	last_check = s.checked_ns;
	samples++;
	clock_interval_to_deadline(1, NSEC_PER_SEC, &deadline);
	thread_call_enter_delayed(poll_call, deadline);
}

void
fajita_health_init(void)
{
	if (argument("health_diag", NULL) || argument("health_diag", "0")) {
		return;
	}
	const struct hakios_board *board = hakios_board();
	if (!board || strcmp(board->name, "fajita") || strcmp(board->soc, "sdm845")) {
		end_diag("board");
		return;
	}
	if (!profile() || !loader_health_ready() || PE_state.video.v_baseAddr != 0x9d400000UL ||
	    ml_get_max_cpu_number() != 0) {
		end_diag("profile");
		return;
	}
	uint64_t midr = read_midr();
	uint32_t part = (midr >> 4) & 0xfff;
	if (((midr >> 24) & 0xff) != 0x51 || (part != 0x802 && part != 0x803)) {
		end_diag("midr");
		return;
	}
	poll_call = thread_call_allocate(health_tick, NULL);
	if (!poll_call) {
		end_diag("allocation");
		return;
	}
	for (unsigned i = 0; i < 2; i++) {
		tm[i] = ml_io_map(hakios_thermal_sdm845.tm_pa[i], TM_SIZE);
		if (!tm[i]) {
			end_diag("tsens-map");
			return;
		}
	}
	pins = ml_io_map(GPIO55_PA, 0x2000);
	if (!pins) {
		end_diag("gpio-map");
		return;
	}
	hakios_say("health26: begin period_s=1 thermal_s=2 gauge_s=5\n");
	health_tick(NULL, NULL);
}
