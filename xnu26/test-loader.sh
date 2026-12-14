#!/bin/bash
# QEMU only. Use the local loader, RAM-only policy and XNUP packer on a copy.
set -euo pipefail
umask 077
if [[ $# != 3 && ( $# != 5 || $4 != --tree ) ]]; then
    echo "usage: bash test-loader.sh LINUX_REPLAY_DIR STATIC_ROOT NEW_OUTPUT_DIR [--tree V57AP_BIN]" >&2
    exit 2
fi
port=$(cd "$(dirname "$0")" && pwd -P)
repo=$(dirname "$port")
linux=$(cd "$1" && pwd -P)
ref="$linux/reference"
kernel="$linux/xnu-12377/BUILD/obj/mach.development.bcm2837"
disk=$(realpath "$2")
if [[ $# = 5 ]]; then tree=$(realpath "$5"); fi
test -s "$kernel"
mailbox_patch=
case "$(git -C "$linux/xnu-12377" rev-parse 'assembled^{tree}')" in
    2600a46935444ff9e5ee7c87ddfd75fda20fc6b6) ;;
    60c19640e55ba3fc6e9cad815c8690db2e66867d)
        python3 -I -B "$port/verify_health.py" "$linux"
        mailbox_patch="$port/patches/0006-health-mailbox.patch"
        ;;
    *) echo "unexpected XNU assembly" >&2; exit 1 ;;
esac
cmp "$ref/arch/arm64/kernel/gic_v3_irq.c" "$linux/xnu-12377/osfmk/arm64/gic_v3_irq.c"
mkdir "$3"
cd "$3"
files=(xnuloader/{loader.c,efi.h,ramonly.h,mkidentity.py,mkpayload.py} xnu/files/bsd/sys/hakios.display_trace.h xl tools/ramonly-loader-test.py)
(cd "$repo" && tar -cf - "${files[@]}") | tar -xf -
sha256sum -c - <<SHA
5441ccd0430e9763a47830ba45af7e4177384f135945bc882600edf063891c3d  xnuloader/loader.c
a6b0032462cd5b84d2f27bf01cbb3bb1fb38c75b005e3e8ecb3800cbafc91e47  $disk
SHA
patch="$port/patches/0002-xnuloader-12377.patch"
sha256sum "${files[@]}" "$kernel" "$disk" "$patch" "$ref/tools/qemu-kernel.sh" > inputs.sha256
git apply --whitespace=error --check "$patch"
git apply --whitespace=error "$patch"
if [[ -n "$mailbox_patch" ]]; then
    sha256sum "$mailbox_patch" >> inputs.sha256
    git apply --whitespace=error --check "$mailbox_patch"
    git apply --whitespace=error "$mailbox_patch"
fi
cp "$kernel" hakios-kernel
cp "$disk" static-root.img
if [[ $# = 5 ]]; then
    sha256sum "$tree" "$port/qemu-identity.py" >> inputs.sha256
    python3 -I -B "$port/qemu-identity.py" "$tree" > xnuloader/identity.h
else
    python3 -I -B xnuloader/mkidentity.py --placeholder > xnuloader/identity.h
fi
flags=(--target=aarch64-unknown-windows -ffreestanding -fno-builtin -fno-stack-protector -fshort-wchar
       -mgeneral-regs-only -O1 -Wall -Wextra -Wno-unused-parameter -DHAKIOS_QEMU_TEST=1)
# The test needs a negative control. Only the RAM-only variant is linked.
clang "${flags[@]}" -E -P xnuloader/loader.c -o normal.pp
clang "${flags[@]}" -DLOADER_RAM_ONLY=1 -E -P xnuloader/loader.c -o ram.pp
clang "${flags[@]}" -DLOADER_RAM_ONLY=1 -c xnuloader/loader.c -o loader.obj
lld-link /subsystem:efi_application /entry:efi_main /nodefaultlib /base:0xA1000000 /out:xnuloader/loader.efi loader.obj
python3 -I -B tools/ramonly-loader-test.py --ram-pp ram.pp --normal-pp normal.pp | tee host.log
sha256sum "${files[@]}" xnuloader/{identity.h,loader.efi} hakios-kernel static-root.img > frozen.sha256
version=ios26-qemu-$(sha256sum hakios-kernel | cut -c1-8)
export QEMU_MEMORY=4G QEMU_CPU=cortex-a76 QEMU_FIRMWARE=/usr/share/AAVMF/AAVMF_CODE.fd
export QEMU=qemu-system-aarch64 QEMU_GIC=3 QEMU_ACCEL=tcg,tb-size=384 QEMU_PAYLOAD_BASE=0xF0000000
status=0
for cpu in 1 4; do
    args="-v cpus=$cpu rd=md0 ufs=0 loader_return_after=18"
    python3 -I -B xnuloader/mkpayload.py -o "cpu$cpu.xnup" loader.efi=xnuloader/loader.efi \
        kernel=hakios-kernel ramdisk=static-root.img --cmdline "$args" --kernel-version "$version"
    rc=0
    timeout --kill-after=5s 100s "$ref/tools/qemu-kernel.sh" --image "cpu$cpu.xnup" \
        --no-devices --qemu '-nic none' --cpus "$cpu" --seconds 55 --until 'a shell on the console' \
        --type 'sysctl hw.board.name kern.bootargs\nuptime\necho IOS26_XNUP_OK\nvm\ndf\nuptime\n' \
        --after 25 --log "cpu$cpu.serial.log" > "cpu$cpu.log" 2>&1 || rc=$?
    echo "$rc" > "cpu$cpu.rc"
    cat "cpu$cpu.log"
    if (( rc )); then status=1; fi
done
sha256sum -c frozen.sha256
cmp "$kernel" hakios-kernel
cmp "$disk" static-root.img
python3 -I -B "$port/verify_boot.py" . | tee result.json
exit "$status"
