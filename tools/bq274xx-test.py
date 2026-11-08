#!/usr/bin/env python3
"""Host tests for fajita's exact BQ measurement decoder; no hardware access."""
from pathlib import Path
import os
import re
import subprocess
import tempfile

root = Path(__file__).resolve().parent.parent
src = (root / 'devices/fajita/drivers/power/hakios.bq27441.c').read_text(encoding='utf-8')
parser = src.split('/* BEGIN BQ decoder:', 1)[1].split('*/', 1)[1].split('/* END BQ decoder */', 1)[0]
header = (root / 'xnu/files/bsd/sys/hakios.input.h').read_text(encoding='utf-8')
state = re.search(r'struct hakios_battery_state \{.*?\n\};', header, re.S).group(0)
prefix = '#include <stdint.h>\n#include <stdbool.h>\n#include <string.h>\n#include <stdio.h>\n'
tests = r'''
#define CHECK(name, x) do { n++; if (!(x)) { fprintf(stderr, "FAIL %s\n", name); return 1; } } while (0)
int main(void) {
    unsigned n = 0;
    struct bq_raw r = { 2981, 3980, 0x8, 1800, 3700, 65536 - 210, 49, 3700 }, bad;
    struct hakios_battery_state b;
    CHECK("valid", bq_decode(&r, false, &b));
    CHECK("signed current", b.current_ua == -210000);
    CHECK("voltage", b.voltage_uv == 3980000);
    CHECK("temperature", b.temperature_hundredths == 2500);
    CHECK("SOC", b.percent_hundredths == 4900);
    CHECK("capacity", b.full_uah == 3700000 && b.charge_uah == 1800000 && b.design_uah == 3700000);
    CHECK("discharging", b.status == 2 && b.external == 0);
    CHECK("no invented USB rating", b.usb_voltage_uv == 0 && b.usb_current_ua == 0 && b.cycles == 0);
    r.current = 500; CHECK("charging", bq_decode(&r, true, &b) && b.current_ua == 500000 && b.status == 1 && b.external == 1);
    r.current = 0; CHECK("idle", bq_decode(&r, true, &b) && b.status == 3);
    r.flags |= 1u << 9; CHECK("full", bq_decode(&r, true, &b) && b.status == 4);
    r.flags = 8; r.temp = 2681; CHECK("negative temperature", bq_decode(&r, false, &b) && b.temperature_hundredths == -500);
    r.temp = 2981;
    bad = r; bad.soc = 101; CHECK("bad SOC", !bq_decode(&bad, false, &b));
    bad = r; bad.flags = 0xffff; CHECK("bus all ones", !bq_decode(&bad, false, &b));
    bad = r; bad.flags |= 1u << 4; CHECK("configuration mode", !bq_decode(&bad, false, &b));
    bad = r; bad.voltage = 0; CHECK("bad voltage", !bq_decode(&bad, false, &b));
    bad = r; bad.temp = 0; CHECK("bad temperature", !bq_decode(&bad, false, &b));
    bad = r; bad.full = 65535; CHECK("bad capacity", !bq_decode(&bad, false, &b));
    bad = r; bad.design = 0; CHECK("unknown design", !bq_decode(&bad, false, &b));
    r.soc = 0; CHECK("zero SOC is real", bq_decode(&r, false, &b) && b.percent_hundredths == 0);
    CHECK("stop at zero", bq_stop_reason(&r, &b) != NULL);
    r.soc = 20; CHECK("stop at 20", bq_stop_reason(&r, &b) != NULL);
    r.soc = 21; b.temperature_hundredths = 5999; CHECK("above low threshold", bq_stop_reason(&r, &b) == NULL);
    b.temperature_hundredths = 6000; CHECK("stop at 60 C", bq_stop_reason(&r, &b) != NULL);
    b.temperature_hundredths = 2500; r.flags |= 1u << 15;
    CHECK("hardware overtemperature", bq_stop_reason(&r, &b) != NULL);
    printf("bq274xx-test: %u assertions passed\n", n);
    return 0;
}
'''
with tempfile.TemporaryDirectory(prefix='bq274xx-test-') as directory:
    c = Path(directory) / 'test.c'
    binary = Path(directory) / 'test'
    c.write_text(prefix + state + parser + tests, encoding='utf-8')
    subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-Wall', '-Wextra', '-Werror',
                    str(c), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
