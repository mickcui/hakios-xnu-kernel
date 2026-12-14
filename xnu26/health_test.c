/* SPDX-License-Identifier: BSD-2-Clause
 * Compile the assembled driver and the health core; fake only the kernel,
 * clock and register boundary. One fresh process for each scenario. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include <stdlib.h>
#include "battery_state.h"
#define FAJITA_HEALTH_TEST 1
#define HAKIOS_HEALTH_HOST_TEST 1
#define __unused __attribute__((unused))
#define NSEC_PER_SEC 1000000000ULL
#define NSEC_PER_MSEC 1000000ULL
#define NSEC_PER_USEC 1000ULL
typedef uintptr_t vm_offset_t;
typedef void *thread_call_param_t;
typedef void (*thread_call_t)(void *, void *);
struct hakios_board { const char *name, *soc; };
static struct hakios_board board = { "fajita", "sdm845" };
static struct { struct { uintptr_t v_baseAddr; } video; } PE_state = { {0x9d400000} };
static uint64_t ticks = NSEC_PER_SEC, midr = 0x51008020;
static uint64_t mach_absolute_time(void) { return ticks += 1000; }
static void nanoseconds_to_absolutetime(uint64_t t, uint64_t *a) { *a = t; }
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *n) { *n = t; }
static void sync_pins(void) {}
static unsigned maps, reads, writes, schedules, exits, tm_reads, chip, map_fail, max_cpu;
static unsigned edge, nack, issue, fault, missing, hot;
static bool ready = true, alloc_fail, stuck, gpio_lost, null_board;
static uint32_t ctl[2] = { 0x43, 0x83 }, latch[2] = { 2, 0 };
static uint16_t words[] = { 3031, 4100, 8, 3200, 4000, 0xff9c, 80, 4000, 8 };
static uint32_t temp = 420;
static char args[512] = "cpus=1 ufs=0 battery=1 battery_bq=1 battery_stop=20 battery_stop_poll=5 "
    "thermal=1 thermal_stop=95 health_diag=1 loader_return_after=60";
static char logbuf[8192];
static int hakios_say(const char *fmt, ...) __attribute__((format(printf,1,2)));
static int hakios_say(const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	size_t n = strlen(logbuf);
	int r = vsnprintf(logbuf+n, sizeof(logbuf)-n, fmt, ap);
	va_end(ap);
	assert(r > 0 && n + r < sizeof(logbuf));
	return r;
}
static uint64_t read_midr(void) { return midr; }
static unsigned ml_get_max_cpu_number(void) { return max_cpu; }
static char *PE_boot_args(void) { return args; }
static const struct hakios_board *hakios_board(void) { return null_board ? NULL : &board; }
static thread_call_t thread_call_allocate(thread_call_t fn, void *p)
{
	assert(!p); return alloc_fail ? NULL : fn;
}
static void clock_interval_to_deadline(unsigned i, uint64_t unit, uint64_t *d)
{
	assert(i == 1 && unit == NSEC_PER_SEC); *d = ticks + unit;
}
static void thread_call_enter_delayed(thread_call_t fn, uint64_t d)
{
	assert(fn && d == ticks + NSEC_PER_SEC); schedules++;
}
static vm_offset_t ml_io_map(vm_offset_t pa, size_t n)
{
	const vm_offset_t expected[] = {0x0c263000, 0x0c265000, 0x03937000};
	assert(maps < 3 && pa == expected[maps] && n == (maps == 2 ? 0x2000 : 0x200));
	return ++maps == map_fail ? 0 : pa;
}
bool loader_health_ready(void) { return ready; }
void loader_health_stop(void) { exits++; ready = false; }
static uint32_t rd(vm_offset_t);
static void wr(vm_offset_t, uint32_t);
#include "health_core.c"
#include "thermal_sdm845.c"
#include "fajita_health.c"

/* 47 rising edges per register including repeated START and STOP. Check the
 * actual transmitted bits, then drive the gauge's ACK and little-endian data. */
static unsigned sda_bit(void)
{
	unsigned bit = edge % 47;
	if (bit == 9 || bit == 18 || bit == 28) return nack == bit;
	if (bit >= 29 && bit <= 36) return (words[((edge-1)/47)%9] >> (36-bit)) & 1;
	if (bit >= 38 && bit <= 45) return (words[((edge-1)/47)%9] >> (53-bit)) & 1;
	if (edge && !bit && issue == 1) return 0;
	return !(ctl[0] & GPIO_OE);
}

