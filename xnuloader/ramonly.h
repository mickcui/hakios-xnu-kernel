/* Pure policy helpers shared by the diagnostic loader and its host tests.
 * This is a diagnostic build, not a sandbox for an arbitrary kernel. Only use
 * a reviewed kernel and RAM images. The default profile excludes storage/modem;
 * Wi-Fi requires a separate, stricter command-line allowlist and read-only mailbox. */
#ifndef HAKIOS_LOADER_RAMONLY_H
#define HAKIOS_LOADER_RAMONLY_H

#ifndef LOADER_RAM_ONLY
#define LOADER_RAM_ONLY 0
#endif
#if LOADER_RAM_ONLY != 0 && LOADER_RAM_ONLY != 1
#error LOADER_RAM_ONLY must be 0 or 1
#endif
#ifndef LOADER_WIFI_READ_ONLY
#define LOADER_WIFI_READ_ONLY 0
#endif
#if LOADER_WIFI_READ_ONLY != 0 && LOADER_WIFI_READ_ONLY != 1
#error LOADER_WIFI_READ_ONLY must be 0 or 1
#endif
#if LOADER_WIFI_READ_ONLY && !LOADER_RAM_ONLY
#error Wi-Fi read-only policy requires all RAM-only write exclusions
#endif
#ifndef LOADER_UFS_READ_ONLY
#define LOADER_UFS_READ_ONLY 0
#endif
#if LOADER_UFS_READ_ONLY < 0 || LOADER_UFS_READ_ONLY > 8
#error LOADER_UFS_READ_ONLY must be 0..8
#endif
#if (LOADER_UFS_READ_ONLY == 3 || LOADER_UFS_READ_ONLY == 4 || LOADER_UFS_READ_ONLY == 8) && !defined(LOADER_UFS_ROOT_EPOCH)
#error The N4/N6 profile requires the frozen epoch string
#endif
#if LOADER_UFS_READ_ONLY && (!LOADER_RAM_ONLY || LOADER_WIFI_READ_ONLY)
#error Native UFS requires a separate RAM-only build
#endif

/* A control build accepts the frozen system image length via the resident RAM transport. */
#ifndef LOADER_RAM_ROOT_BYTES
#define LOADER_RAM_ROOT_BYTES 0
#endif
#if LOADER_RAM_ROOT_BYTES < 0 || LOADER_RAM_ROOT_BYTES > 0xffffffffULL
#error The resident image must fit the 32-bit USB download length
#endif
#define LOADER_RAM_ROOT_CONTROL (LOADER_RAM_ROOT_BYTES != 0)
#if LOADER_RAM_ROOT_CONTROL && (!LOADER_RAM_ONLY || LOADER_WIFI_READ_ONLY || LOADER_UFS_READ_ONLY || !defined(LOADER_UFS_ROOT_EPOCH))
#error The RAM root control requires its own RAM-only build and a frozen epoch
#endif
#define LOADER_STRICT_RAM_PAYLOAD (LOADER_WIFI_READ_ONLY || LOADER_UFS_READ_ONLY || LOADER_RAM_ROOT_CONTROL)

#if LOADER_RAM_ONLY
#if !LOADER_UFS_READ_ONLY && !LOADER_RAM_ROOT_CONTROL
static int
ramonly_prefix(const char *s, unsigned n, const char *prefix)
{
	unsigned i = 0;
	while (prefix[i] != 0) {
		if (i >= n || s[i] != prefix[i]) {
			return 0;
		}
		i++;
	}
	return 1;
}
#endif

static int
ramonly_equal(const char *s, unsigned n, const char *text)
{
	unsigned i = 0;
	while (i < n && text[i] != 0 && s[i] == text[i]) {
		i++;
	}
	return i == n && text[i] == 0;
}

#if LOADER_WIFI_READ_ONLY
#include "wifi_readonly.h"
#endif

#if LOADER_UFS_READ_ONLY || LOADER_RAM_ROOT_CONTROL
/* Frozen N1 fajita profile. The data offset is in the installed 4 KiB blocks. */
#define UFS_N1_CMDLINE \
	"ufs=2 ufs_write=0 ufs_native=1 ufs_native_check=2 ufs_data_first=3145728 ufs_native_slots=1 " \
	"bootcpu=7 cpus=8 loader_return_after=180 thermal=1 thermal_stop=95 battery=1 battery_stop=20 " \
	"fg_charge=0 cpufreq=0 rmi4=0 buttons=0 dsibl=0 -v"

