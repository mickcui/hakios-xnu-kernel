#!/bin/bash
# Drive the real protective return on QEMU by asking for an inapplicable board.
# No hardware emulation or fake sensor success in the guest.
set -euo pipefail
umask 077
test "$#" = 3 || { echo "usage: bash test-health-stop.sh LINUX_REPLAY_DIR CONTROLS NEW_OUTPUT_DIR" >&2; exit 2; }
port=$(cd "$(dirname "$0")" && pwd -P)
linux=$(cd "$1" && pwd -P)
controls=$(cd "$2" && pwd -P)
check="$port/verify_health.py"
mkdir "$3"
cd "$3"
python3 -I -B "$check" "$linux" > linked.json
python3 -I -B "$port/verify_boot.py" "$controls" > control.json
cmp "$controls/result.json" control.json
(cd "$controls" && sha256sum -c frozen.sha256)
kernel="$controls/hakios-kernel"
cmp "$kernel" "$linux/xnu-12377/BUILD/obj/mach.development.bcm2837"
version=ios26-health-$(sha256sum "$kernel" | cut -c1-8)
export QEMU_MEMORY=4G QEMU_CPU=cortex-a76 QEMU_FIRMWARE=/usr/share/AAVMF/AAVMF_CODE.fd
export QEMU=qemu-system-aarch64 QEMU_GIC=3 QEMU_ACCEL=tcg,tb-size=384 QEMU_PAYLOAD_BASE=0xF0000000
for cpu in 1 4; do
    args=$(python3 -I -B "$check" "$linux" --args "$cpu")
    python3 -I -B "$controls/xnuloader/mkpayload.py" -o "cpu$cpu.xnup" \
        loader.efi="$controls/xnuloader/loader.efi" kernel="$kernel" ramdisk="$controls/static-root.img" \
        --cmdline "$args" --kernel-version "$version"
    rc=0
    timeout --kill-after=5s 65s "$linux/reference/tools/qemu-kernel.sh" --image "cpu$cpu.xnup" \
        --no-devices --qemu '-nic none' --cpus "$cpu" --seconds 45 --until '== END QEMU RETURN LOG ==' \
        --log "cpu$cpu.serial.log" > "cpu$cpu.log" 2>&1 || rc=$?
    echo "$rc" > "cpu$cpu.rc"
done
(cd "$controls" && sha256sum -c frozen.sha256)
python3 -I -B "$check" "$linux" --stops . "$controls" | tee result.json
