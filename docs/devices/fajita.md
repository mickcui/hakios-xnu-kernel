<!-- Made by tools/docs-gen.py from devices/fajita/device.conf. Do not edit: change that, then run tools/docs-gen.py. -->


# OnePlus 6T (`fajita`)

| | |
|---|---|
| Vendor | OnePlus |
| SoC | `sdm845` |
| Configuration | `make fajita_defconfig` |
| Maintainer | mick |
| Repository | [`devices/fajita/`](https://github.com/oosexgang/hakios-xnu-kernel/tree/main/devices/fajita) |
| Firmware | `devices/fajita/pull-firmware.sh` pulls it from your own phone |

## What works

| Part | State | |
|---|---|---|
| display | works | the panel (1080x2340 at 0x9d400000); SpringBoard renders with Adreno 630 hardware OpenGL ES (Mesa freedreno FD630) at 50 FPS (6-14 ms/frame) |
| touch | works | Synaptics S3706B RMI4 (F01/F12) on I2C12 (gpio49/50, 0x20), powered by RPMh ldoa28 (3.0 V) and gpio88 (1.8 V), reset gpio99, IRQ gpio125 (500/500 reports, 0 bad) |
| cpu | works | 7 of 8 cores running XNU (cpus=8 bootcpu=7); OSM cpufreq raises Silver to 1766 MHz and Gold to 2803 MHz, RPMh DDR vote active (28.7 GB/s write) |
| gpu | works | Adreno 630 (0x5000000, GMU 0x506a000, SMMU 0x5040000, GPUCC 0x5090000, Zap PAS 13 at 0x8c415000) woken to 710 MHz; 200/200 ring selftest and 1080x2340 CP screen paint verified, HakiosGPU active |
| buttons | works | PM8998 PON (slave 0 0x0800) and GPIO5/6 (0xc400/0xc500) watched through SPMI arbiter v5 (5 us/read, 0 failed) |
| storage | partly | ufs=2 read-only via U-Boot/loader verified: 6 units, 101 named partitions, primary/backup GPT CRC and repeat reads pass; HCI 2.10 (32 slots, 64-bit) observed, native takeover disabled |
| battery | partly | BQ274xx gauge at I2C10 0x55 verified: SOC, voltage, signed current, temperature, capacity; PMI8998 USB plug status and HakiosBattery/powerd/IOPS work; charge control and cable transitions unverified |
| thermal | works | 21 of 27 TSENS sensors read (0xc263000, 0xc265000); thermal_stop=105 C active |
| sensors | partly | socinfo (SoC 321 = SDM845 rev 2.1 at soc_smem=0x86000000) and PMIC arbiter v5 (243 peripherals, RTC at slave 0 0x6000) verified |

The state is what has been seen on this device, written down in `devices/fajita/device.conf`; a part the table does not name has not been looked at.
