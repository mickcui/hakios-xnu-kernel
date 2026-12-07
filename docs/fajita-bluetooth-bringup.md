# Fajita WCN3990 Bluetooth bring-up

## Status — Bluetooth remains unavailable

Implemented and host-tested on 2026-11-11:

- Device-specific, opt-in **read-only GPIO snapshot**, not radio initialization.
- Bounded H4 command/event byte-stream helpers and WCN3990 version/TLV codecs,
  tested against mock transports using the actual C implementation.
- Common-driver isolation so an SDM845 request cannot reach Redwood's TLMM.

**Not implemented or demonstrated:** native GENI UART transport, clock/power
ownership and restoration, controller firmware installation, IBS, discovery,
pairing, ACL/audio traffic, or a Darwin Bluetooth controller/user client.
First authorized RAM-only attempt (2026-11-11, `logs/204726-run.log`) read all four pins, then panicked before the completion marker: `ml_io_map()` allocated in permanent `io_submap`, but `ml_io_unmap()` tried to remove it from `kernel_map`. The exact kernel backtrace resolves to `_bt_fajita_init+0x224` and `kmem_free_guard`/`vm_map_delete`. Use `ml_io_map_unmappable(..., VM_WIMG_IO)` for this reclaimable window, after KMEM initialization. Second authorized attempt `logs/210256-run.log` completed the snapshot and cleanup without this panic; all four GPIOs reported function0, not qup6. That run subsequently panicked in slider cleanup. Third attempt `logs/212547-run.log` again completed the Bluetooth snapshot and then reached hello and a clean 75-second return. This remains only pin-snapshot evidence, not controller functionality. No firmware extraction, PMIC writes or commits were performed.
Target build and wrong-board QEMU evidence are recorded in [the integration
report](fajita-peripherals-integration.md). Do not mark Bluetooth working
or partial based solely on the snapshot or codec tests. Device status should
remain `missing` until an actual controller path is validated.

## Boot contract and isolation

`CONFIG_HAKIOS_BT_FAJITA` selects the device implementation. The normal device
profile must leave it disabled; an isolated test fragment may enable it.

| Request | Result |
|---|---|
| `bt` absent or `bt=0` | Immediate return, no CPU-ID read, map, MMIO, write, allocation or worker |
| `bt=1` on a matching fajita build/platform | One snapshot of GPIO45–48 configuration and I/O registers; eight MMIO reads, no writes |
| `bt=1` on a mismatching CPU/framebuffer | `bt-fajita: platform mismatch; stopped`, no mapping/MMIO |
| Any other nonzero `bt` value | Explicit refusal before CPU-ID/map/MMIO; no fallback to another board |
| `bt_again` absent or zero | Single snapshot |
| `bt_again` nonzero | Explicit refusal, no MMIO (repeat snapshots are not implemented here) |

The platform sanity check matches the other fajita drivers: Qualcomm CPU
implementer `0x51`, part `0x802` or `0x803`, and framebuffer base `0x9d400000`.
It is **not** an authenticated DT/board identity mechanism. The symbol must
remain device-specific, not be enabled on arbitrary boards sharing that CPU.

The common `drivers/bluetooth/hakios.bt.c` now returns after the boot gate when
`HAKIOS_BT_FAJITA` is built; each implementation has its own STARTUP and there
is no dispatch/stub dependency. Without that symbol, the common driver refuses
an SDM845 CPU **or** fajita framebuffer before Redwood MMIO. It also rejects
unsupported nonzero modes and checks failure to allocate its repeat callback.

Successful snapshot marker:

```
bt-fajita: pin snapshot complete; radio/HCI/firmware/Darwin NOT verified; no writes
```

Native-mode refusal marker:

```
bt-fajita: refused; only bt=1 pin snapshot implemented, native transport/power/firmware/bridge unavailable
```