static uint32_t rd(vm_offset_t pa)
{
	reads++;
	for (unsigned i = 0; i < 2; i++) {
		if (pa >= tm[i] && pa < tm[i] + TM_SIZE) {
			unsigned j = (pa - tm[i] - 0xa0)/4, k = j + 1 + (i ? 13 : 0);
			assert(pa == tm[i] + 0xa0 + j*4 && j < (i ? 8u : 13u));
			assert(k == tm_reads++%21+1);
			if (k == missing) return issue == 2 ? UINT32_MAX : 0;
			return TM_VALID | (k == hot ? 950u : (temp & 0xfff));
		}
	}
	assert(pins && (pa == pins || pa == pins+4 || pa == pins+4096 || pa == pins+4100));
	unsigned i = (pa-pins)/4096;
	if (!writes && gpio_lost) return UINT32_MAX;
	if (!(pa & 4)) return ctl[i];
	if (!owned || restoring) return latch[i] | 1;
	return latch[i] | (i ? !stuck : sda_bit());
}

static void wr(vm_offset_t pa, uint32_t v)
{
	assert(owned && pins && (pa == pins || pa == pins+4 || pa == pins+4096 || pa == pins+4100));
	unsigned i = (pa-pins)/4096;
	writes++;
	if (pa & 4) {
		assert(v == 0 || (restoring && v == 2));
		latch[i] = (restoring && fault == 2 && !i && v == 2) ? 0 : v;
		return;
	}
	if (restoring && v == saved_cfg[i] && fault == 1 && i == 1) return;
	if (!restoring && i && (ctl[i] & GPIO_OE) && !(v & GPIO_OE)) {
		static const uint8_t regs[] = { 2,4,6,12,14,16,28,60,6 };
		unsigned bit = ++edge % 47, word = ((edge-1)/47)%9;
		bool high = !(ctl[0] & GPIO_OE);
		if (!nack && !chip) {
			if (bit >= 1 && bit <= 8) assert(high == ((0xaa >> (8-bit)) & 1));
			if (bit >= 10 && bit <= 17) assert(high == ((regs[word] >> (17-bit)) & 1));
			if (bit >= 20 && bit <= 27) assert(high == ((0xab >> (27-bit)) & 1));
			if (bit == 37 || !bit) assert(!high);
			if (bit == 46 || bit == 19) assert(high);
		}
	}
	ctl[i] = v;
}

static void stopped(const char *why, bool safe)
{
	assert(exits == 1 && halted && strstr(logbuf, why) && check(NULL) != HAKIOS_HEALTH_READY);
	unsigned before = writes, queued = schedules;
	health_tick(NULL, NULL);
	end_diag("second");
	assert(exits == 1 && writes == before && schedules == queued);
	assert(fajita_health_quiesce() == safe && writes == before);
	if (safe && writes) assert(ctl[0] == 0x43 && ctl[1] == 0x83 && latch[0] == 2 && !latch[1]);
}

