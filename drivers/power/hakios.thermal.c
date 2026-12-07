/*
 * The SoC's temperature sensors: sysctl kern.hakios.thermal_*, a line in the log, and a stop for a phone that is
 * getting too hot to be left alone. Only with boot-arg thermal=1.
 *
 * HAKIOS_THERMAL_SDM845 selects the 21-channel profile, requires Kryo 385 MIDR,
 * and rejects TM overrides. A build without that profile rejects SDM845 MIDR.
 * thermal=1 remains the sole hardware-enable gate; no extra runtime selector.
 * The following hardware/history notes describe only the old reference path;
 * neither they nor a valid status bit prove hardware conversion freshness on SDM845.
 * Partial samples revoke exported temperatures and health admission, but known hot
 * channels still count toward the three-sample stop. No MMIO writes are introduced.
 *
 * Reference history. The chip has two blocks of temperature sensors ("TSENS", dt: tsens@c222000 and tsens@c223000,
 * compatible qcom,tsens26xx, which Linux's tsens-v2.c drives): 15 sensors in the first (the CPU cores, the CPU
 * subsystem, the always-on block) and 12 in the second (the GPU, the neural processors, video, memory, the
 * modem, the camera). The blocks measure by themselves, all the time, and keep the last reading of each sensor in
 * a status word that anyone may read: bits [11:0] the temperature in tenths of a degree, signed, and bit 21 set
 * when there is a reading. THIS DRIVER ONLY READS those words (one 32-bit load each); it writes nothing, it
 * takes no interrupt and it sets no threshold. Calibration is the firmware's: the blocks are calibrated from the
 * fuses by the secure side before the operating system runs (Linux's tsens does it too, from the QFPROM, for its
 * own use of the raw codes; the status words used here are already degrees).
 *
 * What a temperature is worth. A reading is believed when it has its valid bit and lies between -40 and 160
 * degrees; anything else is a sensor that is not connected, or not yet measured, and is left out of the maximum.
 * The table of sensors (names, which block, which number, and the temperatures at which the vendor slows
 * things down and gives up) is the phone's own device tree's thermal-zones, made by tools/dt-thermal.py: the
 * numbers are the vendor's, not ours.
 *
 * What it does with them.
 *   - every thermal_poll milliseconds (default 2000) it reads all sensors;
 *   - sysctl kern.hakios.thermal_max_mc (the hottest, in millidegrees), thermal_hottest (its name),
 *     thermal_sensors ("cpu-0-0=41.2 ... " in degrees), thermal_reads;
 *   - a line in the log (and the loader's log) every thermal_log seconds (default 60) and at once when the
 *     hottest sensor crosses a multiple of 5 degrees upwards from 60;
 *   - the stop: when the hottest valid sensor reads at least thermal_stop degrees three times in a row (default
 *     105; thermal_stop=0 turns the stop off), it says so and hands control back to the boot loader the way
 *     "xl stop" does (the GPU, Wi-Fi and audio DSP given back first). The vendor starts to slow the CPU at 108 to
 *     112 degrees; 105 is below that on purpose, because nothing here slows anything down: the stop is the whole
 *     protection, and it is for a phone left running unattended. It is a stop of the run, not a repair: a hot phone
 *     is hot for minutes after.
 *
 * Status (what has and has not been seen): RUN ON THE PHONE (POCO X5 Pro, 2026-10-27, four runs): the status-word layout
 * (from Linux's tsens-v2.c as remembered, the same as drivers/gpu/hakios.adreno.c reads for the GPU's two sensors) is right:
 * 27 of 27 sensors have a reading, 33.3 to 39.5 degrees on a phone at rest, the CPU cores a degree or two above the rest, the
 * values move between runs; kern.hakios.thermal_* are read from user space (userland/src/hello.c with hello_wait=). NOT yet
 * seen: the stop (thermal_stop) firing, a phone under load, a reading above 40 degrees. The sensors are the device tree's; whether
 * the phone's own tree is the reference one (devices/redwood/prebuilt/device-tree.dtb) was not compared sensor by sensor.
 * Not run in QEMU, and thermal=1 must not be given there: it has no such blocks, and a load from an address it does not map faults.
 *
 * Boot-args:
 *   thermal=1          read the sensors
 *   thermal_poll=<ms>  how often (200 to 60000; 2000)
 *   thermal_log=<s>    a summary line this often (0: only on a rise; 60)
 *   thermal_stop=<C>   stop the run at this temperature (0: never; 105)
 *   thermal_tm0=<pa>, thermal_tm1=<pa>  the two blocks' readings, when this is not the reference phone
 *                      (0xc263000 and 0xc265000)
 */