An all-ones register value or mapping failure stops the snapshot without its
completion marker. The TLMM mapping is released on both completion and an
all-ones failure; no mapping is retained by this one-shot snapshot. There is no
recurring callback, thread or hardware poll.
A software timeout cannot rescue a hung fabric load, which is why this code
**does not map or read GENI**, even for a "read-only preflight".

## Evidence and corrected assumptions

Both local DT revisions were inspected; their firmware names differ.

| Evidence | Fact |
|---|---|
| `work/fajita-running.dtb`, also decoded in `work/old/fajita-running.dts` | `/soc@0/geniqup@8c0000/serial@898000`, `qcom,geni-uart`, range `0x898000..0x89bfff`; interrupt `<0 607 4>` (SPI index 607, GIC INTID 639); active four-pin pinctrl |
| `work/fajita.dtb`, freshly decoded in `work/bt-dt-reference.IOeKfM/fajita.dts` | Same transport, speed and pin assignments; child `qcom,wcn3990-bt` |
| Both Bluetooth nodes | `max-speed = 3200000`; no Redwood GPIO84/85/86 reset/switch contract |
| Four-pin pinctrl | GPIO45 CTS (pull-down), GPIO46 RTS / GPIO47 TX (2 mA, bias disabled), GPIO48 RX (pull-up); function `qup6` |
| Linux v6.6 `pinctrl-sdm845.c` | All four GPIOs are EAST, mux slot 1 for qup6; GPIO control offset `0x1000 * pin`, I/O offset `+4`; TLMM base `0x03400000` plus EAST `0x00100000` |
| Old running DT | `firmware-name = "oneplus6/crnv21.bin"` |
| New `fajita.dtb` | `firmware-name = "OnePlus/enchilada/crnv21.bin"` (the plan is correct for this revision) |
| Linux v6.6 `btqca.c` | NVM path is prefixed with `qca/`; patch is `qca/crbtfw%02x.tlv` with suffix derived from the controller's ROM response, **not assumed** from the DT name |

Neither firmware file was found in the local project by the filename search.
No firmware was downloaded, redistributed or sent to a controller. Provisioning
must select the correct board NVM and record its source/hash, not silently
substitute between the two DT names. `crbtfw21.tlv` is conditional on a matching
reported ROM version, not a universal patch filename.

The supply phandles resolve to:

| Supply | Resolved resource | DT voltage |
|---|---|---|
| vddio | fixed PM8998 SMPS4 / `vreg_s4a_1p8`, always/boot on | 1.8 V |
| vddxo | PM8998 LDO7 | 1.8 V |
| vddrf | PM8998 LDO17 | 1.304 V |
| vddch0 | PM8998 LDO25 | 3.300–3.312 V |

LDO7/17/25 are shared with Wi-Fi. The old tree uses phandles 0x56–0x59,
whereas the new tree uses 0x57–0x5a; phandle integers are not hardware addresses.
The existing Wi-Fi code's RPMh helpers are internal and do not provide a shared,
reference-counted Bluetooth ownership/rollback API. An already working Wi-Fi
connection does not prove that BT is powered or permit disabling its supplies.

## What a real native implementation still requires

1. **Clock and GENI ownership.** Linux v6.6 `qcom_geni_serial.c` verifies loaded
   SE firmware protocol equals UART before programming packing, FIFO thresholds,
   RX/TX commands, flow control and termios. It uses wrapper resources,
   interconnect and OPP votes. GCC SDM845 identifies SE6 RCG at offset `0x17754`,
   branch status at `0x17750`, and the shared enable register at `0x5200c` bit
   16. These are research evidence only; this implementation does not access
   them. A branch bit is not proof of safe powered register access or resource
   ownership. Do not reuse the touch driver's other QUP engine's values. A
   native provider needs validated clock parents/dividers for 2400, 115200 and
   3200000 baud, prerequisite resources, bounded completion, and rollback that
   does not damage other serial engines. This has not been established.