#define CASE(s) (!strcmp(name, s))
int main(int argc, char **argv)
{
	assert(argc == 2);
	const char *name = argv[1], *why = NULL;
	bool safe = true;
	if (CASE("off") || CASE("absent")) {
		strcpy(args, CASE("off") ? "health_diag=0" : "battery=1 battery_bq=1 thermal=1");
		fajita_health_init();
		assert(!maps && !reads && !writes && !exits && !schedules);
		assert(fajita_health_quiesce());
		return 0;
	}
	if (!strncmp(name, "omit-", 5) || !strncmp(name, "extra-", 6)) {
		if (*name == 'o') {
			char *p = strstr(args, name+5);
			assert(p && (p == args || p[-1] == ' '));
			*p = 'X';
		} else {
			strcat(args, " "); strcat(args, name+6);
		}
		why = "reason=profile";
	} else if (CASE("board")) { board.name = "qemu-virt"; why = "reason=board"; }
	else if (CASE("soc")) { board.soc = "sm7350"; why = "reason=board"; }
	else if (CASE("unknown")) { null_board = true; why = "reason=board"; }
	else if (CASE("framebuffer")) { PE_state.video.v_baseAddr = 0; why = "reason=profile"; }
	else if (CASE("smp")) { max_cpu = 3; why = "reason=profile"; }
	else if (CASE("not-armed")) { ready = false; why = "reason=profile"; }
	else if (CASE("impl")) { midr = 0x41008020; why = "reason=midr"; }
	else if (CASE("part")) { midr = 0x51008010; why = "reason=midr"; }
	else if (CASE("allocation")) { alloc_fail = true; why = "reason=allocation"; }
	if (why) {
		fajita_health_init(); stopped(why, true);
		assert(!maps && !reads && !writes && !schedules);
		return 0;
	}
	if (!strncmp(name, "map-", 4)) {
		map_fail = atoi(name+4);
		fajita_health_init();
		stopped(map_fail == 3 ? "gpio-map" : "tsens-map", true);
		assert(maps == map_fail && !reads && !writes);
		return 0;
	}
	if (!strncmp(name, "missing-", 8)) { missing = atoi(name+8); why = "tsens-incomplete"; }
	else if (CASE("ones")) { missing = 1; issue = 2; why = "tsens-incomplete"; }
	else if (CASE("hot")) { hot = 21; why = "tsens-hot"; }
	else if (CASE("partial-hot")) { hot = 2; missing = 8; why = "tsens-hot"; }
	else if (CASE("too-cold")) { temp = (uint32_t)-401; why = "tsens-incomplete"; }
	else if (CASE("too-high")) { temp = 1601; why = "tsens-incomplete"; }
	if (why) {
		fajita_health_init(); stopped(why, true);
		assert(tm_reads == 21 && !writes && !schedules);
		return 0;
	}
	if (CASE("snapshot")) { gpio_lost = true; why = "gauge-or-restore"; }
	else if (CASE("nack")) { nack = 18; why = "gauge-or-restore"; }
	else if (CASE("scl-stuck")) { stuck = true; why = "gauge-or-restore"; }
	else if (CASE("stop-fault")) { issue = 1; safe = false; why = "stop_failed=1"; }
	else if (CASE("cfg-fault")) { fault = 1; safe = false; why = "restore_failed=1"; }
	else if (CASE("io-fault")) { fault = 2; safe = false; why = "restore_failed=1"; }
	else if (CASE("unstable")) { words[8]++; why = "gauge-or-restore"; }
	else if (CASE("bad-soc")) { words[6] = 101; why = "gauge-or-restore"; }
	else if (CASE("low")) { words[6] = 20; why = "status=9 "; }
	else if (CASE("empty")) { words[6] = 0; why = "status=9 "; }
	else if (CASE("ot")) { words[8] = words[2] |= 0x8000; why = "status=10 "; }
	else if (CASE("battery-hot")) { words[0] = 3331; why = "status=10 "; }
	else if (CASE("edge")) { words[0] = 3330; words[6] = 21; temp = 949; midr = 0x51008030; }
	else if (CASE("negative")) { temp = (uint32_t)-400; }
	else if (CASE("whitelist")) {
		uint16_t val = 0;
		for (unsigned i = 0; i <= 255; i++) {
			if (i == 2 || i == 4 || i == 6 || i == 12 || i == 14 || i == 16 || i == 28 || i == 60) continue;
			assert(!read_word((uint8_t)i, &val));
		}
		assert(!reads && !writes);
		return 0;
	}
	if (!strncmp(name, "park-", 5)) {
		pins = 0x03937000; owned = true; chip = 1;
		memcpy(saved_io, latch, sizeof(latch)); memcpy(saved_cfg, ctl, sizeof(ctl));
		stuck = CASE("park-stuck"); restoring = CASE("park-restore"); fault = CASE("park-lost");
		assert(fajita_health_quiesce() == CASE("park-ok"));
		if (restoring) assert(!writes);
		else assert(!owned && writes);
		unsigned before = writes;
		assert(fajita_health_quiesce() == CASE("park-ok") && writes == before);
		return 0;
	}
	fajita_health_init();
	if (why) {
		stopped(why, safe);
		assert(!schedules && (!writes == gpio_lost));
		return 0;
	}
	assert(edge == 9*47 && schedules == 1 && samples == 1 && !exits && tm_reads == 21);
	assert(ctl[0] == 0x43 && ctl[1] == 0x83 && latch[0] == 2 && !latch[1]);
	assert(check(NULL) == HAKIOS_HEALTH_READY && !owned);
	if (CASE("periodic")) {
		for (int n = 1; n <= 10; n++) {
			ticks += NSEC_PER_SEC;
			poll_call(NULL, NULL);
			assert(!exits && samples == 1u+n && samples == schedules);
			assert(edge == 9u*47*(1+n/5) && tm_reads == 21u*(1+n/2));
		}
	} else if (CASE("negative")) assert(strstr(logbuf, "maximum_mc=-40000 "));
	else if (CASE("edge")) assert(strstr(logbuf, "soc=21 battery_mc=59900 battery_flags=0 maximum_mc=94900 "));
	else {
		unsigned before = writes;
		ticks += NSEC_PER_SEC;
		why = "expired-or-unavailable";
		if (CASE("late")) ticks += 3*NSEC_PER_SEC;
		else if (CASE("invalidated")) hakios_health_battery_invalidate();
		else if (CASE("clock")) { ticks = 1; why = "return-or-clock"; }
		else if (CASE("ending")) { ready = false; why = "return-or-clock"; }
		else if (CASE("hot-next")) { ticks += NSEC_PER_SEC; hot = 13; why = "tsens-hot"; }
		else if (CASE("battery-late")) {
			ticks += 9*NSEC_PER_SEC;
			hakios_health_thermal_publish(ticks, 3, HAKIOS_HEALTH_SDM845_MASK, HAKIOS_HEALTH_SDM845_MASK, 30000);
		} else assert(0);
		poll_call(NULL, NULL); stopped(why, true);
		assert(writes == before && schedules == 1);
	}
	return 0;
}