#include <stdint.h>
#include <kern/clock.h>
#include <kern/startup.h>
#include <kern/thread_call.h>
#include <libkern/libkern.h>
#include <mach/mach_types.h>
#include <pexpert/pexpert.h>
#include <sys/hakios.health.h>
#include <sys/hakios.thermal.h>
#include <sys/sysctl.h>
#include <sys/systm.h>

extern vm_offset_t ml_io_map(vm_offset_t phys_addr, vm_size_t size);
extern void loader_log_putc(char c);
extern void loader_return(void);
extern void loader_stop_native_media(void);
extern void hakios_var_save_on_return(void);
extern void hakios_adreno_stop(void);
extern void hakios_wifi_stop(void);
extern void hakios_adsp_stop(void);

SYSCTL_DECL(_kern_hakios);

static int say(const char *format, ...) __printflike(1, 2);

static int
say(const char *format, ...)
{
	char line[700];                                 /* the line of all the sensors is the long one */
	va_list list;

	va_start(list, format);
	vsnprintf(line, sizeof(line), format, list);
	va_end(list);
	for (const char *c = line; *c != 0; c++) {
		loader_log_putc(*c);
	}
	return printf("%s", line);
}

#define TM_SIZE                 0x200
#define TM_STATUS(sensor)       (0xa0 + 4 * (sensor))           /* one word a sensor */
#define TM_VALID                (1u << 21)
#define TEMP_MIN_TENTHS         (-400)
#define TEMP_MAX_TENTHS         1600

/* Historical 27-channel reference profile; never SDM845 admission evidence.
 * Unused vendor threshold columns removed; thermal_stop remains explicit policy. */
static const struct hakios_thermal_sensor reference_sensors[] = {
	{ "aoss-0", 0, 0 },
	{ "cpu-0-0", 0, 1 },
	{ "cpu-0-1", 0, 2 },
	{ "cpu-0-2", 0, 3 },
	{ "cpu-0-3", 0, 4 },
	{ "cpuss-0", 0, 5 },
	{ "cpuss-1", 0, 6 },
	{ "cpu-1-0", 0, 7 },
	{ "cpu-1-1", 0, 8 },
	{ "cpu-1-2", 0, 9 },
	{ "cpu-1-3", 0, 10 },
	{ "cpu-1-4", 0, 11 },
	{ "cpu-1-5", 0, 12 },
	{ "cpu-1-6", 0, 13 },
	{ "cpu-1-7", 0, 14 },
	{ "aoss-1", 1, 0 },
	{ "gpuss-0", 1, 1 },
	{ "gpuss-1", 1, 2 },
	{ "nspss-0", 1, 3 },
	{ "nspss-1", 1, 4 },
	{ "video", 1, 5 },
	{ "ddr", 1, 6 },
	{ "mdmss-0", 1, 7 },
	{ "mdmss-1", 1, 8 },
	{ "mdmss-2", 1, 9 },
	{ "mdmss-3", 1, 10 },
	{ "camera-0", 1, 11 },
};
#define MAX_SENSORS     27
static const struct hakios_thermal_sensor *sensors = reference_sensors;
static unsigned nsensors = MAX_SENSORS;
static unsigned health_source = HAKIOS_HEALTH_SOURCE_TSENS_REFERENCE;
#define REFERENCE_TM0   0xc263000u
#define REFERENCE_TM1   0xc265000u

static vm_offset_t tm_va[2];
static uint32_t tm_pa[2] = { REFERENCE_TM0, REFERENCE_TM1 };
static int thermal_valid;                      /* 0 unavailable, 1 partial, 2 complete */
static uint32_t poll_ms = 2000, log_seconds = 60, stop_celsius = 105;
static uint64_t last_log, reads;
static int strikes, last_step;
static bool stopping;

static int thermal_max_mc = -273000;
static char thermal_hottest[16] = "";
static char thermal_list[MAX_SENSORS * 24 + 8];
static int thermal_reads_value;

SYSCTL_INT(_kern_hakios, OID_AUTO, thermal_valid, CTLFLAG_RD | CTLFLAG_LOCKED, &thermal_valid, 0,
    "0 unavailable, 1 partial, 2 complete software sample; not hardware freshness or camera admission");