/* N2 boots a mockfs probe. The r16 kernel defaults are retained for ordinary boot. */
#define UFS_N2_CMDLINE \
	"ufs=2 ufs_write=0 ufs_native=1 ufs_native_check=3 ufs_data_first=3145728 ufs_native_slots=1 " \
	"bootcpu=7 cpus=8 loader_return_after=45 thermal=1 thermal_stop=95 battery=1 battery_stop=20 " \
	"fg_charge=0 cpufreq=0 rmi4=0 buttons=0 dsibl=0 gpu=0 wifi=0 mi8rp_mss=0 mi8rp=0 adsp8=0 haptic=0 torch=0 -v"

/* N4 switches from the small RAM bootstrap to the read-only system slice. */
#define UFS_N4_CMDLINE \
	"ufs=2 ufs_write=0 ufs_native=1 ufs_native_check=3 ufs_data_first=3145728 ufs_native_slots=1 " \
	"bootcpu=7 cpus=8 loader_return_after=120 thermal=1 thermal_stop=95 battery=1 battery_stop=20 " \
	"fg_charge=0 cpufreq=0 rmi4=0 buttons=0 dsibl=0 gpu=0 metal=0 wifi=0 mi8rp_mss=0 mi8rp=0 adsp8=0 haptic=0 torch=0 " \
	"sb_delay=8 epoch=" LOADER_UFS_ROOT_EPOCH " -v"

/* N4 R2 uses the archived r16 Metal pipeline while storage stays read-only. */
#define UFS_N4_DISPLAY_CMDLINE \
	"ufs=2 ufs_write=0 ufs_native=1 ufs_native_check=3 ufs_data_first=3145728 ufs_native_slots=1 " \
	"bootcpu=7 cpus=8 loader_return_after=120 thermal=1 thermal_stop=95 battery=1 battery_stop=20 " \
	"fg_charge=0 cpufreq=0 rmi4=0 buttons=0 dsibl=0 gpu=1 metal=1 wifi=0 mi8rp_mss=0 mi8rp=0 adsp8=0 haptic=0 torch=0 " \
	"metal_gmem_draws=0 ca_metallib=/redwood/share/ca-share/QuartzCore-default.metallib anim_max=1 " \
	"metal_defer=1 fb_source_lease=1 sb_delay=8 epoch=" LOADER_UFS_ROOT_EPOCH

/* N5.2 Phase A: bounded 64 KiB native write + sync + dual-path readback at darwin +10 GiB. */
#define UFS_N5_WRITE_CMDLINE \
	"ufs=2 ufs_write=0 ufs_native=1 ufs_native_check=4 ufs_data_first=3145728 ufs_native_slots=1 " \
	"bootcpu=7 cpus=8 loader_return_after=60 thermal=1 thermal_stop=95 battery=1 battery_stop=20 " \
	"fg_charge=0 cpufreq=0 rmi4=0 buttons=0 dsibl=0 -v"

/* N5.2 Phase B: cross-cold-boot persistence check + zero restore of the 64 KiB scratch window. */
#define UFS_N5_RESTORE_CMDLINE \
	"ufs=2 ufs_write=0 ufs_native=1 ufs_native_check=5 ufs_data_first=3145728 ufs_native_slots=1 " \
	"bootcpu=7 cpus=8 loader_return_after=60 thermal=1 thermal_stop=95 battery=1 battery_stop=20 " \
	"fg_charge=0 cpufreq=0 rmi4=0 buttons=0 dsibl=0 -v"

/* N5.3: 64 MiB writable native UFS scratch slice at darwin +10 GiB for end-to-end HFSX RW + persistence. */
#define UFS_N53_SCRATCH_CMDLINE \
	"ufs=2 ufs_write=0 ufs_native=1 ufs_native_check=6 ufs_data_first=3145728 ufs_native_slots=1 " \
	"bootcpu=7 cpus=8 loader_return_after=45 thermal=1 thermal_stop=95 battery=1 battery_stop=20 " \
	"fg_charge=0 cpufreq=0 rmi4=0 buttons=0 dsibl=0 gpu=0 wifi=0 mi8rp_mss=0 mi8rp=0 adsp8=0 haptic=0 torch=0 -v"

/* N6 300s soak: identical to N4 display read-only profile with a 300-second runtime limit. */
#define UFS_N6_SOAK300_CMDLINE \
	"ufs=2 ufs_write=0 ufs_native=1 ufs_native_check=3 ufs_data_first=3145728 ufs_native_slots=1 " \
	"bootcpu=7 cpus=8 loader_return_after=300 thermal=1 thermal_stop=95 battery=1 battery_stop=20 " \
	"fg_charge=0 cpufreq=0 rmi4=0 buttons=0 dsibl=0 gpu=1 metal=1 wifi=0 mi8rp_mss=0 mi8rp=0 adsp8=0 haptic=0 torch=0 " \
	"metal_gmem_draws=0 ca_metallib=/redwood/share/ca-share/QuartzCore-default.metallib anim_max=1 " \
	"metal_defer=1 fb_source_lease=1 sb_delay=8 epoch=" LOADER_UFS_ROOT_EPOCH

