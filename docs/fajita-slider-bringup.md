# Fajita alert slider bring-up

## Status

**Basic GPIO configuration, three-state reporting and normal restoration have now been observed on the phone**, in `logs/223652-run.log`. The 75-second session completed without panic or quarantine. Native iOS ring/silent/vibrate policy, the actual userland bridge, long dwell at every detent and repeated-cycle stability remain unverified. Device status is `partial`, not `works`.

Hardware evidence so far:

- `logs/204726-run.log`: the first session failed in Bluetooth's permanent-map cleanup before the slider ran.
- `logs/210256-run.log`: slider input validation rejected the inherited state; teardown panicked because a register view offset within a 16KiB VM page was passed to `ml_io_unmap` with a 4KiB length.
- `logs/212547-run.log`: r3 reached hello and returned at 75 seconds without panic. GPIO126 CTL `0x0357e000=0x1` was mux0/input with pull1 (down), contrary to DT `bias-disable`. It stopped before any detent event, and the exercised failure-cleanup path completed normally.

- `logs/223652-run.log`: all three original CTL values were `0x1`; explicit `slider_configure=1` completed bias-disable write/readback verification. Timestamped reports were silent at uptime180.841619s, vibrate at240.184207s and ring at240.332943s. Sampling ended at240.779067s and inherited pulls were restored/read back. The latter two reports were near the deadline, so these timestamps do not establish three-second stable holds or repeated transitions. Fifteen saved logs contain no panic or unconfirmed restoration; SOC100%, battery27.8–28.1°C, hottest recorded SoC sample37.1°C.

The separate `slider_configure=1` authorization does not weaken read-only mode or allow output/mux programming. The normal profile remains disabled. See [the integration record](fajita-peripherals-integration.md) and `work/slider-phone-20261111/evidence.md` for the scoped acceptance.

## Hardware provenance

Both local Nura DTBs describe `/alert-slider` as `gpio-keys`, EV_ABS type3/code0x22, with active-low contacts and values 0/1/2. The pinctrl group specifies `function="gpio"`, 2mA drive and `bias-disable`.

| Position | GPIO | Tile | CTL physical | IO physical |
|---|---|---|---|---|
| Silent / 0 | 126 | EAST | 0x0357e000 | 0x0357e004 |
| Vibrate / 1 | 52 | NORTH | 0x03934000 | 0x03934004 |
| Ring / 2 | 24 | SOUTH | 0x03d18000 | 0x03d18004 |

GPIO24's old NORTH assignment was incorrect and has been corrected in FAJITA-PLAN. SDM845 TLMM base is 0x03400000, tiles EAST/NORTH/SOUTH add 0x100000/0x500000/0x900000, and each GPIO has 0x1000 register spacing. CTL mux is bits5:2, pull bits1:0, output enable bit9; IO input is bit0. Interrupt configuration is CTL+8 and enable bit0.

Sources inspected as data, not executed:

- `work/fajita.dtb`: SHA256 `b387a7cb4801f58324dfbf886ee9eb6dd81acc3955974e5a380cb177e5714dfd`.
- `work/fajita-running.dtb`: SHA256 `198357ea48e4c394b26d6b500ddb8c0ba8447791956bdbf6ed88e682563be1ce`.
- [Linux v6.6 pinctrl-sdm845.c](https://raw.githubusercontent.com/torvalds/linux/v6.6/drivers/pinctrl/qcom/pinctrl-sdm845.c), SHA256 `fc2a1537bfa3ce16989fdc4a9a36204fe7e00b12e20fa49922643d4a87a43228`: PINGROUP24/52/126 and the CTL/IO/IRQ register fields.
- [Linux v6.6 gpio_keys.c](https://raw.githubusercontent.com/torvalds/linux/v6.6/drivers/input/keyboard/gpio_keys.c), SHA256 `2796bc84b883a04acdd5d779851707dbe62f9f4d34c5654b4cdb7155d85fcb1e`: EV_ABS contact reporting. This backend is an independent polling/debounce implementation, not a copy of Linux interrupt handling.
- The local build's U-Boot `drivers/pinctrl/qcom/pinctrl-qcom.c:38,47-51,181-188`: pull mask[1:0], bias-disable=0, pull-down=1, pull-up=3, and masked register programming.
- XNU8796.121.2 `osfmk/arm/io_map.c`, `osfmk/arm64/machine_routines.c` and `osfmk/arm/pmap/pmap.c`: reclaimable mapping API and VM-page versus hardware-page alignment requirements.

## Boot contract

| Arguments | Behavior |
|---|---|
| `slider` absent or 0 | No allocations, CPU identity read, mapping, register reads or writes, even if `slider_configure=1` is present |
| `slider=1`, configure absent/0 | Existing read-only inherited-input mode; never changes a register |
| `slider=1 slider_configure=1` | Temporarily apply DT bias-disable, subject to the constraints below; restore inherited pulls on stop |
| Other nonzero slider values, or configure outside0..1 | Reject before hardware access |
| `slider_seconds=1..300` | Finite session, default60 seconds; invalid bounds reject before hardware access |

`CONFIG_HAKIOS_SLIDER_FAJITA` is device-specific and default-off. Runtime additionally checks Qualcomm implementer0x51, CPU part0x802/0x803 and fajita framebuffer0x9d400000. This is a board sanity check, not independent authenticated identification.

The GPIO register spacing is **not** the VM allocation size. Each mapping uses `trunc_page`/`round_page`, `ml_io_map_unmappable(..., VM_WIMG_IO)`, and separate allocation base/span and offset register view. Only the allocation base/span is passed to `ml_io_unmap`.

## Authorized bias initialization

Only CTL pull bits1:0 of the three listed GPIO inputs may change:

1. Map the three windows and snapshot **all three** CTL words before any write. Reject all-ones reads, nonzero mux, output enable or enabled/unreadable IRQ configuration. No attempt is made to seize a pin from another function or interrupt consumer.
2. Save the full inherited CTL values. The desired values are exactly `saved & ~3u`; mux, direction, drive strength and reserved fields are preserved. Drive strength is not changed merely because DT also specifies it: these remain inputs.
3. Recheck each CTL and IRQ state immediately before mutation. If anything differs from the snapshot, stop and restore any earlier changes.
4. Publish that pin's pending-restore bit **before** the write, so interrupted or unacknowledged writes cannot escape cleanup.
5. Write the desired CTL value, issue the MMIO ordering barrier, and require exact readback. Unchanged, already-unbiased pins receive no write.
6. On success begin the existing 20ms polling, with the first sample after that delay. During configuration mode each scan also checks the full applied CTL and disabled IRQ state; drift stops the session.

There are no GPIO IO/output-latch, IRQ, regulator, PMIC, secure-access, OTP, storage or radio writes. The explicit source rationale is recorded in `tools/provenance.allow`. No automatic repair occurs in the original read-only profile.

These checks are **snapshots, not a lock excluding firmware or an unrelated TLMM writer**. The feature must be used only on the device-specific, reviewed test profile without competing owners of these contacts. A narrow source search found no second direct use of these GPIO addresses in the current common/device drivers; that does not prove exclusion against arbitrary future drivers or firmware.

## Restoration and failure handling

Each changed pin is restored on initialization failure, polling failure, timeout and normal stop:

- If CTL already equals its saved value, clear the pending bit without writing.
- Otherwise restore only when CTL still exactly equals this driver's applied value and the IRQ remains disabled. Write the saved word and verify it by reading back.
- A changed owner/state, all-ones read or failed restore leaves the pending bit set. Other pins still get independent restore attempts. Never guess a saved value, overwrite an unexpected owner or report successful restoration on an uncertain write.
- Pending restoration prevents **all** mapping teardown for this group, keeping a valid recovery mapping. Read-only state becomes unknown and the session cannot restart.

Normal `hakios_slider_stop()` inhibits work, takes the driver mutex, cancels/drains the callback, restores and frees the reclaimable windows only when ownership is released.

`hakios_slider_quiesce()` remains atomic inhibition only. In `loader_return`, **after other CPUs are parked**, `hakios_slider_restore_after_stop()` makes a bounded three-pin recovery attempt with no slider mutex, callback wait, unmap or console `printf`. The existing `loader_log_line` facility still makes a bounded spinlock attempt; this is not a blanket claim of lock-free logging.

Any nonzero returned mask feeds the loader's existing quarantine gate alongside audio/camera resource masks. The diagnostic includes `slider=<mask>`; RAM and mappings are retained, the kernel does not hand control back, and physical cold power-off is required. Ordinary cancellation does not clear an unresolved mask. This late path also covers a panic between pending-bit publication and the hardware write.

Fixed transaction counts and host tests do not bound an external abort or stalled physical MMIO load. Actual register readback behavior and CPU-parking guarantees still need hardware acceptance.

## State, debounce and userland boundary

Two matching scans are required before interpretation. Exactly one active-low contact is valid: in GPIO126/52/24 bit order, levels6/5/3 represent silent/vibrate/ring. Other combinations or torn scans are unknown, not guessed. Qualification requires three samples spanning at least40ms; gaps over100ms restart debounce.

`kern.hakios.slider_position`: -1 unknown/disabled/stopped/in transition; 0 silent, 1 vibrate, 2 ring. Qualified changes post `HAKIOS_SLIDER_STATE=6`, `finger=position`, x=y=0. No button DOWN/UP or consumer-mute toggle is synthesized. Unknown does not emit a fabricated detent; consumers retaining only events must consult the sysctl for validity.

The existing userland bridge publishes `com.hakios.slider.position` with an initial sysctl snapshot. **This is not a native SpringBoard ringer/vibration policy API.** No banner, ring suppression, vibration-only behavior or audio-policy success is claimed by this work.

## Configuration and validation

- `devices/fajita/configs/fajita-slider.config`: unchanged read-only profile.
- `devices/fajita/configs/fajita-slider-configure.config`: explicit `slider=1 slider_configure=1`, default60-second session.
- Shared input header/stubs and loader return hooks support both compiled-in and disabled configurations.
- Generated parameter catalogues include `slider_configure`. The normal fajita profile does not enable it.

Host checks on2026-11-11:

- `tools/slider-fajita-host-test.py`: **177 actual-C scenarios per page size**, both4096 and16384 bytes, ASan/UBSan. Includes all64 three-pin pull combinations, default-off/read-only gates, non-input/IRQ refusal before mutation, every initialization read/write failure, dropped/corrupted writes, field preservation, state drift, independent restores, retained mappings, deadline cleanup and interrupted writes before/after landing.
- `tools/native-media-stop-test.py`: **108 cases** plus live-ring visibility checks; restoration occurs after CPU park and any pending bit blocks handoff.
- `tools/peripheral-map-contract-test.py`: three negative controls prove old permanent-map and offset-unmap mistakes are rejected.
- `tools/fajita-peripherals-config-test.py`: independent opt-in profile, default/read-only nonauthorization, stub and shutdown wiring checks.

An independent scoped review found no confirmed overlooked defect, but explicitly retained the competing-writer assumption, bounded logger spin and lack of physical MMIO/SMP validation as limitations. Independent slider and baseline kernels compiled and linked; their raw builds retain only the existing kext symbol-set failures. Four QEMU gate/default cases reached hello and timed return with no panic. Package `work/slider-configure-20261111/` holds source/logs/hashes; slider kernel SHA256 `b7d98bdf421e0217306be91a599354484c1b1f8725c48ca74e4706cd8f713295`. Stable kernel/config/root/system hashes were unchanged. These tests do not validate real GPIO writes or restoration.

## Remaining acceptance

One normal configuration/three-state/restoration cycle is observed, not a durability or production-safety acceptance. Remaining checks include physical up/middle/down label confirmation, long dwell at each detent, repeated forward/reverse transitions, ambiguous-contact handling, and the real userspace event consumer. Restore-failure quarantine still has only mock coverage and needs controlled hardware validation. Any further phone session requires a separately confirmed cold start; do not reuse the consumed loader or relax mux/OE/IRQ checks. Native iOS policy integration remains separate from GPIO functionality.
