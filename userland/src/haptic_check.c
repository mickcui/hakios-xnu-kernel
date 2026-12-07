/*
 * Bounded fajita motor acceptance stimulus, bypassing CoreHaptics/HAL.
 * Requires haptic=5 and a separately approved cold RAM session.
 * Three 100 ms PCM envelopes at 50/75/100% of the kernel's capped level,
 * one second apart. Successful writes are NOT proof of physical vibration.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/sysctl.h>
#include <unistd.h>

static int read_int(const char *name, int *value)
{
	size_t size = sizeof(*value);
	return sysctlbyname(name, value, &size, NULL, 0) == 0 && size == sizeof(*value);
}

static int safe_to_test(void)
{
	int valid = 0, soc = -1, present = 0, battery_c = -273, chip_mc = -273000;
	if (!read_int("kern.hakios.battery_valid", &valid) ||
	    !read_int("kern.hakios.battery_soc", &soc) ||
	    !read_int("kern.hakios.battery_present", &present) ||
	    !read_int("kern.hakios.battery_temperature_c", &battery_c) ||
	    !read_int("kern.hakios.thermal_max_mc", &chip_mc)) {
		printf("haptic_check: REFUSED: telemetry unavailable\n");
		return 0;
	}
	printf("haptic_check: telemetry valid=%d present=%d SOC=%d%% battery=%dC chip=%d mC\n",
	    valid, present, soc, battery_c, chip_mc);
	if (valid != 1 || present != 1 || soc < 20 || soc > 100 ||
	    battery_c < 0 || battery_c >= 60 || chip_mc < 0 || chip_mc >= 95000) {
		printf("haptic_check: REFUSED: telemetry outside acceptance limits\n");
		return 0;
	}
	return 1;
}

static int put_block(int fd, int16_t amplitude)
{
	int16_t pcm[480];
	for (unsigned i = 0; i < 480; ++i) pcm[i] = (i & 1) ? -amplitude : amplitude;
	ssize_t written = write(fd, pcm, sizeof(pcm));
	if (written != (ssize_t)sizeof(pcm)) {
		printf("haptic_check: FAIL: write returned %ld/%lu errno=%d\n",
		    (long)written, (unsigned long)sizeof(pcm), errno);
		return 0;
	}
	return 1;
}

int main(void)
{
	static const int16_t peaks[] = {16384, 24576, 32767};
	setvbuf(stdout, NULL, _IONBF, 0);
	printf("haptic_check: waits 30s; then three 100ms pulses, each separated by 1s\n");
	if (sleep(30) != 0 || !safe_to_test()) return 1;
	int fd = open("/dev/hakios-haptic", O_WRONLY | O_NONBLOCK);
	if (fd < 0) {
		printf("haptic_check: FAIL: open: %s\n", strerror(errno));
		return 1;
	}
	int result = 1;
	for (unsigned pulse = 0; pulse < sizeof(peaks) / sizeof(peaks[0]); ++pulse) {
		if (!safe_to_test()) goto done;
		printf("haptic_check: pulse %u/3 amplitude=%d starts\n", pulse + 1, peaks[pulse]);
		for (unsigned block = 0; block < 10; ++block) {
			if (!put_block(fd, peaks[pulse]) || usleep(10000) != 0) goto done;
		}
		if (!put_block(fd, 0)) goto done;
		printf("haptic_check: pulse %u/3 silence sent\n", pulse + 1);
		if (sleep(1) != 0) goto done;
	}
	printf("haptic_check: stimulus delivered; physical sensation and kernel confirmed-off still required\n");
	result = 0;
done:
	if (result) (void)put_block(fd, 0);
	if (close(fd) != 0) result = 1;
	printf("haptic_check: finished result=%d\n", result);
	return result;
}
