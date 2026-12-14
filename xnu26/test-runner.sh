#!/bin/bash
# Exercise the real polling loop with a host fixture, without starting a VM.
set -euo pipefail
[ "$#" = 3 ] || { echo 'usage: bash test-runner.sh LINUX_REPLAY_DIR XNUP NEW_DIR' >&2; exit 2; }
linux=$(cd "$1" && pwd -P)
image=$(realpath "$2")
mkdir "$3"
cd "$3"
runner="$linux/reference/tools/qemu-kernel.sh"
export QEMU_FIRMWARE=/usr/share/AAVMF/AAVMF_CODE.fd
export QEMU="$PWD/fixture"
cat > fixture <<'SH'
#!/bin/bash
set -eu
for arg in "$@"; do
    case "$arg" in
        socket,*,logfile=*) file=${arg##*logfile=} ;;
    esac
done
sleep 0.2
printf '%s\n' "$tail" > "${file:?}"
exit "$status"
SH
chmod 700 fixture
check_case() {
    local name=$1 expected=$2 rc=0
    export tail=$3 status=$4
    shift 4
    timeout 12s "$runner" --image "$image" --no-devices --until 'END OF RETURN' --seconds 4 \
        --log "$name.serial" "$@" > "$name.log" 2>&1 || rc=$?
    test -s "$name.serial"
    printf '%s: %s (expected %s)\n' "$name" "$rc" "$expected"
    test "$rc" = "$expected"
}
check_case complete 0 'END OF RETURN' 0
grep -q 'final match after clean QEMU exit' complete.log
check_case short 1 'END OF RET' 0
check_case crashed 1 'END OF RETURN' 3
check_case pending 1 'END OF RETURN' 0 --type 'uptime'
check_case screen 1 'END OF RETURN' 0 --screen shot.png
