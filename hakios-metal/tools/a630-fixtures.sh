#!/bin/bash
# tools/a630-fixtures.sh: the probe with every fixture compiled for the Adreno 630 (OnePlus 6T, SDM845), beside the
# A635's in tests/fixtures, which stay as they are. The .asm kernels through out/host/ir3-kernel, the .ll ones through
# llvm-as and out/host/ir3_compiler (tools/kernels.mk's rules, with CHIP_ID and the output directory changed), the
# bitcode headers copied (they are not machine code); then out/ios-a630/hakios-metal-probe, built with
# -DHAKIOS_PROBE_FIXTURE_CHIP so that it refuses any GPU but an A630.
#
#   tools/a630-fixtures.sh         (in WSL, after tools/air/mk-host.sh and with llvm-as on PATH)
#
# Needs: the Mesa host build of tools/kernels.mk (MESA_SRC, MESA_BUILD), llvm-as, and for the probe what `make ios
# MESA=1` needs. Nothing in tests/fixtures is written.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
CHIP=${CHIP:-0x06030001}
OUT=out/fixtures-a630
FIX=$OUT/tests/fixtures
LLVM_AS=${LLVM_AS:-llvm-as}
AR=${IOS_AR_BIN:-$(dirname "$(readlink -f "$0")")/../../xnu-deps/host/bin/llvm-ar}
rm -rf "$OUT"
mkdir -p "$FIX" out/host/kernels
make -s CXX="${CXX:-c++}" CC="${CC:-cc}" out/host/ir3-kernel out/host/ir3_compiler
n=0
for asm in tools/kernels/*.asm; do
	k=$(basename "$asm" .asm)
	out/host/ir3-kernel --chip-id "$CHIP" -o "$FIX/$k.hpp" "$asm"
	n=$((n + 1))
done
# the .ll kernels that have an A635 fixture: the others (clz_id and the like) are compiled on the phone only, through
# lowerings of the driver's own that the stock ir3_compiler does not run (compiler.cpp lowerUclz)
for air in tests/fixtures/*_air.hpp; do
	k=$(basename "$air" _air.hpp)
	ll=tools/kernels/$k.ll
	"$LLVM_AS" -o "out/host/kernels/$k.bc" "$ll"
	out/host/ir3_compiler --chip-id "$CHIP" -o "$FIX/${k}_air.hpp" -s "$ll" -n "${k}_air" "out/host/kernels/$k.bc" \
		> "out/host/kernels/$k.a630.listing"
	n=$((n + 1))
done
cp tests/fixtures/*_bc.hpp "$FIX/"
# every fixture the probe and the library name must be here: one missing would be the A635's taken in its place
missing=0
for f in tests/fixtures/*.hpp; do
	[ -f "$FIX/$(basename "$f")" ] || { echo "a630-fixtures: $(basename "$f") was not made"; missing=1; }
done
[ "$missing" = 0 ] || exit 1
grep -L "chip id 0x6030001" "$FIX"/*.hpp | grep -v "_bc.hpp" && { echo "a630-fixtures: the files above are not the A630's"; exit 1; }
echo "a630-fixtures: $n fixtures for chip id $CHIP in $FIX"
# the probe against them: tools/probe.cpp includes "../tests/fixtures/X", so it is compiled from $OUT/tools
mkdir -p "$OUT/tools" out/ios-a630
cp tools/probe.cpp "$OUT/tools/probe.cpp"
rm -f out/ios-a630/hakios-metal-probe
make -s HAKIOS=.. MESA=1 IOS_AR="$AR --format=darwin rcs" FIXTURE_CHIP="$CHIP" out/ios/libhakios-metal.a out/ios-a630/hakios-metal-probe
echo "a630-fixtures: out/ios-a630/hakios-metal-probe ($(stat -c %s out/ios-a630/hakios-metal-probe) bytes)"