2. **Power pulses, not a guessed reset GPIO.** Linux `qca_regulator_init()` and
   `qca_send_power_pulse()` use shared regulators, a `0xc0` power-off byte at
   2400 baud, then `0xfc` power-on at initial 115200 baud, with hardware flow
   control disabled during pulses, bounded drain, delays (off 1–10 ms, on
   100 ms), and port reopen to synchronize RTS/CTS. No such sequence is issued
   here. In particular, the byte `0xfc` also means IBS wake-ack in another
   protocol phase; it must never be emitted by an unphased generic byte parser.
3. **Firmware and versioned initialization.** Linux reads the WCN3990 version,
   switches to operational speed, then downloads patch and board NVM. This is
   more involved than the plan's simplified "download then increase baud".
   Its TLV download mode determines VSE/Command-Complete expectations; the last
   segment needs special handling. NVM tag 17 changes transport/baud, tag 27
   enables sleep. A genuine loader must correlate commands/responses, check
   controller status, handle drain/baud transition, verify version after reset,
   and obtain a legitimate unique BD_ADDR. Structural parsing or successful
   byte writes are not evidence of firmware acceptance. No missing-file
   fallback to "ROM firmware success" should be added to this port.
4. **IBS and data transport.** Linux uses `0xfd` wake indication, `0xfc` wake
   acknowledgement, `0xfe` sleep indication and TX/RX clock votes. Runtime
   HCI needs packet queues, framing recovery, command credits, ACL/SCO/ISO as
   appropriate, bounded wake/retransmit, suspend/resume and teardown. The
   bootstrap helpers intentionally reject non-event/IBS input, not consume it
   as an HCI event or pretend it was handled.
5. **Darwin bridge.** There is no IOBluetooth HCI controller/user-client bridge
   in the searched HakiOS C/C++/Objective-C sources. An H4 byte stream is not a
   service to which the stock iOS `bluetoothd` can simply attach. Establish the
   actual private controller/provider and user-client ABI for the shipped OS,
   then implement event/ACL routing, lifecycle, power, permissions and pairing
   persistence. Do not register an empty service or create a device node as
   evidence that Bluetooth works.

This is a source-backed reason to stop, not a claim that GENI or WCN3990 are
inherently unsupported. No register or regulator sequence was invented to
make the feature look complete.

## Implemented software pieces

`hakios.bt_fajita_protocol.c/.h` are independently implemented wire helpers,
with no startup activity and **no installed native provider**:

- H4 command encoding (255-byte parameter bound), partial/nonblocking writes.
- Incremental event reception with exact frame lengths, no overread into the
  next frame, and output cleared on error. Event payload limit is 255 bytes.
- One deadline across an entire send/receive, maximum 2 seconds and a hard
  20,000 callback poll budget (so a frozen clock cannot loop forever). Backward
  time, overflow, late completion and impossible provider byte counts fail.
- WCN3990's exact 14-byte vendor version payload and ROM-derived suffix.
- Strict TLV response decoding: **every nonzero controller result is an error**.
- Immutable structural TLV inspection, a local 1 MiB policy ceiling, checked
  patch header/data bounds and download-mode range, checked NVM record lengths
  including tags 17/27 and duplicate handling. This is not authentication or
  hardware compatibility verification.
- Qualcomm TLV segment command encoding, capped at 243 payload bytes.

The provider contract requires nonblocking bounded callbacks. No caller-side
loop can bound a callback that itself hangs on powered-off MMIO. On any I/O,
framing or timeout failure the provider/session must be discarded/reset before
retry; these helpers do not attempt unsafe in-stream resynchronization. A send
returning `FB_OK` means provider byte acceptance only, **not TX drain, command
acknowledgement, radio readiness or firmware installation**.

## Host validation

Run from Linux/WSL with clang and Python 3:

```
python3 tools/bt-fajita-test.py
```

Observed result:

```
platform: 35 assertions passed
platform: 33 assertions passed
protocol: 10018 assertions passed
Bluetooth host tests PASS; no UART provider, radio or Darwin functionality claimed.
```

