#!/bin/bash
# Extend only a pristine prepare.sh result. Leave the 8796 sources untouched.
set -euo pipefail
umask 077
test "$#" = 1 || { echo "usage: bash prepare-health.sh LINUX_REPLAY_DIR" >&2; exit 2; }
port=$(cd "$(dirname "$0")" && pwd -P)
repo=$(dirname "$port")
cd "$1"
x="$PWD/xnu-12377"
test -d reference && test ! -e reference/.git && test -d "$x/.git" && test ! -e "$x/BUILD" || exit 1
test "$(git -C "$x" rev-parse 'assembled^{tree}')" = 2600a46935444ff9e5ee7c87ddfd75fda20fc6b6
test "$(git -C "$x" rev-parse 'HEAD^{tree}')" = 2600a46935444ff9e5ee7c87ddfd75fda20fc6b6
test -z "$(git -C "$x" status --porcelain)"
cd reference
sha256sum -c - <<'SHA'
e4b3e38a3e051770830f8739ff7213280814c200fd2e721fe63a145072923e64  drivers/board/drivers.c
ab7d3331c63b81000df173ee1b73883610ce0b7936c52aaec02a205a24ed005e  drivers/board/Kconfig
59ea7555d0298069c37926a0bcf24ed6ded3bd6f5772395ce62fc7b1f1332a46  arch/arm64/kernel/loader_return.c
311ce5d5abfff5e51ad2c5b323f35997fe17399bf476c907767f0e8de39f8e75  kernel/patches/series
7aefc8da26b48285f3d7c1af8900570f6e2365b735870a6a13f47dc9e5a61a02  include/board/input.h
SHA
(cd "$repo" && sha256sum -c - <<'SHA'
e1e06f3be56be178d581a1d79be28b28b33c40250746ea6fb24d97ce3aeb7493  drivers/power/hakios.thermal.c
21290281b9d94dc15bd3142c4381ed6debddba7d8a071c2c4620f9da0c25fc2e  drivers/power/hakios.thermal_sdm845.c
6da442ef482720a81eecbf18d3933760ca48c0cec56a5173cb36f0fc06a1ec47  drivers/core/hakios.health.c
4dd831bc8d7c8d6fbf56f6932dfef0194fd982cee3c9b3897c2487807145596f  xnu/files/bsd/sys/hakios.thermal.h
53d29165b94f1f1ff60a0632db79aecabb7f2cc432c2bc3554a0345db2e334c7  xnu/files/bsd/sys/hakios.health.h
11e2a7cde4a02899070074e123d4818514e97ed6abc44666aae14987d9236c92  devices/fajita/drivers/power/hakios.bq27441.c
SHA
)
board="$port/boards/fajita"
sha256sum "$board"/{fajita_health.c,health.config} "$port"/patches/000[45]-*.patch
git apply --whitespace=error --check "$port/patches/0004-health.patch"
git -C "$x" apply --whitespace=error --check "$port/patches/0005-health-files.patch"
mkdir kernel/overlay/bsd/sys
install -m 644 "$repo"/xnu/files/bsd/sys/hakios.{health,thermal}.h kernel/overlay/bsd/sys/
install -m 644 "$repo/drivers/core/hakios.health.c" drivers/board/health_core.c
install -m 644 "$repo/drivers/power/hakios.thermal_sdm845.c" drivers/board/thermal_sdm845.c
install -m 644 "$board/fajita_health.c" drivers/board/
install -m 644 "$board/health.config" arch/arm64/configs/kconfig/fajita_health.config
python3 -I -B - "$repo" <<'PY'
from pathlib import Path
import sys
repo = Path(sys.argv[1])
bq = (repo / "devices/fajita/drivers/power/hakios.bq27441.c").read_text()
tm = (repo / "drivers/power/hakios.thermal.c").read_text()

def portion(text, start, end):
    at = text.index(start)
    return text[at:text.index(end, at)]

# Share the wire protocol, command allowlist and decoder. Omit USBIN, SPMI,
# the old worker/stop policy and the 8796 battery publisher altogether.
with Path("drivers/board/fajita_sensors.inc").open("x") as out:
    out.write("/* From pinned fajita BQ and SDM845 thermal sources. */\n")
    out.write(portion(tm, "#define TM_SIZE", "/* Historical 27-channel"))
    out.write(portion(bq, "#define GPIO55_PA", "static vm_offset_t pins"))
    out.write("#ifndef FAJITA_HEALTH_TEST\n")
    out.write(portion(bq, "static uint32_t rd(", "static void say("))
    out.write("#endif\n")
    wire = portion(bq, "static void spin_us(", "/* No PMIC writes:")
    if wire.count("bool stopped = stop();") != 1:
        raise SystemExit("missing I2C STOP")
    out.write(wire.replace("bool stopped = stop();", "bool stopped = stop();\n\tif (!stopped) { stop_failed = true; }"))
    out.write(portion(bq, "struct bq_raw {", "static const char *bq_stop_reason("))
PY
chmod 644 drivers/board/fajita_sensors.inc
git apply --whitespace=error "$port/patches/0004-health.patch"
install -m 644 "$port/patches/0005-health-files.patch" kernel/patches/
echo '0005-health-files.patch bsd/conf/files' >> kernel/patches/series
kernel/assemble.sh --update "$x"
for name in drivers.c health_core.c thermal_sdm845.c fajita_health.c fajita_sensors.inc; do
    cmp "drivers/board/$name" "$x/bsd/dev/board/$name"
done
cmp arch/arm64/kernel/loader_return.c "$x/osfmk/arm64/loader_return.c"
git -C "$x" rev-parse 'assembled^{tree}'
