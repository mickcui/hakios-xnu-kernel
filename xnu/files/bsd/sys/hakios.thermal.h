/* SPDX-License-Identifier: BSD-2-Clause */
#ifndef HAKIOS_THERMAL_H
#define HAKIOS_THERMAL_H
#include <stdint.h>

struct hakios_thermal_sensor {
	const char *name;
	uint32_t block, number;
};
struct hakios_thermal_profile {
	const struct hakios_thermal_sensor *sensors;
	unsigned count;
	uint32_t tm_pa[2];
};
/* Referenced only with HAKIOS_THERMAL_SDM845 (CONFIG_HAKIOS_THERMAL_SDM845=y). */
extern const struct hakios_thermal_profile hakios_thermal_sdm845;
#endif