SYSCTL_INT(_kern_hakios, OID_AUTO, thermal_max_mc, CTLFLAG_RD | CTLFLAG_LOCKED, &thermal_max_mc, 0,
    "complete-sample maximum in millidegrees (-273000: incomplete/unavailable)");
SYSCTL_STRING(_kern_hakios, OID_AUTO, thermal_hottest, CTLFLAG_RD | CTLFLAG_LOCKED, thermal_hottest, 0, "the name of that sensor");
SYSCTL_STRING(_kern_hakios, OID_AUTO, thermal_sensors, CTLFLAG_RD | CTLFLAG_LOCKED, thermal_list, 0,
    "every sensor and its temperature in degrees: \"cpu-0-0=41.2 gpuss-0=38.0 ...\"");
SYSCTL_INT(_kern_hakios, OID_AUTO, thermal_reads, CTLFLAG_RD | CTLFLAG_LOCKED, &thermal_reads_value, 0, "how many times the sensors were read");

/* For other drivers (a GPU or modem that wants to back off): the hottest temperature, in millidegrees; -273000: not read. */
int
hakios_thermal_max_mc(void)
{
	return thermal_max_mc;
}

static thread_call_t call;

static void
text_of(char *out, size_t size, int32_t tenth)
{
	int whole = tenth / 10, frac = tenth % 10;

	snprintf(out, size, "%s%d.%d", (tenth < 0 && whole == 0) ? "-" : "", whole, frac < 0 ? -frac : frac);
}

static void
look(void)
{
	uint64_t started_ns = hakios_health_now_ns();
	uint64_t valid_mask = 0, required_mask = (UINT64_C(1) << nsensors) - 1;
	int32_t hottest = INT32_MIN;
	unsigned hot = 0, good = 0;
	char list[sizeof(thermal_list)], one[16];

	hakios_health_thermal_invalidate();
	thermal_valid = 0;
	thermal_max_mc = -273000;
	thermal_hottest[0] = thermal_list[0] = 0;
	list[0] = 0;
	for (unsigned i = 0; i < nsensors; i++) {
		uint32_t status = *(volatile uint32_t *)(tm_va[sensors[i].block] + TM_STATUS(sensors[i].number));
		int32_t value = (int32_t)(status << 20) >> 20;

		if (status == UINT32_MAX || !(status & TM_VALID) || value < TEMP_MIN_TENTHS || value > TEMP_MAX_TENTHS) {
			continue;
		}
		valid_mask |= UINT64_C(1) << i;
		good++;
		if (value > hottest) {
			hottest = value;
			hot = i;
		}
		text_of(one, sizeof(one), value);
		if (strlen(list) + strlen(sensors[i].name) + strlen(one) + 3 < sizeof(list)) {
			strlcat(list, sensors[i].name, sizeof(list));
			strlcat(list, "=", sizeof(list));
			strlcat(list, one, sizeof(list));
			strlcat(list, " ", sizeof(list));
		}
	}
	reads++;
	thermal_reads_value = (int)reads;
	if (good == 0) {
		strikes = 0; /* an unknown sample breaks three consecutive hot samples */
		return;
	}
	thermal_valid = 1;
	if (valid_mask == required_mask) {
		strlcpy(thermal_list, list, sizeof(thermal_list));
		strlcpy(thermal_hottest, sensors[hot].name, sizeof(thermal_hottest));
		thermal_max_mc = hottest * 100;
		thermal_valid = 2;
		hakios_health_thermal_publish(started_ns, health_source,
		    valid_mask, required_mask, thermal_max_mc);
	}
	/* A partial sample cannot admit work, but its known hot sensors still stop it. */

	uint64_t now = mach_absolute_time(), seconds;
	int step = hottest >= 600 ? hottest / 50 : 0;           /* a step each 5 degrees from 60 */

	absolutetime_to_nanoseconds(now - last_log, &seconds);
	seconds /= NSEC_PER_SEC;
	if (step > last_step || last_log == 0 || (log_seconds != 0 && seconds >= log_seconds)) {
		text_of(one, sizeof(one), hottest);
		say("thermal: %u of %u sensors read; hottest %s at %s C; %s\n", good, nsensors, sensors[hot].name, one, list);
		last_log = now;
	}
	last_step = step;

	if (stop_celsius != 0 && hottest >= (int32_t)stop_celsius * 10) {
		strikes++;
	} else {
		strikes = 0;
	}
	if (strikes >= 3 && !stopping) {
		stopping = true;
		hakios_health_thermal_invalidate();
		text_of(one, sizeof(one), hottest);
		say("\n--- thermal: %s reads %s C, at or above thermal_stop=%u three times in a row: back to the loader ---\n",
		    sensors[hot].name, one, stop_celsius);
		loader_stop_native_media();
		hakios_var_save_on_return();
		hakios_adreno_stop();
		hakios_wifi_stop();
		hakios_adsp_stop();
		loader_return();
	}
}

