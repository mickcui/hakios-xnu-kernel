#!/bin/bash
# Compile actual port sources using the pinned workbench. One process per case.
set -euo pipefail
[ "$#" = 2 ] || { echo "usage: bash test.sh LINUX_REPLAY_DIR NEW_OUTPUT_DIR" >&2; exit 2; }
mkdir "$2"
out=$(cd "$2" && pwd -P)
cd "$1/reference"
cmp arch/arm64/kernel/gic_v3_irq.c ../xnu-12377/osfmk/arm64/gic_v3_irq.c
status=0
for unit in gic_v3_irq psci_smp; do
    bin="$out/$unit"
    "${CC:-cc}" -std=gnu11 -Wall -Wextra -Wno-unknown-pragmas -Wno-unused-parameter \
        -O1 -g -pthread -fsanitize=address,undefined -fno-omit-frame-pointer \
        -fno-sanitize-recover=undefined -Iworkbench -Iworkbench/fakekernel \
        -Iarch/arm64/boot \
        workbench/fakekernel/fakekernel.c "workbench/${unit}_test.c" -o "$bin"
    "$bin" > "$bin.cases"
    test -s "$bin.cases"
    while read -r scenario; do
        rc=0
        timeout 15 "$bin" "$scenario" || rc=$?
        printf '%s\t%s\t%d\n' "$unit" "$scenario" "$rc" >> "$out/results.tsv"
        if (( rc )); then status=1; fi
    done < "$bin.cases"
done
exit "$status"