/* Paired N4 RAM boot control, using md0 from the verified resident download. */
#define RAM_ROOT_CONTROL_CMDLINE \
	"ufs=0 ufs_write=0 " \
	"bootcpu=7 cpus=8 loader_return_after=120 thermal=1 thermal_stop=95 battery=1 battery_stop=20 " \
	"fg_charge=0 cpufreq=0 rmi4=0 buttons=0 dsibl=0 gpu=1 metal=1 wifi=0 mi8rp_mss=0 mi8rp=0 adsp8=0 haptic=0 torch=0 " \
	"metal_gmem_draws=0 ca_metallib=/redwood/share/ca-share/QuartzCore-default.metallib anim_max=1 " \
	"metal_defer=1 fb_source_lease=1 sb_delay=8 epoch=" LOADER_UFS_ROOT_EPOCH

static int
ramonly_storage_version(const char *s)
{
	unsigned n = 0;

	if (!s) {
		return 0;
	}
	for (; n < 96 && s[n] != 0; n++) {
		char c = s[n];

		if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
		    (c >= '0' && c <= '9') || c == '-' || c == '.' || c == '_')) {
			return 0;
		}
	}
	return n > 0 && n < 96;
}

static int
ramonly_storage_resident_size(unsigned long long bytes)
{
	return bytes == LOADER_RAM_ROOT_BYTES;
}
#endif

/* Refuse storage/native-I/O/root redirection and remoteproc filesystem paths.
 * Do not rewrite duplicates: rejecting the entire request avoids disagreements
 * between the loader's and kernel's first/last-argument parsing rules. */
static int
ramonly_cmdline_safe(const char *line)
{
#if LOADER_WIFI_READ_ONLY
	return wifi_readonly_cmdline(line);
#elif LOADER_UFS_READ_ONLY || LOADER_RAM_ROOT_CONTROL
#if LOADER_RAM_ROOT_CONTROL
	static const char allowed[] = RAM_ROOT_CONTROL_CMDLINE;
#elif LOADER_UFS_READ_ONLY == 8
	static const char allowed[] = UFS_N6_SOAK300_CMDLINE;
#elif LOADER_UFS_READ_ONLY == 7
	static const char allowed[] = UFS_N53_SCRATCH_CMDLINE;
#elif LOADER_UFS_READ_ONLY == 6
	static const char allowed[] = UFS_N5_RESTORE_CMDLINE;
#elif LOADER_UFS_READ_ONLY == 5
	static const char allowed[] = UFS_N5_WRITE_CMDLINE;
#elif LOADER_UFS_READ_ONLY == 4
	static const char allowed[] = UFS_N4_DISPLAY_CMDLINE;
#elif LOADER_UFS_READ_ONLY == 3
	static const char allowed[] = UFS_N4_CMDLINE;
#elif LOADER_UFS_READ_ONLY == 2
	static const char allowed[] = UFS_N2_CMDLINE;
#else
	static const char allowed[] = UFS_N1_CMDLINE;
#endif
	unsigned n = sizeof(allowed) - 1;

	return ramonly_equal(line, n, allowed) && line[n] == '\0';
#else
	while (*line != 0) {
		while (*line == ' ') {
			line++;
		}
		const char *token = line;
		unsigned n = 0;
		while (line[n] != 0 && line[n] != ' ') {
			if ((unsigned char)line[n] < 0x21 || (unsigned char)line[n] > 0x7e) {
				return 0;
			}
			n++;
		}
		if ((ramonly_prefix(token, n, "ufs") && !ramonly_equal(token, n, "ufs=0")) ||
		    (ramonly_prefix(token, n, "rd=") && !ramonly_equal(token, n, "rd=md0")) ||
		    ramonly_prefix(token, n, "root_") || ramonly_prefix(token, n, "apfs_write") ||
		    ramonly_prefix(token, n, "var_") || ramonly_prefix(token, n, "varstore") ||
		    ramonly_prefix(token, n, "modem") || ramonly_prefix(token, n, "mi8rp") ||
		    ramonly_prefix(token, n, "wifi") || ramonly_prefix(token, n, "rmtfs")) {
			return 0;
		}
		line += n;
	}
	return 1;
#endif
}

/* BLOCK_OP_READ is 0. Everything else (including future/unknown operations)
 * fails closed, independent of partition, LBA, count and advertised caps. */
static int
ramonly_block_read(unsigned op)
{
	return op == 0;
}
#endif
#endif