static void
tick(__unused thread_call_param_t p0, __unused thread_call_param_t p1)
{
	uint64_t deadline;

	if (stopping) {
		return;
	}
	look();
	if (stopping) { /* loader_return may fail/return; do not restart sampling or admission */
		return;
	}
	clock_interval_to_deadline(poll_ms, NSEC_PER_MSEC, &deadline);
	thread_call_enter_delayed(call, deadline);
}

__startup_func
static void
thermal_init(void)
{
	uint32_t enabled = 0, value;

	if (!PE_parse_boot_argn("thermal", &enabled, sizeof(enabled)) || enabled != 1) {
		return;
	}
	hakios_health_thermal_invalidate();
	uint64_t midr = __builtin_arm_rsr64("MIDR_EL1");
	uint32_t impl = (uint32_t)(midr >> 24) & 0xff;
	uint32_t part = (uint32_t)(midr >> 4) & 0xfff;
	bool is_sdm845 = impl == 0x51 && (part == 0x802 || part == 0x803);
#if HAKIOS_THERMAL_SDM845
	uint32_t override;
	if (!is_sdm845) {
		say("thermal: SDM845 profile requires Kryo 385 MIDR; off\n");
		return;
	}
	if (PE_parse_boot_argn("thermal_tm0", &override, sizeof(override)) ||
	    PE_parse_boot_argn("thermal_tm1", &override, sizeof(override))) {
		say("thermal: SDM845 TM overrides forbidden; off\n");
		return;
	}
	sensors = hakios_thermal_sdm845.sensors;
	nsensors = hakios_thermal_sdm845.count;
	tm_pa[0] = hakios_thermal_sdm845.tm_pa[0];
	tm_pa[1] = hakios_thermal_sdm845.tm_pa[1];
	health_source = HAKIOS_HEALTH_SOURCE_TSENS_SDM845;
#else
	if (is_sdm845) {
		say("thermal: SDM845 profile not built; off\n");
		return;
	}
	(void)PE_parse_boot_argn("thermal_tm0", &tm_pa[0], sizeof(tm_pa[0]));
	(void)PE_parse_boot_argn("thermal_tm1", &tm_pa[1], sizeof(tm_pa[1]));
#endif
	/* Validate the static profile before any mapping or MMIO. */
	if (nsensors == 0 || nsensors > MAX_SENSORS) {
		say("thermal: invalid sensor count; off\n");
		return;
	}
	for (unsigned i = 0; i < nsensors; i++) {
		if (sensors[i].block >= 2 || sensors[i].number >= (TM_SIZE - TM_STATUS(0)) / 4) {
			say("thermal: invalid sensor address; off\n");
			return;
		}
	}
	if (PE_parse_boot_argn("thermal_poll", &value, sizeof(value)) && value >= 200 && value <= 60000) {
		poll_ms = value;
	}
	if (PE_parse_boot_argn("thermal_log", &value, sizeof(value)) && value <= 86400) {
		log_seconds = value;
	}
	if (PE_parse_boot_argn("thermal_stop", &value, sizeof(value)) && value <= 160) {
		stop_celsius = value;
	}
	for (unsigned b = 0; b < 2; b++) {
		tm_va[b] = ml_io_map(tm_pa[b], TM_SIZE);
		if (tm_va[b] == 0) {
			say("thermal: could not map the sensors' block at %#x; off\n", tm_pa[b]);
			return;
		}
	}
	call = thread_call_allocate(tick, NULL);
	if (call == NULL) {
		say("thermal: could not allocate poll call; off\n");
		return;
	}
	say("thermal: %u sensors in two blocks (%#x, %#x), every %u ms; stop at %u C%s\n", nsensors, tm_pa[0], tm_pa[1], poll_ms,
	    stop_celsius, stop_celsius ? "" : " (off)");
	tick(NULL, NULL);
}
STARTUP(EARLY_BOOT, STARTUP_RANK_LAST, thermal_init);