The tool compiles the actual new C files and the whole common `hakios.bt.c`,
not a translated Python model or copied implementation. ASan/UBSan and
`-Wall -Wextra -Werror` are enabled. MMIO is mocked with read-only memory so
accidental writes fault. Tests cover both symbol-present and symbol-absent
common guards, off/wrong-board/rejected modes, mapping failure, all eight
all-ones GPIO cases, callback allocation failure, 0..255-byte event/command
boundaries and fragmentation, truncation, non-event/IBS refusal, stuck/late/
wrapped clocks, I/O errors, malformed responses/TLVs, segment limits and 5000
seeded malformed firmware cases. All binaries and mock include files live in
a temporary directory and are removed afterwards. No full kernel build or
phone access is part of this test.

## Integration contract

Device `drivers/bluetooth/conf`:

```
driver BT_FAJITA
    file    bsd/dev/hakios.bt_fajita.c
    file    bsd/dev/hakios.bt_fajita_protocol.c
    default n
    help    Fajita WCN3990 pin snapshot (bt=1) and bounded bootstrap codecs; no native HCI
```

The sibling header is copied automatically by `xnu/sync-drivers.sh`; do not
list a header as a compile source. No `requires BT`, common map entry, shared
header, hub hook or stub is needed. Prefer common `CONFIG_HAKIOS_BT=n` in a
fajita BT test fragment; the common guard also protects accidental co-builds.
Add the symbol to generated configuration documentation and catalogue through
the normal tools. `bt`/`bt_again` already exist; their documentation needs the
fajita semantics above. Keep baseline off and hardware status `missing`.
Update plan 4.13 to distinguish implemented snapshot/codecs from missing native
transport and bridge, include the two firmware-name revisions, and correct the
initialization order before scheduling authorized hardware work.

**PMIC/provenance:** this change issues no PMIC, RPMh, TLMM, GCC, UART, storage
or DMA writes. No new provenance exemption is warranted. Future power support
requires an audited shared-resource acquisition/release contract and explicit
provenance rationale for each PMIC/RPMh command before integration.

## Reference provenance

Read-only references were downloaded into a new empty directory
`work/bt-linux-reference.Yv49UP`, from
`https://raw.githubusercontent.com/torvalds/linux/v6.6/` with these suffixes.
No downloaded code was executed or built. They were read as hardware/protocol
evidence, not incorporated as Linux framework/control code.

| Path | SHA-256 |
|---|---|
| `drivers/bluetooth/hci_qca.c` | `0608f3d327843b60759fe1eea0ec12301498277c4ac019a4c53f81a9c2314030` |
| `drivers/bluetooth/btqca.c` | `23cd094338bfb84729f833a749539398ab04bf354c75230330179fba6bd0b01b` |
| `drivers/bluetooth/btqca.h` | `e9bdc85bd822e352d62b9f2d21d202518ec31707ab418c80d4b0d773bef840ee` |
| `drivers/tty/serial/qcom_geni_serial.c` | `fd6fc39060bdd9a41725bb877ab2a4eb666ff40d8ab4563b7fcdf8683875d268` |
| `drivers/pinctrl/qcom/pinctrl-sdm845.c` | `fc2a1537bfa3ce16989fdc4a9a36204fe7e00b12e20fa49922643d4a87a43228` |
| `drivers/clk/qcom/gcc-sdm845.c` | `c5271e56935bfee5e8387e48cf3212cb91a10fcaf732e46e5379e9169fbdd695` |
| `arch/arm64/boot/dts/qcom/sdm845-oneplus-common.dtsi` | `b04ee5753ecb29ce2d70e7b49a79fcccd92bbc711819df613abc89455f117bb2` |

Local DT SHA-256:

- `work/fajita-running.dtb`: `198357ea48e4c394b26d6b500ddb8c0ba8447791956bdbf6ed88e682563be1ce`
- `work/fajita.dtb`: `b387a7cb4801f58324dfbf886ee9eb6dd81acc3955974e5a380cb177e5714dfd`
