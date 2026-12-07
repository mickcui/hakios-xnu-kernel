# Fajita audio bring-up

2026-12-06: the ADSP845/TFA9894 path with `adsp8=217` drove the speaker in the [audio/haptic RAM session](../../work/opios-r5-audio-haptic/live-latest.raw). The user heard keyboard clicks. The installed r7 image contains the audio HAL, ADSP firmware and 53 ringtone files. Playback of a ringtone on r7 and microphone capture are still unverified. Device status is now `partial`. The November results below cover a separate isolated ADSP path. [Installed image audit](../../work/install-r7-audit-20261206/evidence.md)

Status, 2026-11-11: **Preflight passed; native ADSP lifecycle has not reached PAS initialization on the phone; no physical playback or capture.** The isolated native lifecycle implementation exists, but the latest r4 session returned `FA_BUSY` during XO acquisition. No codec/amplifier output or physical PCM sink has been validated. `device.conf` remains `audio missing`.

## Latest isolated native lifecycle result

`../work/adsp-lifecycle-20261111-r4/evidence.md` records one newly confirmed cold, 180-second RAM-only session, `logs/110616-run.log`. Kernel SHA256 `29e010251158c93bf056516b91fe65ad95d16c637d41b72849764a9805cdbc75`; 31 final/live log files archived. It returned normally with result-3 (`FA_BUSY`), phase9, events0xf400, resource mask0, no panic, maximum recorded chip40.1 C and SOC100%. INIT/AUTH/fresh_READY/STOP_ACK are all0. Zero PAS result fields are unexecuted defaults, not successful calls.

The failure occurred in XO acquisition after QMP-on, before native XO ownership or PAS initialization. The old diagnostics cannot distinguish a busy mutex, an inherited XO command, missing empty sleep/wake TCSs, or active TCS/IRQ ownership. No particular cause is proven. Cleanup released the tracked resources, but `clean=0` correctly records lifecycle failure.

A local diagnostic revision preserves the same acceptance/write policy while reporting the first XO refusal, register offset/raw value, or missing-slot indices. The actual-C ASan/UBSan provider suite passed1239 assertions, including all128 inherited XO command positions, zero-write refusal, cleanup retaining the first diagnostic, and one simulated failure matching the observed summary. This simulation is not evidence that the phone had that particular cause. The AArch64 non-host objects compiled. No inherited command was cleared and no unknown vote was adopted. Further physical tests require a fresh confirmed cold session, never reuse of this loader.

The implemented native path remains lifecycle-only: PAS1, bounded SMEM/QMP/XO/IRQ handling, real RAM MBN staging, fresh READY/STOP_ACK and cleanup/quarantine. GLINK/APR/Q6 components have host tests but are not linked into this lifecycle kernel; the native bridge, restricted SID1821 DMA, TFA9894 output and WCD9340/SLIMbus capture remain incomplete.

## Earlier preflight result

Hardware evidence: `logs/230617-run.log`, one 90-second RAM-only session, returned normally. The phone validated the MBN (13 segments, 26 MiB) and read all seven GPIOs; both completion messages were captured. No DSP activation or partition writes. The combined kernel SHA256 is `d8d9b82c36ac43d3877878bc67da98f094061d647fcd2aa57ebdc5e7475cc65b`; full evidence is `../work/three-preflight-20261110/evidence.md`. Highest logged chip temperature was 70.4 C and BQ274xx SOC100%; battguard nevertheless reported -1%, and GPU exit reported SMMU restoration FAIL. Those unresolved warnings prevent claiming full system acceptance. The implementation/host records below describe the earlier standalone build.

## Hardware evidence and corrected routing

Local evidence: `../work/audio-dt-evidence.py` and `audio-dt-evidence.json`, derived independently from both saved Nura device trees:

- `fajita.dtb` SHA256 `b387a7cb4801f58324dfbf886ee9eb6dd81acc3955974e5a380cb177e5714dfd` (7.1_rc1-r4).
- `fajita-running.dtb` SHA256 `198357ea48e4c394b26d6b500ddb8c0ba8447791956bdbf6ed88e682563be1ce` (6.14).

