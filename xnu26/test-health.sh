#!/bin/bash
# No firmware, USB or hardware. Exercise the source assembled by prepare-health.sh.
set -euo pipefail
umask 077
test "$#" = 2 || { echo "usage: bash test-health.sh LINUX_REPLAY_DIR NEW_OUTPUT_DIR" >&2; exit 2; }
port=$(cd "$(dirname "$0")" && pwd -P)
linux=$(cd "$1" && pwd -P)
x="$linux/xnu-12377"
board="$x/bsd/dev/board"
mkdir "$2"
cd "$2"
for file in fajita_health.c health_core.c thermal_sdm845.c fajita_sensors.inc; do
    cmp "$board/$file" "$linux/reference/drivers/board/$file"
done
cmp "$board/fajita_health.c" "$port/boards/fajita/fajita_health.c"
mkdir kern sys
touch kern/clock.h sys/sysctl.h
cp "$x"/bsd/sys/hakios.{health,thermal}.h sys/
sed -n '/^struct hakios_battery_state {$/,/^};$/p' "$x/bsd/sys/board/input.h" > battery_state.h
test -s battery_state.h
sha256sum "$port/health_test.c" "$board"/{fajita_health.c,health_core.c,thermal_sdm845.c,fajita_sensors.inc} sys/*.h battery_state.h > inputs.sha256
"${CC:-gcc}" -std=gnu11 -Wall -Wextra -Werror -g -O1 -fsanitize=address,undefined \
    -fno-sanitize-recover=all -fno-omit-frame-pointer -I. -I"$board" "$port/health_test.c" -o health
cases=(absent off board soc unknown framebuffer smp not-armed impl part allocation
       omit-{cpus=,ufs=,battery=,battery_bq=,battery_stop=,battery_stop_poll=,thermal=,thermal_stop=,loader_return_after=}
       extra-{health_diag=1,thermal_tm0=0,thermal_tm1=0,thermal_poll=0,return_cpu=0,return_panic=0,ufs_native=0,battery=0}
       map-{1..3} missing-{1..21} ones hot partial-hot too-cold too-high
       snapshot nack scl-stuck stop-fault cfg-fault io-fault unstable bad-soc low empty ot battery-hot
       edge negative whitelist park-{ok,stuck,restore,lost} periodic late invalidated clock ending hot-next battery-late)
status=0
for name in "${cases[@]}"; do
    rc=0
    timeout 8s ./health "$name" > "$name.log" 2>&1 || rc=$?
    printf '%s\t%d\n' "$name" "$rc" >> results.tsv
    if (( rc )); then echo "$name failed ($rc)"; cat "$name.log"; status=1; fi
done
sha256sum --quiet -c inputs.sha256
echo "health26: ${#cases[@]} cases, status=$status"
exit "$status"
