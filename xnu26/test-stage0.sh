#!/bin/bash
# QEMU only. Take a successful test-loader.sh directory and three local data files.
set -euo pipefail
umask 077
if [[ $# != 4 && ( $# != 7 || $5 != --dyld ) ]]; then
    echo 'usage: bash test-stage0.sh LINUX_REPLAY_DIR LOADER_TEST_DIR METADATA_DIR NEW_DIR [--dyld DYLD SYSTEMOS]' >&2
    exit 2
fi
port=$(cd "$(dirname "$0")" && pwd -P)
repo=$(dirname "$port")
linux=$(cd "$1" && pwd -P)
ref="$linux/reference"
previous=$(cd "$2" && pwd -P)
data=$(cd "$3" && pwd -P)
if [[ $# = 7 ]]; then
    dyld=$(realpath "$6")
    volume=$(realpath "$7")
fi
mkdir "$4"
cd "$4"
python3 -I -B "$port/verify_boot.py" "$previous" > single.json
cmp "$previous/result.json" single.json
(cd "$previous" && sha256sum -c frozen.sha256)
cmp "$previous/hakios-kernel" "$linux/xnu-12377/BUILD/obj/mach.development.bcm2837"
mkdir -p xnuloader system/{sbin,dev,redwood,private/var,System/Library/{CoreServices,xpc}} root/{sbin,bin}
cp "$previous/hakios-kernel" .
cp "$previous"/xnuloader/{loader.efi,mkpayload.py} xnuloader/
cp "$data/SystemVersion.plist" system/System/Library/CoreServices/
cp "$data"/launchd.plist{,.sig} system/System/Library/xpc/
sha256sum -c - <<'SHA'
c211d2e4661985667ee6283122f3d08d4cca2cd1e23cfc455ffa289e6f1b5844  system/System/Library/CoreServices/SystemVersion.plist
a6a9851cad211c45efd95dead38301072ed033cba756bf0b849d57e1fcd85873  system/System/Library/xpc/launchd.plist
994a9eb2d445d3cb205da757a317bee25da0950a1899593761ed02ca40a60023  system/System/Library/xpc/launchd.plist.sig
SHA
lib="$repo/userland/libmini"
place="$ref/kernel/host/llvm/place-kernel.py"
mk="$ref/tools/apfs/mkapfs.py"
sha256sum "$port"/{qemu-init.c,verify_boot.py,test-stage0.sh} "$repo/userland/src/stage0.c" \
    "$lib"/{mini.h,mini.c,start.S} "$ref"/tools/qemu-init/*.[ch] "$place" "$mk" \
    "$ref/tools/qemu-kernel.sh" xnuloader/{mkpayload.py,loader.efi} hakios-kernel > inputs.sha256
export IPHONEOS_DEPLOYMENT_TARGET=16.5
compile() {
    clang -target arm64-apple-darwin -O2 -ffreestanding -fno-builtin -fno-stack-protector \
        -Wall -Wextra -I"$lib" -c "$1" -o "$2"
}
link_static() {
    local dst=$1
    shift
    ld64.lld -arch arm64 -platform_version 2 16.5 16.5 -e _start -no_adhoc_codesign \
        -no_fixup_chains -o "$dst.lld" "$@"
    python3 -I -B "$place" --program "$dst.lld" "$dst"
    mv "$dst.lld" "$(basename "$dst").lld"
    chmod 755 "$dst"
    llvm-nm -u "$dst" > "$(basename "$dst").undefined"
    test ! -s "$(basename "$dst").undefined"
}
compile "$lib/mini.c" mini.o
compile "$lib/start.S" start.o
compile "$repo/userland/src/stage0.c" stage0.o
compile "$port/qemu-init.c" init.o
link_static system/sbin/launchd stage0.o mini.o start.o
link_static root/sbin/init init.o mini.o start.o
mkdir shell
for c in "$ref"/tools/qemu-init/*.c; do
    compile "$c" "shell/$(basename "$c" .c).o"
done
link_static root/bin/qemu-init shell/*.o
kind=stage0
machine=()
checker=(--stage0)
duration=18
after=25
mount_cmd=''
run_cmd=''
if [[ $# = 7 ]]; then
    # --image passes its own boot arguments. --disk alone cannot enable virtio_blk.
    kind=dyld
    machine=(--disk "$volume")
    checker=(--dyld)
    duration=40
    after=48
    mount_cmd='mount apfs /dev/rvblk0 /private/preboot/Cryptexes/OS\nstat /System/Cryptexes/OS/System/Library/Caches/com.apple.dyld/dyld_shared_cache_arm64e\n'
    run_cmd='run /bin/e\nrun /bin/a\n'
    sdk="$THEOS/sdks/iPhoneOS16.5.sdk"
    ld="$THEOS/toolchain/linux/iphone/bin/ld"
    sha256sum -c - <<SHA
48f22bc4e265db11d42f5604f36e77cbac94b5ab372ecf9dceb88079a1aa346d  $volume
92c99614bc15a6e4fac1e985fbdd649bdf5de86ba2c5735d7a234ab715d30f72  $dyld
SHA
    mkdir -p system/{bin,usr/lib,System/Cryptexes,private/preboot/Cryptexes/OS}
    ln -s ../../private/preboot/Cryptexes/OS system/System/Cryptexes/OS
    install -m 755 "$dyld" system/usr/lib/dyld
    sha256sum "$volume" "$dyld" "$ld" "$sdk/usr/lib/libSystem.tbd" "$port/dyld-probe.c" >> inputs.sha256
    for target in arm64e arm64; do
        name=a
        if [[ "$target" == arm64e ]]; then name=e; fi
        clang -target "$target-apple-ios16.5" -isysroot "$sdk" -O1 -Wall -Wextra -Werror \
            -c "$port/dyld-probe.c" -o "$target.o"
        "$ld" -arch "$target" -platform_version ios 16.5 16.5 -syslibroot "$sdk" -lSystem \
            -adhoc_codesign -o "system/bin/$name" "$target.o"
        chmod 755 "system/bin/$name"
        llvm-objdump --macho --private-headers "system/bin/$name" > "$target.header.log"
        grep -q 'LC_CODE_SIGNATURE' "$target.header.log"
    done
    python3 -I -B - <<'PY'
from pathlib import Path
import struct
for name, subtype in [('a', 0), ('e', 0x80000002)]:
    data = (Path('system/bin') / name).read_bytes()
    if (struct.unpack_from('<4I', data) != (0xfeedfacf, 0x100000c, subtype, 2)
            or b'/usr/lib/dyld\0' not in data or b'/usr/lib/libSystem.B.dylib\0' not in data):
        raise SystemExit('unexpected Mach-O architecture or dynamic linkage: ' + name)
PY
    sha256sum system/{bin/a,bin/e,usr/lib/dyld} >> inputs.sha256
fi
python3 -I -B "$mk" -o system.apfs System=system
python3 -I -B "$mk" -o root.apfs Root=root
sha256sum system/sbin/launchd root/{sbin/init,bin/qemu-init} system/System/Library/{CoreServices/SystemVersion.plist,xpc/launchd.plist*} \
    system.apfs root.apfs > frozen.sha256
version=ios26-$kind-$(sha256sum hakios-kernel | cut -c1-8)
export QEMU_MEMORY=4G QEMU_CPU=cortex-a76 QEMU_FIRMWARE=/usr/share/AAVMF/AAVMF_CODE.fd
export QEMU=qemu-system-aarch64 QEMU_GIC=3 QEMU_ACCEL=tcg,tb-size=384 QEMU_PAYLOAD_BASE=0xF0000000
status=0
for cpu in 1 4; do
    args="-v cpus=$cpu rd=md0 ufs=0"
    if [[ "$kind" == dyld ]]; then args="$args virtio_blk=1"; fi
    args="$args loader_return_after=$duration"
    python3 -I -B xnuloader/mkpayload.py -o "cpu$cpu.xnup" loader.efi=xnuloader/loader.efi \
        kernel=hakios-kernel resident=system.apfs ramdisk=root.apfs --cmdline "$args" --kernel-version "$version"
    test "$(stat -c %s "cpu$cpu.xnup")" -le $((63 * 1024 * 1024))
    rc=0
    commands='sysctl hw.board.name kern.bootargs\nuptime\n'
    commands+="$mount_cmd"'df\ncat /private/var/probe\n'
    commands+='hash /System/Library/CoreServices/SystemVersion.plist /System/Library/xpc/launchd.plist /System/Library/xpc/launchd.plist.sig\n'
    commands+="$run_cmd"'vm\necho IOS26_XNUP_OK\nuptime\n'
    timeout --kill-after=5s 140s "$ref/tools/qemu-kernel.sh" --image "cpu$cpu.xnup" "${machine[@]}" \
        --no-devices --qemu '-nic none' --cpus "$cpu" --seconds 80 --until 'a shell on the console' \
        --type "$commands" --after "$after" --log "cpu$cpu.serial.log" > "cpu$cpu.log" 2>&1 || rc=$?
    echo "$rc" > "cpu$cpu.rc"
    cat "cpu$cpu.log"
    if (( rc )); then status=1; fi
done
sha256sum -c inputs.sha256 frozen.sha256
python3 -I -B "$port/verify_boot.py" . "${checker[@]}" | tee result.json
exit "$status"