| Resource | Evidence |
|---|---|
| ADSP | `/remoteproc-adsp`, `qcom,sdm845-adsp-pas`; PAS 1 in the existing SDM845 remoteproc code; reserved `0x8c500000 + 0x01a00000` (**26 MiB**, ending exactly at WLAN MSA `0x8df00000`) |
| ADSP communication | remote PID 2, GLINK edge `lpass`, channel `apr_audio_svc`; APR domain 4; q6core=3, q6afe=4, q6asm=7, q6adm=8 |
| SLIMbus | NGD v2.1 `0x171c0000 + 0x2c000`, SPI 163 / INTID 195, BAM RX/TX 3/4, SMMU SID `0x1806` |
| WCD9340 | SLIM interface/device `reg=<0 0>/<1 0>`; these are enumeration addresses, **not assigned SLIMbus logical addresses**. Reset GPIO64, IRQ GPIO54, MCLK 9.6 MHz, five supplies reference fixed S4A 1.8 V |
| Speaker amplifier | **one TFA9894 DT node**, I2C4 `0x890000:0x34`, reset GPIO69. DT does not establish a pair of amplifiers |
| Speaker PCM | `/sound/speaker-dai-link`: q6afe DAI 22 (`0x16`) to TFA9894 DAI 0, q6adm routing; QUAT_MI2S GPIO58–61. The speaker path is **not a serial WCD9340 → TFA9894 chain** |
| Audio stream mapping | q6asm DAI IOMMU SID `0x1821`; not Redwood's `0x1801` |

GPIO register layout and tiles are from Linux v6.6 `drivers/pinctrl/qcom/pinctrl-sdm845.c`: north `0x03900000` (54, 58–61, 64), east `0x03500000` (69), CFG=`tile+pin*0x1000`, IO=CFG+4. Downloaded reference is kept separately under `../work/audio-linux-reference.WysDyK/`.

## Implemented scope

- `devices/fajita/drivers/audio/hakios.audio_sdm845.c`: opt-in, identity-checked preflight. Missing/zero `audio_probe` causes no thread, mapping, file read or hardware access.
- `audio_probe=1`: delayed, read-only CFG/IO snapshot of the seven pins above. No I2C transaction, pinmux change, regulator vote, PAS/SMC, SMMU/DMA or audio MMIO access.
- `audio_probe=2`: first parse single-file MBN from `/redwood/fw/adsp.mbn` (small RAM root) or, only if lookup fails, `/fw/adsp.mbn` (system root), then the same pin snapshot. Invalid/read-failed primary firmware does not fall back to another image. No raw partition fallback.
- `audio_after=0..120`: delay in seconds, default 20. Wrong platform, unsupported mode, invalid delay, mapping failure or all-ones GPIO data stops the preflight.
- `xnu/files/bsd/sys/hakios.adsp_image.h`: bounds-checked ELF32 LE Hexagon layout parser. Validates table/metadata/file ranges, memory and file overlap, hash overlap, and the exact 26 MiB carve-out. Does not modify output on failure. Supports the observed unrelocated MBN layout, not arbitrary relocated or split firmware.
- Common ADSP, speaker-probe/prepare, sound and mic entry points reject SDM845 before Redwood hardware paths. CPU identity or fajita framebuffer is sufficient to reject; **both** must match to allow the device preflight.
- Legacy SDM845 Wi-Fi-directory ADSP experiment: corrected 30 MiB to 26 MiB, bounded the MDT table before reading it, checked padded writes against the carve-out. This experiment is **not** enabled by the audio profile and is not the new MBN loader.
- `userland/build.sh`: carries `adsp.mbn` into the small root when `ADSP=1`, and into flashboot/system firmware directories when present. This only packages data; it is not a boot request.
- Reuses existing `HakiosAudio.driver` → `/dev/hakios-audio` → sink architecture. No replacement IOAudioEngine or HAL was introduced. PCM write/record success without a sink still does **not** demonstrate audible playback.

## Configuration and safe test boundary

The normal `fajita` profile leaves this driver disabled. The `fajita-audio` fragment enables only its preflight backend, keeps Redwood ADSP/SOUND/SPEAKER/MIC disabled, removes UFS/native-UFS and radio startup arguments, and includes the battery guard (`battery_stop=20`) and `thermal_stop=95`.

Host-side configuration, not a phone command:

```sh
python3 tools/hakios-config.py defconfig fajita fajita-audio --config /tmp/fajita-audio.config
python3 tools/hakios-config.py --config /tmp/fajita-audio.config check
python3 tools/hakios-config.py --config /tmp/fajita-audio.config args
```

Mode 1 is the default. Mode 2 needs the separate firmware-bearing RAM root. Preflight success messages explicitly say playback/capture are not implemented; MBN validation explicitly says signature not authenticated and DSP not loaded/started.

