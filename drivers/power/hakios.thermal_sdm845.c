/* SPDX-License-Identifier: BSD-2-Clause
 * SDM845 TSENS read-only profile. Source: Linux arch/arm64/boot/dts/qcom/sdm845.dtsi
 * SHA256 6dde01d50781e3ffd1a6a9e9be90f719096cdedb50765ddd55babc5d32be8ce5
 * tsens0/1 TM windows: 0x0c263000/0x0c265000; thermal-zones: 13 + 8 channels.
 * Names are the DT functional zone names without the common '-thermal' suffix.
 * No probe, register write, threshold programming or hardware freshness claim.
 * CONFIG_HAKIOS_THERMAL_SDM845 selects this data; thermal=1 and verified
 * Kryo 385 MIDR are required before any hardware access.
 */
#include <sys/hakios.thermal.h>

static const struct hakios_thermal_sensor sdm845_sensors[] = {
	{ "aoss0", 0, 0 },
	{ "cpu0", 0, 1 },
	{ "cpu1", 0, 2 },
	{ "cpu2", 0, 3 },
	{ "cpu3", 0, 4 },
	{ "cluster0", 0, 5 },
	{ "cluster1", 0, 6 },
	{ "cpu4", 0, 7 },
	{ "cpu5", 0, 8 },
	{ "cpu6", 0, 9 },
	{ "cpu7", 0, 10 },
	{ "gpu-top", 0, 11 },
	{ "gpu-bottom", 0, 12 },
	{ "aoss1", 1, 0 },
	{ "q6-modem", 1, 1 },
	{ "mem", 1, 2 },
	{ "wlan", 1, 3 },
	{ "q6-hvx", 1, 4 },
	{ "camera", 1, 5 },
	{ "video", 1, 6 },
	{ "modem", 1, 7 },
};
const struct hakios_thermal_profile hakios_thermal_sdm845 = {
	sdm845_sensors, sizeof(sdm845_sensors) / sizeof(sdm845_sensors[0]),
	{ 0x0c263000, 0x0c265000 }
};
