#!/bin/bash
# Linux 7.0.14 ath10k/snoc on the existing lx layer; qmi.c is replaced by the WLFW bridge.
# ATH10K_ROOT may name an isolated staging tree containing the existing lx and XNU headers.
set -euo pipefail
shopt -s nullglob
VERSION=7.0.14
SHA256=de9999b784d2293f00d39c62d8f92a08ab8a54bc4e80ffd250a0c09cb07a0f98
SCRIPT=$(readlink -f "$0")
GLUE=$(cd "$(dirname "$SCRIPT")/../wifi/lx" && pwd)
ROOT=${ATH10K_ROOT:-$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)}
B=$ROOT/xnu-deps/build/ath10k
ATH=drivers/net/wireless/ath
COMMON="ath.h regd.h regd_common.h regd.c dfs_pattern_detector.h"
mkdir -p "$B"
cd "$B"

if [ "$(cat src/.release 2>/dev/null)" != "$VERSION $SHA256 common-v2" ]; then
	[ -f linux-$VERSION.tar.xz ] || {
		curl -sSL --fail -o linux-$VERSION.tar.xz.part \
			https://cdn.kernel.org/pub/linux/kernel/v${VERSION%%.*}.x/linux-$VERSION.tar.xz
		mv linux-$VERSION.tar.xz.part linux-$VERSION.tar.xz
	}
	echo "$SHA256  linux-$VERSION.tar.xz" | sha256sum -c --quiet
	rm -rf src unpacked
	mkdir unpacked
	tar xJf linux-$VERSION.tar.xz -C unpacked --strip-components=1 linux-$VERSION/$ATH/ath10k \
		linux-$VERSION/$ATH/spectral_common.h $(for h in $COMMON; do echo linux-$VERSION/$ATH/$h; done)
	# every file must say itself that it may be used so: the licence is checked, not assumed
	for f in unpacked/$ATH/ath10k/*.[ch] unpacked/$ATH/spectral_common.h $(for h in $COMMON; do echo unpacked/$ATH/$h; done); do
		case "$(head -6 "$f")" in
		*"SPDX-License-Identifier: ISC"*) ;;
		*"Permission to use, copy, modify, and/or distribute this software"*) ;;      # (ISC, spelt out)
		*) echo "mk-ath10k.sh: $f does not carry the licence expected" >&2; exit 1 ;;
		esac
	done
	mkdir src
	mv unpacked/$ATH/ath10k src/ath10k
	mv unpacked/$ATH/spectral_common.h src/
	for h in $COMMON; do mv unpacked/$ATH/$h src/; done
	rm -rf unpacked
	echo "$VERSION $SHA256 common-v2" > src/.release
fi
[ "${1:-}" = fetch ] && { echo "mk-ath10k.sh: ath10k of Linux $VERSION: $B/src/ath10k"; exit 0; }
W=$ROOT/wifi/lx

# --- FreeBSD's LinuxKPI and the kernel headers under it, with our patches on top. When the patches
# change, the tree is taken from the archive again (as tools/mk-mesa.sh does with Mesa's).
FREEBSD=15.1
FREEBSD_SHA256=cf5762da53fd52e1eaf0f9ceee9bf58cbe314c821031d0d9ffa76823185a89e1
FSYS="compat/linuxkpi sys arm64/include net net80211 netinet netinet6 vm kern tools libkern ddb
	security fs/pseudofs crypto opencrypto geom bsm isa cam rpc xdr x86/include ofed/include
	dev/pci dev/ofw dev/fdt dev/acpica dev/usb dev/iicbus dev/backlight
	contrib/ck/include contrib/dev/acpica/include contrib/libnv"
PATCHES=$(cat "$W"/patches/*.patch 2>/dev/null | sha256sum | cut -d' ' -f1)
if [ "$(cat freebsd/.release 2>/dev/null)" != "$FREEBSD $FREEBSD_SHA256 $PATCHES" ]; then
	[ -f freebsd-$FREEBSD-src.txz ] || {
		curl -sSL --fail -o freebsd-$FREEBSD-src.txz.part \
			https://download.freebsd.org/releases/amd64/$FREEBSD-RELEASE/src.txz
		mv freebsd-$FREEBSD-src.txz.part freebsd-$FREEBSD-src.txz
	}
	echo "$FREEBSD_SHA256  freebsd-$FREEBSD-src.txz" | sha256sum -c --quiet
	rm -rf freebsd gen obj
	mkdir freebsd
	tar xJf freebsd-$FREEBSD-src.txz -C freebsd --strip-components=2 usr/src/COPYRIGHT \
		$(for d in $FSYS; do echo usr/src/sys/$d; done)
	for p in "$W"/patches/*.patch; do
		[ -f "$p" ] && patch -s --no-backup-if-mismatch -d freebsd -p1 < "$p"
	done
	echo "$FREEBSD $FREEBSD_SHA256 $PATCHES" > freebsd/.release
fi
S=$B/freebsd/sys

# --- what FreeBSD's build would have generated: the interfaces of its device framework, and the
# option headers, which here say only that there is an Internet
if [ ! -f gen/.complete ]; then
	rm -rf gen
	mkdir gen
	(
		cd gen
		ln -s $S/arm64/include machine
		for m in kern/device_if.m kern/bus_if.m dev/pci/pci_if.m dev/pci/pci_iov_if.m dev/pci/pcib_if.m \
			dev/iicbus/iicbus_if.m dev/iicbus/iicbb_if.m dev/backlight/backlight_if.m dev/usb/usb_if.m \
			dev/ofw/ofw_bus_if.m; do
			awk -f $S/tools/makeobjops.awk $S/$m -h
		done
		for o in h p q; do awk -f $S/tools/vnode_if.awk $S/kern/vnode_if.src -$o; done
		for o in $(grep -rhoE "opt_[a-z0-9_]+\.h" $S | sort -u) lkpi_iic_if.h; do : > $o; done
		printf '#define INET 1\n#define INET6 1\n' > opt_inet.h
		printf '#define INET6 1\n' > opt_inet6.h
		printf '#define SMP 1\n' > opt_global.h
		touch .complete
	)
fi

# --- compile: the driver's files that are built so far, and ours
DRIVER="core ce htc htt htt_rx htt_tx hw mac txrx wmi wmi-tlv snoc p2p"
CC="clang -target arm64-apple-ios16.5"
LD=$ROOT/xnu-deps/host/bin/ld64
CFLAGS="-mkernel -mgeneral-regs-only -fno-builtin -fno-common -ffreestanding -fno-strict-aliasing
	-funsigned-char -nostdinc -std=gnu17 -O2 -g -w
	-D__FreeBSD__=15 -D_KERNEL -DKLD_MODULE -DHAVE_KERNEL_OPTION_HEADERS -include opt_global.h
	-I$GLUE/include-ath10k -I$GLUE/include -isystem $W/include -isystem gen -isystem $S -isystem $S/contrib/ck/include
	-isystem $S/compat/linuxkpi/common/include -isystem $S/compat/linuxkpi/dummy/include
	-include $S/compat/linuxkpi/common/include/linux/kconfig.h -DLINUXKPI_VERSION=70000"
DFLAGS="-isystem src/ath10k -isystem src -include $GLUE/include-ath10k/lx_ath10k_prelude.h -DCONFIG_ATH10K_SNOC -DCONFIG_ATH10K_DEBUG
	-DKBUILD_MODNAME=\"ath10k\""
# two headers are the kernel's: what it offers this object (wifi/lx/include/lx_os.h), and its QMI
# helpers (wifi/lx/include/linux/soc/qcom/qmi.h)
set +u
source "$ROOT/xnu-env.sh"
[ -d "$THEOS/toolchain/linux/iphone/bin" ] && export PATH="$THEOS/toolchain/linux/iphone/bin:$PATH"
set -u
if [ -f "$XNU_SRC/bsd/sys/hakios.lx.h" ]; then
	LX_H="$XNU_SRC/bsd/sys/hakios.lx.h"
elif [ -f "$XNU_SRC/bsd/sys/redwood_lx.h" ]; then
	LX_H="$XNU_SRC/bsd/sys/redwood_lx.h"
else
	echo "mk-ath10k.sh: no hakios.lx.h in $XNU_SRC" >&2; exit 1
fi
if [ -f "$XNU_SRC/bsd/sys/hakios.qmi.h" ]; then
	QMI_H="$XNU_SRC/bsd/sys/hakios.qmi.h"
elif [ -f "$XNU_SRC/bsd/sys/redwood_qmi.h" ]; then
	QMI_H="$XNU_SRC/bsd/sys/redwood_qmi.h"
else
	echo "mk-ath10k.sh: no hakios.qmi.h in $XNU_SRC" >&2; exit 1
fi
DFLAGS="$DFLAGS -DLX_HAKIOS_LX_H=\"$LX_H\" -DLX_REDWOOD_LX_H=\"$LX_H\" -DLX_HAKIOS_QMI_H=\"$QMI_H\" -DLX_REDWOOD_QMI_H=\"$QMI_H\""
mkdir -p obj out
rm -f out/ath10k.o
compile() {		# compile SOURCE OBJECT [FLAGS]: only when the object is older than anything it was made of
	local src=$1 obj=$2
	shift 2
	if [ -f "$obj" ] && [ -f "$obj.d" ] && [ -z "$(find $(sed -e 's/^[^:]*://' -e 's/\\$//' "$obj.d") "$SCRIPT" -newer "$obj" 2>/dev/null | head -1 || true)" ]; then
		return
	fi
	$CC $CFLAGS "$@" -MMD -MF "$obj.d" -c "$src" -o "$obj" 2> "$obj.err" || rm -f "$obj"
}
compile src/regd.c obj/ath_regd.o $DFLAGS &
for f in $DRIVER; do compile src/ath10k/$f.c obj/ath10k_$f.o $DFLAGS & done
LXSOURCES="$W/src/lx_base.c $W/src/lx_80211.c $W/src/lx_wpa.c $(echo "$GLUE"/src-ath10k/*.c)"
for f in $LXSOURCES; do
	case "$f" in
	"$GLUE"/src-ath10k/*) CFLAGS="${CFLAGS// -w/}" compile "$f" obj/lx_$(basename "$f" .c).o $DFLAGS -I$W/src -Werror -Wall -Wextra -Wno-unused-parameter & ;;
	*) compile "$f" obj/lx_$(basename "$f" .c).o $DFLAGS -I$W/src & ;;
	esac
done
wait
bad=
for f in obj/*.err; do
	if [ ! -f "${f%.err}" ]; then
		echo "--- $(basename "$f" .o.err)"
		cat "$f"
		bad=1
	fi
done
[ -z "$bad" ] || exit 1
OBJECTS=$(echo obj/ath_regd.o; for f in $DRIVER; do echo obj/ath10k_$f.o; done; for f in $LXSOURCES; do echo obj/lx_$(basename "$f" .c).o; done)

# --- tie it all into one object. What it then still wants is one of three things: a call of the
# kernel's (redwood_lx.h; the QMI helpers; the handful of C library functions XNU has under the same
# names with the same meaning), a function of a part of the driver that is not built yet, or a
# mistake. The second kind gets a stub each that says its name and answers 0; anything else
# missing ends the build.
KERNEL="memcmp memcpy memmove memset strcmp strncmp strlen strchr strrchr strlcpy strlcat bzero
	snprintf vsnprintf __stack_chk_fail __stack_chk_guard"
$LD -r -arch arm64 $OBJECTS -o out/all.o 2> out/ld.err || { cat out/ld.err; exit 1; }
llvm-nm -u --just-symbol-name out/all.o | sed 's/^_//' | sort > out/undefined.txt
# These mac80211/packet helpers are deliberately not implemented in TASK-006.
LX_GAPS="linuxkpi_cfg80211_calculate_bitrate linuxkpi_ieee80211_get_tid
 linuxkpi_ieee80211_next_txq linuxkpi_ieee80211_schedule_txq linuxkpi_ieee80211_stop_queue
 linuxkpi_ieee80211_tx_dequeue linuxkpi_ieee80211_txq_schedule_start linuxkpi_ieee80211_wake_queue
 linuxkpi_skb_copy lkpi_get_linuxkpi_ieee80211_regdomain"
: > out/lx-gaps.txt
: > out/stubs.txt
: > out/stubs.s
missing=
for s in $(cat out/undefined.txt); do
	case " $(echo $KERNEL) " in *" $s "*) continue ;; esac
	case $s in
	lx_os_*|section\$*) continue ;;
	ath10k_*|__ath10k_*) ;;
	*) case " $(echo $LX_GAPS) " in
	   *" $s "*) echo "$s" >> out/lx-gaps.txt ;;
	   *) echo "mk-ath10k.sh: nothing defines $s" >&2; missing=1; continue ;;
	   esac ;;
	esac
	echo $s >> out/stubs.txt
	printf '\t.globl _%s\n_%s:\n\tadrp x0, 1f@PAGE\n\tadd x0, x0, 1f@PAGEOFF\n\tb _lx_stub\n\t.cstring\n1:\t.asciz "%s"\n\t.text\n\t.p2align 2\n' \
		$s $s $s >> out/stubs.s
done
[ -z "$missing" ] || exit 1
$CC -c out/stubs.s -o out/stubs.o
# four names are shown: where the kernel enters (lx_prepare(), lx_start(), lx_stop() and lx_transmit() of redwood_lx.h)
printf '_lx_prepare\n_lx_start\n_lx_stop\n_lx_transmit\n' > out/exported.txt
$LD -r -arch arm64 -exported_symbols_list out/exported.txt out/all.o out/stubs.o -o out/ath10k.o 2> out/ld.err ||
	{ cat out/ld.err; exit 1; }
rm -f out/all.o
echo "mk-ath10k.sh: out/ath10k.o: $(llvm-size out/ath10k.o | awk 'NR == 2 { print $1 + $2 }') bytes of code and data from" \
	"$(echo $DRIVER | wc -w) of the driver's files; $(wc -l < out/stubs.txt) functions of the others are stubs (out/stubs.txt);" \
	"asks the kernel for $(llvm-nm -u --just-symbol-name out/ath10k.o | grep -vc 'section\$') names"
