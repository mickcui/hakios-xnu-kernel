# Fajita vibration / haptic bring-up

2026-12-06: the user confirmed system vibration with HAPTIC8998 and `haptic=5` in the [audio/haptic RAM session](../../work/opios-r5-audio-haptic/live-latest.raw). Installed r7 contains this implementation and enables it. UI vibration on installed r7 and sustained or calibrated output remain unverified. [Installed image audit](../../work/install-r7-audit-20261206/evidence.md)

Status, 2026-11-11: **basic direct-PCM motor playback and shutdown passed on the phone** in `logs/000717-run.log`. User explicitly felt three distinct pulses and cessation. Kernel confirmed three BUSY-observed starts (812/1276/1624mV), checker result0, final EN/PLAY off with plays3/stops5/capped0. Device status is `partial`: CoreHaptics/UI integration, calibration and sustained use are not accepted. Evidence: `../work/haptic-functional-20261111-r3/evidence.md`. Earlier failed runs remain failures, not retroactively reclassified.

The shared 90-second RAM-only session returned normally. APID250/EE0, haptics type0x15/subtype0x09, ten registers and `survey complete; no PMIC writes` were captured; STATUS/EN/PLAY were zero. No PCM service or motor activity was requested. Highest logged chip temperature was 70.4 C and BQ274xx SOC100%, but battguard reported -1% (not actionable), and GPU exit logged SMMU restoration FAIL. These are unresolved system warnings, not a clean full acceptance. Evidence: `../work/three-preflight-20261110/evidence.md`; kernel SHA256 `d8d9b82c36ac43d3877878bc67da98f094061d647fcd2aa57ebdc5e7475cc65b`.

## Active hardware attempts (2026-11-10/11)

Local cleanup, 2026-11-15: at the user's request to reclaim disk space, the Windows copies of `work/haptic-functional-20261110/root-haptic-functional.apfs` and `work/haptic-functional-20261110-r2/root-haptic-functional.apfs` were deleted. The latter was also reused by the successful third attempt. Logs, source and historical hashes remain; repeating these runs requires rebuilding and verifying the root, not using the now-absent paths. See workspace `work/test-image-cleanup-20261115/manifest.json`. Hardware acceptance status is unchanged.

