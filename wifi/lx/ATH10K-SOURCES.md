# Where the ath10k glue comes from

`tools/mk-ath10k.sh`, `wifi/lx/include-ath10k/`, `wifi/lx/include/lx_ath10k_cfg.h`, `wifi/lx/include/lx_wlfw.h` and
`wifi/lx/src-ath10k/` are the first 1044 lines of `patches/hackios-kernel.patch` of dipper-xnu
(https://github.com/youzjuzi/dipper-xnu, commit `4e82c70`, copyright (c) 2026 yanei). Its
`docs/legal/LICENSE_REVIEW.md` lists them as original work under the MIT license; `lx_ath10k_gaps.c` follows FreeBSD's
`linux_80211.c` (BSD-2-Clause, author notice in dipper-xnu `LICENSES/FreeBSD-linux_80211-BSD-2-Clause.txt`).

Changed here for the HakiOS tree of 2026-11: `mk-ath10k.sh` takes `bsd/sys/hakios.{lx,qmi}.h` (`LX_HAKIOS_*`), adds
theos's toolchain to `PATH`, and calls `llvm-nm --just-symbol-name`. The driver itself (Linux 7.0.14
`drivers/net/wireless/ath/ath10k`, ISC) is downloaded and checked by the script and is not in the repository.
