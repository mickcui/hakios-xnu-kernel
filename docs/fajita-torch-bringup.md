# Fajita PMI8998 torch bring-up

2026-12-06: the user confirmed Control Center torch operation in the [ccfix-r4c RAM session](../../work/opios-ccfix-r4c/live-latest.raw) with TORCH8998 and `torch=3`. Installed r7 contains that implementation and its controls. Physical lighting on r7 and camera flash remain unverified. [Installed image audit](../../work/install-r7-audit-20261206/evidence.md)

## November observer-only implementation

**Observer-only survey phone-tested; LED control remains host-mock-only and unverified.** In `logs/210256-run.log`, `torch=1` identified PMI8998 SID3:d300 APID252/EE0, type18/subtype03, read all ten survey registers, and emitted `survey only; no PMIC writes`. MODULE and CHANNEL were zero; STATUS3 was `c0`, which the current conservative health gate rejects. Its bit semantics require review before any lighting request; do not silently ignore it. That second session panicked later in slider cleanup. The third session `logs/212547-run.log` repeated the same survey/register values and returned normally at 75 seconds, without panic or LED/PMIC data writes. Lighting remains unverified. Target build and QEMU evidence are in [the integration report](fajita-peripherals-integration.md). No LED-enable or PMIC data writes were requested.

The device-local implementation is `devices/fajita/drivers/led/hakios.fajita_torch.c`. Its common-driver changes are in `drivers/camera/hakios.torch.c`: dispatch to the optional PMI8998 backend, refusal to enter Redwood's driver on SDM845 even without that backend, and shutdown dispatch. No new shared header or stub is needed. The survey-only `fajita-torch.config`, provenance entry, catalogue and device status are integrated.

This implements **one low-current torch channel**, not camera flash, not both color-temperature LEDs, and not an automatically enabled Control Center service. The device node is root-only. Keep the device status missing/unverified until observed hardware evidence exists.

## Hardware evidence

FAJITA-PLAN §4.13's base address and maximum currents are confirmed, but `0xd300` is a peripheral base, **not an enable register**. Writing the base alone is not a torch implementation.

Both local DT blobs were parsed directly without executing any downloaded source:

| Input relative to project parent | SHA-256 |
| --- | --- |
| `work/fajita.dtb` | `b387a7cb4801f58324dfbf886ee9eb6dd81acc3955974e5a380cb177e5714dfd` |
| `work/fajita-running.dtb` | `198357ea48e4c394b26d6b500ddb8c0ba8447791956bdbf6ed88e682563be1ce` |

Both have `/soc@0/spmi@c440000/pmic@3/led-controller@d300` with compatible `qcom,pmi8998-flash-led`, `qcom,spmi-flash-led`, enabled status, and `reg=<0xd300>`. Children use one-based `led-sources=<1>` and `<2>`; Linux converts these to hardware channels 0 and 1. Each has a 500,000 µA torch ceiling, 1,500,000 µA flash ceiling, and 1,280,000 µs maximum flash timeout. These are DT ceilings, **not validated safe bring-up operating points**. This implementation uses only channel 0 at a maximum programmed 100,000 µA.

Arbiter DT resources are core `0x0c440000`, write channels `0x0c600000`, observer `0x0e600000`, and configuration `0x0c40a000`, EE0. Linux v5 uses `0x80` observer stride, `0x10000` write stride, APID mapping at core `0x900+4*n`, and ownership at configuration `0x700+4*n`. The driver rejects unexpected versions, empty/oversized APID counts, ambiguous owned duplicate mappings, absent channels, wrong identities, mapping failures and non-EE0 write ownership.

### Actual source references

Read as untrusted data, fetched into fresh reference directories outside the repository; none was executed or compiled:

- Linux v6.12 [`drivers/leds/flash/leds-qcom-flash.c`](https://github.com/torvalds/linux/blob/v6.12/drivers/leds/flash/leds-qcom-flash.c): `mvflash_3ch_regs`, current conversion, channel mapping, strobe selection, torch timer disabling, and fault fields. Local `work/torch-linux-reference.O3kgxx/leds-qcom-flash.c`, SHA-256 `41575a93352acf5598563bcb943fbdf07931a443fd5ad649dc1d4bd836a0916f`.
- Linux v6.12 [`drivers/spmi/spmi-pmic-arb.c`](https://github.com/torvalds/linux/blob/v6.12/drivers/spmi/spmi-pmic-arb.c): arbiter v5 transactions/ownership. Local `work/torch-linux-reference.O3kgxx/spmi-pmic-arb.c`, SHA-256 `37913bfb3d7678bbb87f4f4ab6445d1910bd6d1259c7f6a45ce3970a62c7c0f2`.
- Linux v6.12 [`drivers/mfd/qcom-spmi-pmic.c`](https://github.com/torvalds/linux/blob/v6.12/drivers/mfd/qcom-spmi-pmic.c) and [`include/soc/qcom/qcom-spmi-pmic.h`](https://github.com/torvalds/linux/blob/v6.12/include/soc/qcom/qcom-spmi-pmic.h): SID2 peripheral `0x01`, type `0x51`, PMI8998 subtype `0x15`. Local source under `work/torch-pmic-reference.LmSdkE/`, SHA-256 `cba250364921bfff3e8cfe10372906631cf2cba70365b2d75eabb8822084b9bd`; header under `work/torch-pmic-types.v6mP0o/`.
- OnePlusOSS [`drivers/leds/leds-qpnp-flash-v2.c`](https://github.com/OnePlusOSS/android_kernel_oneplus_sdm845/blob/oneplus/SDM845_P_9.0/drivers/leds/leds-qpnp-flash-v2.c), branch `oneplus/SDM845_P_9.0`: register corroboration and `CURRENT_DERATE_EN` at `0x76`, bits 2:0 populated from droop/open/short detection booleans. Local `work/torch-vendor-reference.GMyqd4/leds-qpnp-flash-v2.c`, SHA-256 `7c02b35197720536916272a0c1061e70404cf2c21402bcbd455ec45bff7b2062`.
- Existing local vendor `work/oneplus-register-reference.15o7rW/pmi8998.dtsi`: SID3 flash base, protection properties and per-channel flash/torch definitions. Existing PMI8998 haptic backend supplied the project bus-lock/shutdown integration pattern, not a flash register layout.

The implementation is original; it uses these sources for hardware facts rather than copying their implementation.

### Register differences that matter

All addresses below are offsets within **SID3:d300**. A checked PMIC identification read also uses SID2:0104/0105.

| Offset | PMI8998 meaning | Access here |
| --- | --- | --- |
| `04/05` | flash type/subtype, required `18/03` | read |
| `08/09/0a` | channel faults, thermal/current/droop, timeouts | read; any nonzero byte rejects/stops |
| `40` | channel 0 timer | write zero, torch timer disabled as in Linux |
| `43` | channel 0 target, bits 6:0 | code 0–19, `(code+1)*5 mA` |
| `46` | module enable, bit 7 | enable/disable with readback |
| `47` | current resolution, channel 0 bits 1:0 | value 3 selects 5 mA steps |
| `49` | channel 0 strobe, bits 2:0 | value 1: software, level, active high |
| `4c` | channel enables, bits 2:0 | only channel 0 may be enabled; all disabled on stop |
| `76` | droop/open/short protection enables | read; require bits 2:0 all set |

Redwood's timer `3e`, target `42`, resolution `49`, and channel enable `4e` must **not** be reused. PMI8998 subtype `03` is distinct from Redwood subtype `07`.

The existing controller must be completely idle before ownership is accepted. Reserved bits are preserved; shutdown uses the initially read reserved bits and independently attempts both disable commands even if a read/command fails. No protection tuning, regulator, boost, mitigation, secure-access, OTP, interrupt configuration, or storage writes are made. Unknown or disabled protection controls cause refusal rather than guessed initialization.

## Runtime contract

No boot argument, `torch=0`, or unsupported modes produce no backend bus accesses. Positive supported modes also require the existing fajita framebuffer marker `0x9d400000` and a known Kryo385 MIDR (`0x517f803c` or `0x516f802d`). This is the project's platform identity check, not cryptographic board identification.

| Argument | Behavior |
| --- | --- |
| `torch=1` | Observer-only identification and bounded register survey; no PMIC writes, writer mapping, or device node. Observer command MMIO requests reads; it is not a PMIC data write. |
| `torch=2` | One low-current 100 mA torch interval with a 2 s software deadline; then verified off. No userland node. |
| `torch=3` | Root-only mode `0600` `/dev/hakios-torch`; initially dark, synchronous checked requests. |
| `flash_fajita=1` | Separate flash-request authorization only. Flash remains unsupported. |

The service expects exactly one native `uint32_t` per write/read, range 0–1000. Zero means off. Nonzero is a fraction of the 100 mA bring-up cap, rounded **down** to 5 mA steps; values 1–49 are rejected rather than raised above the requested current. Values 250/500/750/1000 request 25/50/75/100 mA. Invalid sizes, overrange values, unsupported operations and copy failures return errors. Read reports the quantized, register-verified setting, not measured brightness. A broken/uncertain state returns an error rather than a successful zero. Close requests off; one client's close can therefore turn off another client's request, a conservative choice.

Nonzero requests and level changes do not renew the original 2 s deadline. At expiry the channel/module are disabled, at least 2 s rest is required, and a zero request must be observed before another activation. Explicit off also starts the rest interval. No boot argument raises current or time limits; common `torch_secs` / `torch_max_s` are not used by this backend.

The worker checks at nominal 10 ms intervals, and requests/reads also enforce the deadline. Every SPMI transaction has a 2 ms polling timeout. **Two seconds is a software policy deadline, not a guaranteed wall-clock extinguish time:** scheduling, bus/lock latency and disable transactions can extend it, and a stalled CPU cannot enforce it. Linux disables the hardware timer in continuous torch mode, and this implementation does not claim otherwise. Production deployment requires a separately validated hardware-bound lighting strategy.

### Health, faults and shutdown

- Require known gauge telemetry: `battery_valid=1`, `battery_from_gauge=1`, `battery_present=1`, SOC 21–100%, battery temperature 0–44°C. `hakios_battery_temperature()` supplies the temperature; sysctls follow the existing battguard access pattern.
- Require `hakios_thermal_max_mc()` in `[0,70000)`. Unknown negative sentinel readings are not considered cool. Gauge/thermal drivers must be enabled and have produced usable samples; boot-time one-shot mode can conservatively refuse before that happens.
- Charger presence does not override limits. This does not change charging policy or replace battguard/thermal return logic.
- Check fault/status/protection bytes before enable and while active; also re-read all six programmed fields while active. Any I/O failure, fault, temperature/current-limit violation or setting mismatch disables service for the rest of the boot and attempts off.
- Every PMIC write verifies the exact APID and EE0 ownership under the shared SPMI lock, then checks completion and readback. A changed mapping/owner does not authorize a blind cleanup write.
- Stop attempts the channel and module independently, including after errors and ambiguous successful writes. If off cannot be confirmed, log `OFF UNCONFIRMED; physical power-off required`; never claim optical off or a successful state read.
- `hakios_fajita_torch_quiesce()` is only for the existing `loader_return` stage **after other CPUs are parked**. It takes neither the driver mutex nor the shared SPMI lock, so a parked CPU holding either lock cannot deadlock cleanup. No sleep or worker acknowledgement is required. Normal requests/worker processing use the mutex and bus lock.
- The inherited battery and thermal public APIs do not expose sample timestamps/coherent cross-field snapshots. The gauge's valid/unavailable indication is used, but frozen stale values cannot be detected here. This is an unresolved integration safety limitation, not hidden by the mocks.

### Flash is deliberately unavailable

`int hakios_fajita_torch_flash(uint32_t ua, uint32_t us)` returns `EPERM` without exact `flash_fajita=1`, and `ENOTSUP` with it. It performs no mappings or bus transactions. Torch level never selects flash, and no flash ioctl/node is registered.

Actual camera flash still requires verified BOB supply/current budgeting, battery impedance/headroom/mitigation integration, ownership arbitration with the camera, proven hardware timer behavior and timeout cleanup, and a sensor exposure synchronization contract. The Linux source describes a hardware flash timer, but **no flash is enabled here**, so no independently bounded flash claim is made. The DT's 1.5 A ceiling is not permission to try it. Source 2/color mixing and optical/current calibration also remain unverified.

## Integration contract

The device conf, provenance entry and survey-only fragment register the backend as follows:

```text
driver TORCH_PMI8998
    file    bsd/dev/hakios.fajita_torch.c
    requires TORCH BATTERY THERMAL
    default n
    help    fajita PMI8998: torch=1 observer, torch=2/3 opt-in <=100mA/2s software-bounded torch; flash unavailable
```

- Place this in `devices/fajita/drivers/led/conf`. The backend is initialized by the existing common torch hub; do not add a duplicate STARTUP call. Both common calls are compile-guarded, so no new stubs are needed. The shared SPMI lock is in core/platform, not a BUTTONS dependency.
- `HAKIOS_TORCH_PMI8998` is both backend-selection and compile-time write integration gate. Without it the backend's `put()` cannot issue writes. **Do not enable `CONFIG_HAKIOS_TORCH_PMI8998=y` before provenance registration.** Runtime `torch=2/3` is still separately required for writes. Keep the baseline default off and any initial fragment survey-only.
- Operational service requires the gauge provider `BQ27441` and its existing `battery=1 battery_bq=1` path, plus the thermal provider, with actual valid samples. No unknown telemetry bypass is provided.
- Catalogue `flash_fajita` as exact value 1, separate authorization, unsupported execution. Update torch catalogue/help with device-specific modes and fixed caps. Do not advertise flash or Control Center success.
- Keep FAJITA-PLAN §4.13 and `device.conf` status explicitly unverified; distinguish implementation/mock validation from parent compilation/QEMU and physical test evidence.
- Existing `hakios_torch_quiesce()` routing preserves the loader's normal, battery/thermal return, and panic cleanup path. It does not itself add a loader quarantine policy for an unconfirmed off; logging is not proof of a safe restart. A future hardware protocol must define how unconfirmed off blocks reuse or requires physical power-off.

Exact provenance rationale for the parent-owned `tools/provenance.allow` entry:

```text
open     devices/fajita/drivers/led/hakios.fajita_torch.c   original PMI8998 torch; TORCH_PMI8998 build registration plus torch=2/3 and fajita/PMIC/type-subtype/APID EE0 checks; only SID3:d300 offsets 40/43/46/47/49/4c, channel0 <=100mA in 5mA steps, 2s software deadline/10ms checks and >=2s rest/zero rearm; every write read back, independent channel/module off on fault/exit; inherited droop/open/short enables and known gauge/SoC telemetry mandatory; torch=1 observer-only; flash_fajita authorization still returns unsupported; no regulator/BOB/OTP/secure-unlock/storage writes; CPU-stall and telemetry-freshness limitations documented; host mocks only, no phone validation
```

## Host validation

Run in Linux/WSL with clang and Python (no phone access):

```sh
python3 -I tools/torch-fajita-host-test.py
```

The tool compiles the real backend C, replacing only platform headers and the two raw MMIO primitives with mocks. It uses `-Wall -Wextra -Werror`, AddressSanitizer and UndefinedBehaviorSanitizer, in fresh temporary directories removed afterward. Common init dispatch is extracted from the actual shared source and compiled both ways; shutdown dispatch ordering is checked structurally.

Result on 2026-11-11:

```text
torch approved: 1352 cases passed (all levels, transactions, faults, timers, shutdown)
torch provenance-disabled: 14 cases passed
common torch dispatch: 41 cases passed
common torch dispatch: 41 cases passed
```

1448 reset-counted scenarios total, with multiple assertions per scenario. Coverage includes no-argument/wrong-board modes; all 1000 nonzero levels; APID/count/version/identity/owner/mapping failures; compile-disabled PMIC-write refusal; every activation write failing or reading back incorrectly even after physically landing; unknown telemetry and hot/low battery; status bits; running field drift; invalid I/O; deadline/rearm/rest; repeated requests not extending deadlines; close and parked-CPU shutdown; cdev/devfs failures; and the actual one-shot worker. Bus completion errors, denied/dropped/timeout status and off-unconfirmed errors are exercised.

Mocks do **not** establish electrical behavior, register retention, physical fault detection, current accuracy, scheduling latency, stale-telemetry detection, or optical success. No phone command or test procedure is implicitly authorized by this document.