- `logs/233545-run.log`: configuration and PCM node ready, but first PLAY=0x80 failed readback; driver latched unavailable before the checker opened. User reported no vibration. Returned with verified EN/PLAY off; not a functional pass.
- `logs/235229-run.log`: custom HAL executable removed only from the separate test root to isolate raw stimulus. First checker pulse reached the backend; diagnostic evidence: `owner=1 bus=0x1 read=1 back=0` for PLAY=0x80. Failure cleanup read STATUS=0, EN=0, PLAY=0. User again reported no vibration. Not a functional pass.
- Both runs: no GPU started, no SMMU-restoration warning; the three battery sysctls now carry `CTLFLAG_KERN`, so battguard reads real SOC100% instead of -1%. This verifies kernel access, not a physical low-charge trip.
- The subsequent candidate does not raise drive limits or waive bus/fault/stop checks. Current SDM845 Linux [qcom-spmi-haptics.c](https://gitlab.com/sdm845-mainline/linux/-/blob/85f1df2a4ec71d7a91dd95a7a49f889d1595ffa8/drivers/input/misc/qcom-spmi-haptics.c) writes PLAY as a command and uses STATUS.BUSY (bit1) for active state. The candidate accepts a successful PLAY read of0 or0x80 **only if BUSY is observed within a bounded 5ms polling window**; all other configuration/stop writes still require exact readback. A bus transaction alone never counts as motion. 90 backend checks include command self-clear, stuck-idle refusal and cleanup; 23 battery guard and28 stimulus checks pass.
- `userland/src/haptic_check.c`: bypasses CoreHaptics/HAL, checks valid/present/SOC/battery and chip temperature, sends three100ms PCM envelopes with1s rest. It explicitly does not equate successful writes with physical vibration. Ordinary userland builds include the tool but do not automatically run it.

Evidence directories: `../work/haptic-functional-20261110/`, `../work/haptic-functional-20261110-r2/`, and the subsequent candidate in `../work/haptic-functional-20261111-r3/`. Each phone run requires a separately confirmed cold boot; no reuse, no flash/erase, no amplitude escalation on failure.

## Scope

The device-local PMI8998 backend uses the existing audio HAL's `Actuator` output and `/dev/hakios-haptic` ABI: signed 16-bit little-endian, mono PCM at 48 kHz. It converts the PCM **envelope** into fixed-frequency LRA effects. It does not reproduce Apple's actuator waveform, sharpness, arbitrary CoreHaptics frequency curves, or closed-loop calibration.

The common `hakios_haptic_init`, `hakios_haptic_pretend`, and `hakios_haptic_quiesce` entry points select the device backend when `HAKIOS_HAPTIC_PMI8998` is built. They return without entering the AW86927 implementation. The backend requires the common HAPTIC symbol, so the existing disabled-driver stubs do not collide. Redwood's default provider is unchanged. No new IOKit service impersonating an Apple haptic engine is necessary.

The HAL now retries an unavailable device at most once per second while nonzero PCM is supplied. It also handles fatal/short writes by closing the fd and retrying later; transient EAGAIN/EINTR drops that buffer rather than blocking or replaying stale feedback. This fixes the permanent loss of feedback if the asynchronous kernel worker registers its node after the HAL's first request.

## Hardware evidence

- `work/fajita.dtb`: `/soc@0/spmi@c440000/pmic@3/haptics@c000`, `qcom,pmi8998-haptics`, SID 3 / peripheral 0xc0. Sine=0, **buffer mode=1** (not direct mode), period=4255 us, brake `[3,3,2,1]`.
- SPMI DT regions: core 0x0c440000, channels 0x0c600000, observer 0x0e600000, config 0x0c40a000; execution environment 0.
- PMI8998 register descriptions: [Caleb Connolly's 2022-10-10 Linux submission](https://lists.openwall.net/linux-kernel/2022/10/10/944). This is a public patch, **not a claim that this driver is in Linux v6.12**. Local reference HTML SHA256: `8db2e0be93cbc8e105c1077ae933c62944c0d771559f2da204fc5cfd775059cb`.
- Arbiter layout: [Linux v6.12 spmi-pmic-arb.c](https://github.com/torvalds/linux/blob/v6.12/drivers/spmi/spmi-pmic-arb.c); local SHA256 `37913bfb3d7678bbb87f4f4ab6445d1910bd6d1259c7f6a45ce3970a62c7c0f2`.
- PMIC identity: Linux v6.12 `drivers/mfd/qcom-spmi-pmic.c` and `include/soc/qcom/qcom-spmi-pmic.h`: SID 2, 0x104 type=0x51, 0x105 subtype=0x15. The haptics block's own type/subtype are logged; their precise revision remains a hardware-survey acceptance item, not an invented numeric match.

The old porting-plan register guesses were wrong. The implemented offsets are:

| Register | Address / value |
|---|---|
| Status | 0xc00a; short bit 3, auto-res error bit 4 |
| Enable / play | 0xc046 / 0xc070, bit 7 |
| Brake enable / pattern | 0xc048 bit 0 / 0xc05c = 0x6f |
| Auto resonance enable | 0xc04b bit 7; disabled for fixed-frequency bring-up |
| Actuator / shape / source | 0xc04c bit 0=0; 0xc04d bit 0=0; 0xc04e bits 5:4=1 |
| VMAX | **0xc051**, bits 5:1, 116 mV per step; overdrive cleared |
| Current limit | 0xc052 bit 0=0 (400 mA) |
| Period | 0xc054=0x53; 0xc055 low nibble=3; 0x353 × 5 us = 4255 us |
| Repetition / samples | 0xc05e repeat fields zero; eight samples 0xc060–0xc067, 0x3e without sign/overdrive |

The new code is a separate implementation using documented register semantics, not a copied Linux driver. It does not transplant known bugs from the reference patch, such as its short-circuit debounce mask/value mismatch or magnitude scaling. No downstream proprietary waveform firmware is required.

## Runtime safety and limitations

- Default fajita configuration is unchanged and does not build/start this backend. The opt-in fragment builds it but defaults to **`haptic=1`**.
- No boot argument, `haptic=0`, unsupported modes (2/3/4 or values outside 1/5), or a mismatched framebuffer/MIDR causes no register mapping or SPMI transaction.
- `haptic=1`: checks exact known arbiter v5, bounded channel count, PMIC identity and prints selected haptic registers. It writes only arbiter **observer commands** needed to read PMIC registers, never PMIC data, and never maps a write channel.
- `haptic=5`: additionally requires the haptics channel's EE0 ownership. Every PMIC write rechecks APID identity and ownership, uses a register whitelist and verifies readback. Regulator, charger, OTP, secure-unlock and storage addresses are not writable.
- Configuration first clears PLAY and EN. Both clears are attempted even if the first fails. No motor activity occurs until PCM arrives.
- Initial limits: VMAX at most **1624 mV**, 400 mA current-limit selection; 20 ms minimum transient, 200 ms playback deadline, 200 ms rest after every activation. The worker polls at 5 ms intervals, so these are software deadlines, **not exact hardware cutoffs**; bus/scheduler latency can delay stop.
- Every active poll checks short/auto-res error status. Errors latch the driver unavailable for the rest of the boot, reject new writes with ENXIO, and attempt both stop writes. Fault latches are not cleared to force another attempt.
- PCM writes accept even byte lengths up to 64 KiB, safely handle -32768 and reject malformed/faulted buffers. Input state is synchronized; PMIC I/O runs only in the worker, never in the audio write callback.
- Loader-return/panic cleanup clears PLAY/EN without acquiring a potentially abandoned bus lock after other CPUs have stopped. A failed cleanup prints `OFF UNCONFIRMED; cold power-off required`; it never reports a verified off state falsely.
- Software cannot guarantee shutdown when a CPU or bus hangs. No hardware watchdog/timed shutdown has been verified. This is a conservative bring-up implementation, not unattended production haptics.
- The 200 ms rest intentionally suppresses rapid consecutive taps and truncates long feedback. Intensity, braking, temperature behavior, power draw, and motor sensation require actual hardware calibration. Successful CoreHaptics API calls are not evidence that the motor vibrated.

The PMIC write scope is recorded in `tools/provenance.allow`.

## Configuration and tests

Run from the kernel repository; these commands do not contact a phone:

```sh
python3 tools/hakios-config.py defconfig fajita fajita-haptic --config /tmp/fajita-haptic.config
python3 tools/hakios-config.py check --config /tmp/fajita-haptic.config
python3 tools/hakios-config.py args --config /tmp/fajita-haptic.config
python3 tools/haptic-pmi8998-test.py
python3 tools/haptic-hal-test.py
python3 tools/haptic-config-test.py
python3 tools/drivers-check.py
python3 tools/boot-args.py --check
python3 tools/hakios-device.py check fajita
python3 tools/docs-gen.py --check
```

Host tests compile the actual backend and HAL sink against mocks under ASan/UBSan. They test gating, mapping failures, bus error/timeout states, ownership, the write whitelist, PCM bounds, clipping, stale input, minimum pulse duration, rest/deadline behavior, fault latching and shutdown even with an abandoned bus lock. They cannot validate the physical register behavior or sensation.

The general `hakios-config-test.py` suite has four pre-existing failures: generated common configuration completeness/freshness and two assumptions that every discovered device driver defaults on. A temporary view using the pre-change configuration tool and excluding the new haptic driver reproduces the same four failures. These are not counted as passing; unrelated common defaults were not regenerated to hide them.

## Phone acceptance (observer stage passed; active service pending)

Use only a separately confirmed cold boot and RAM-only loader. Do not flash boot slots, userdata, calibration or firmware. Do not substitute the normal logdump-writing loader. The generic RAM-only policy permits haptic arguments but rejects storage/remoteproc arguments; the Wi-Fi-specific strict profile is a different policy and must not be assumed compatible. Do not pass the entire defconfig argument line blindly: keep UFS, modem and Wi-Fi off for this test.

1. Confirm charge >=20%, chip temperature <95 C, and use thermal/battery guards. Run **observer-only `haptic=1` first**, with a finite loader return timeout. Verify PMIC identity, APID/EE0 ownership, haptics type/subtype, fault status and inherited settings. No motor activity should occur.
2. Only after reviewing that evidence, cold boot a new session using the same kernel with **one** `haptic=5` argument. First verify the ready log and no startup vibration. The separate test root waits 60 seconds, then requests system feedback 1519/1520/1521 and a CoreHaptics pattern via the existing `sound_test`.
3. Record both the kernel `play=` logs and the person's observed vibration. Check short feedback, silence, limited long feedback and rest; verify confirmed PLAY/EN off on loader return. Stop immediately on abnormal heating, noise, sustained vibration or `OFF UNCONFIRMED`.
4. Only after basic hardware acceptance tune voltage/envelopes and revisit the deliberately restrictive inter-tap rest. Normal UI feedback, rapid double taps, automatic resonance tracking, calibration and long-duration validation remain open.

The packaged root changes only `/lib/HakiosAudio.driver/HakiosAudio` and `/etc/rc.jobs`; it keeps the baseline services and all other files. The existing root/system and active kernel are not overwritten. The root's API test requests do not prove physical success when the kernel is in survey mode or running in QEMU.

## Validation record (2026-11-10)

- Backend host harness: **82 checks pass** under ASan/UBSan, including a writer advancing the input timestamp immediately before the service thread acquires the input mutex. The service now samples time under that mutex, so unsigned timestamp subtraction cannot discard this concurrent event.
- HAL and configuration-specific tests pass. Driver/boot-argument/device repository checks pass; the device-repository regression passes on WSL. The Windows run was interrupted by `PermissionError` while its test fixture tried to delete a read-only Git object; no production files were deleted.
- The final kernel and HAL build is in WSL `~/hakios-haptic.ARPVpF`. Kernel link succeeds; the raw XNU build exits 2 on its existing kext symbol-set checks, and the project's build judge accepts the new kernel. HAL compiles and links with `-Wall -Wextra -Werror`.
- The 360-second full-Darwin QEMU run in `~/hakios-haptic.1gcIi6/qemu-final.log` used the preceding kernel and the **same HAL executable**. System feedback reaches the HAL's Actuator sink. The backend correctly logs `fajita identity mismatch; no access`, and no device node is made. No panic was found and the host exits 0.
- **CoreHaptics is not passed:** `sound_test` reports capability support but engine creation returns **-4810**, `CHHapticErrorCodeServerInitFailed` in the iOS 16.5 SDK. This is a server-initialization failure, not evidence that a pattern played and not proven to be caused simply by QEMU lacking a motor. Further userland diagnosis and phone validation remain open. An earlier 180-second run ended before this API test; it is not counted as CoreHaptics coverage.
- The root rebuild verifies all **490 entries**, changing only the HAL executable and diagnostic jobs. Its SHA256 is `56311f228117d2f250fa1c7fc590541814f9f9d7a658e44525b9178f44c3e730`, from unchanged baseline `fa897a26889c0f26d3d376ecf44acb910af98280a4aa4b90117f6dd6daded75e`.
- Final kernel SHA256: `e26686dab7837cebc8aded32b873414a0224e49017512f556d86faa220aeb19c`. HAL SHA256: `c3b02ad54649e1c3ff9fa71e84587e6a2cbab7efaaf51fbec06efccae3314420`. The first exported `work/haptic-20261110` contains the preceding kernel; do not confuse it with the final concurrency-fixed kernel.
- Final artifacts are exported to **`work/haptic-20261110-r2/`**, with `SHA256SUMS`, source snapshot and logs. The exact final kernel boots full Darwin in a separate 70-second QEMU run, rejects hardware access as expected, shows launchd service startup and returns with host exit 0; no panic was found. This short run validates startup, not the later CoreHaptics test. `qemu-api-r1.log` preserves the earlier 360-second API failure separately. Stable kernel, `.config`, root and system hashes are unchanged after both build and final test.