The default/display **RAM-only** policy accepts both generated preflight variants; tests also confirm that adding `ufs=2`, `mi8rp_step=8`, `wifi_station=1` or `var_store=1` is rejected. The Wi-Fi-specific loader has a separate strict allowlist and must not be assumed compatible. No loader policy was changed, and a normal loader with automatic logdump writes must not be substituted.

No test is authorized by these example settings alone. A physical test still requires a newly confirmed cold boot, unlocked bootloader, battery at least 20%, temperature below 95°C, a reviewed RAM-only loader and bounded session. Battery guard ignores unknown readings/attached charger, so it does not replace the pre-test check. Do not reuse a session that ran `mi8rp_hold`.

## Host evidence

- `tools/audio-sdm845-test.py`: **135 tests passed** using actual C driver/parser/helper/guard functions, clang `-Werror`, ASan/UBSan, and `mprotect(PROT_READ)` fake TLMM. Includes no-argument behavior, failures, file lookup order, malformed images, exact-boundary acceptance and one-byte WLAN overlap rejection.
- `tools/audio-config-test.py`: **45 checks passed**, including opt-in/default configuration, dependencies, three MBN packaging destinations and default RAM-only policy.
- Driver-map, device-repository, boot-argument catalogue checks and boot-argument regression passed; shell syntax of the packaging script passed.
- General `hakios-config-test.py` reports **four failures**, not a clean pass: common listing coverage/snapshot and assumptions that all device-local default-off drivers are enabled. `../work/audio-config-baseline.py` reproduces the same four failures without this audio change. New audio configuration is covered by its separate tests.
- Both the guarded Redwood build and the preflight build compiled and linked in WSL. Raw XNU build exit is 2 due to existing kext symbol-set checks; the project's build-log judge confirms a linked kernel and no other build failures. This is not an unqualified full-build success.

Local `fw-audio/adsp.mbn`: 11,128,744 bytes, SHA256 `d7be2977263061155b2694a140548783f7cd40108cc72b7816a3ef41b95dc923`; 13 loadable segments spanning `0x01a00000`, metadata 532 + 6920 bytes. The hash segment's described address is outside the load carve-out; it is **metadata**, never a loadable segment. This is structural validation only, not cryptographic authentication.

Independent RAM root: `../work/audio-preflight-20261110/root-audio-preflight.apfs`, SHA256 `31a7bae0fcf0269e2a82a4b205ea0349833451abea17bf8d96c0cb23ab9df915`. Complete APFS census verified: only `/fw/adsp.mbn` added and `/etc/rc.jobs` replaced with a no-jobs comment (no automatic tone, network or vibration). Original HAL and all other entries unchanged. Proprietary firmware remains local and must not be committed or published.

Final kernel: `../work/audio-preflight-20261110/hakios-kernel-audio`, SHA256 `95d9642fdb6bb00e99f4d5e8d88040de08a2bce5342812929752dc29d27b69f1`. WSL build directory: `~/hakios-audio-preflight.auBufM`. The export includes build/test logs, configuration/arguments, source snapshots and SHA256 manifests; source hashes match the compiled inputs. All three audio entry/helper symbols are present. Stable Windows and WSL images were preserved.

QEMU open-kernel smoke test of this final kernel reached `Hello from user space on Darwin!` and rejected `audio_probe=2` with `fajita platform identity mismatch; stopped`, then returned to the loader. The hello program's exit caused the expected `initproc failed to start` panic; this was **not** a panic-free full Darwin/audio test. No fake snapshot or firmware-success message was emitted. Log: `../work/audio-preflight-20261110/qemu-open.log`.

## Still missing before sound is usable

1. Verified ADSP lifecycle: prerequisites/QMP/clock/rail ownership, MBN staging and PAS authentication, ready/stop/cleanup, cold-session discipline.
2. Extend the existing SDM845 GLINK transport beyond its current IPCRTR dispatch to APR and the audio protection-domain services. A service declaration is not a working APR channel.
3. Implement and verify q6core/AFE/ADM/ASM streaming and SID `0x1821` buffer mapping, shutdown and DMA quiescence.
4. TFA9894 control, device-specific firmware/profile/calibration and speaker protection; QUAT_MI2S stream with amplifier held off before low-amplitude playback. Do not reuse AW88261 ACF/guard constants as TFA protection.
5. SLIMbus NGD/BAM and WCD9340 for the separate codec/microphone routes, then capture.
6. Physical low-level output, HAL/system sound, volume/mute, recording and sustained operation. Neither host tests nor QEMU can establish these.
