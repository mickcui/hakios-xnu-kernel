<!-- Made by tools/docs-gen.py from drivers/*/conf and the SoC and device repositories' drivers. Do not edit: change that, then run tools/docs-gen.py. -->


# Drivers

Every driver the kernel can be built with. `CONFIG_HAKIOS_<NAME>=y` in a defconfig builds it in; [Drivers in the configuration](../drivers-config.md) says how, and [Writing a driver](../porting/drivers.md) how to add one.

## Always built

| File | What |
|---|---|
| `hakios.audio.c` | /dev/hakios-audio, the sound Darwin plays, to whatever plays it; and where the camera, flashlight, motor and speaker drivers are started from |
| `hakios.version.c` | kern.hakios.version, and the version in the boot log |
| `hakios.platform.c` | what the drivers share (the locks of the PMIC arbiter, the always-on processor, RPMh and the SMMU), and kern.hakios.drivers, the list of the drivers built in |
| `hakios.health.c` | hardware-free coherent health snapshots and fail-closed camera start admission |
| `hakios.stubs.c` | what the rest of the kernel calls in a driver that is left out: nothing, and "not there" |
| `hakios.stubs.cpp` | the same, for the calls that are C++ (the display asking whether the GPU is done with a surface) (with XNU's `iokitcpp`) |
| `hakios.input.c` | /dev/hakios-touch, the queue of touches and buttons, and where the phone's drivers are started from |
| `hakios.net.c` | en0, an interface that is Ethernet to the rest of the kernel, for whatever link carries its frames |
| `hakios.image.c` | a file of one of the RAM disks by path, for the drivers that load firmware before there is a root |
| `hakios.sparse.c` | /dev/rsp0, a block device over an image that holds only some of its blocks (apfs_sparse=) |
| `hakios.apfs_check.c` | a walk of the APFS volume on /dev/rvblk0 through VFS, to compare with tools/apfs/apfs.py (with XNU's `apfs`) |

## audio

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_ADSP`**<br>the audio DSP started and linked (adsp=1, adsp_step=N); the battery's state comes through it too. Needs the DSP's firmware from the phone (fw-audio/) | `hakios.adsp.c` |  | `adsp=`, `adsp_again=`, `adsp_apr_wait=`, `adsp_keep=`, `adsp_listen=`, `adsp_new=`, `adsp_pause=`, `adsp_return=` and 3 more |  |  | built | |
| **`HAKIOS_ADSP845`**<br>OnePlus 6T SDM845 ADSP + APR/AFE/ADM/ASM + QUAT_MI2S TFA9894 speaker (-20 dBFS cap) + WCD9340/SLIMbus mic (adsp8=N) | `hakios.adsp845.c` |  | `adsp8=`, `adsp8_again=`, `adsp8_apr=`, `adsp8_bb=`, `adsp8_cx=`, `adsp8_keep=`, `adsp8_listen=`, `adsp8_mic=` and 4 more |  |  |  | |
| **`HAKIOS_SPEAKER`**<br>the two speaker amplifiers on I2C, and their watch of temperature and battery | `hakios.speaker.c` |  | `speaker_probe=` |  |  | built | |
| **`HAKIOS_SOUND`**<br>the speakers playing (sound=N): what the DSP's services are told, the feeder, and the speakers' guard that limits what the amplifiers get | `hakios.sound.c`<br>`hakios.guard.c` | `HAKIOS_ADSP`, `HAKIOS_SPEAKER` | `sound=`, `sound_below=`, `sound_gain=`, `sound_guard_as=`, `sound_pause=`, `sound_secs=` |  |  | built | |
| **`HAKIOS_MIC`**<br>the microphones, through the audio DSP (mic=N) | `hakios.mic.c` | `HAKIOS_ADSP`, `HAKIOS_SOUND` | `mic=`, `mic_adc=`, `mic_input=`, `mic_main=`, `mic_secs=`, `mic_tap=`, `mic_test=` |  |  | built | |
| **`HAKIOS_VIRTIO_SOUND`**<br>QEMU's virtio sound device as the player of /dev/hakios-audio (virtio_sound=1). QEMU only | `hakios.virtio_sound.c` |  | `virtio_sound=` | built | built | built | |

## bluetooth

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_BT`**<br>the Bluetooth half of the WCN6750: step one, a read-only look at its three pins (bt=1) | `hakios.bt.c` |  | `bt=`, `bt_again=` |  |  | built | |
| **`HAKIOS_BT3990`**<br>OnePlus 6T WCN3990 Bluetooth on UART6 + Skywalk/HCI bridge for bluetoothd (bt=N) | `hakios.bt3990.c`<br>`hakios.bthci.c`<br>`hakios.btsk.c`<br>`hakios.bluetooth.cpp` |  | `bt=`, `bt_after=`, `bt_allcmds=`, `bt_baud=`, `bt_extadv=`, `bt_mac=`, `bt_said=`, `wifi_mac=` |  |  |  | |

## camera

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_CAMERA`**<br>the cameras (cam=N): the sensors on the CCI bus and the ISP's interface. The sensors, their tables (fw-camera/) and the pins are the POCO X5 Pro's | `hakios.camera.c` |  | `cam_after=`, `cam_fake=`, `cam_fake_fps=`, `cam_frames=`, `cam_gain=`, `cam_keep_mb=`, `cam_mode=`, `cam_pattern=` and 4 more |  |  | built | |
| **`HAKIOS_CAMERA845`**<br>OnePlus 6T cameras (cam=N): IMX519 (AF SA3103/LC898217XC + OIS BU24218) and front IMX371 | `hakios.camera845.c` |  | `cam_after=`, `cam_eeprom=`, `cam_fake=`, `cam_fake_fps=`, `cam_frames=`, `cam_full=`, `cam_gain=`, `cam_keep_mb=` and 7 more |  |  |  | |
| **`HAKIOS_TORCH`**<br>the flashlight: the flash LED module of the PM8350C (torch=1); it stays off while the battery is too warm | `hakios.torch.c` |  | `torch_max_s=`, `torch_secs=` |  |  | built | |
| **`HAKIOS_TORCH8998`**<br>OnePlus 6T PMI8998 flash LED (torch=1..3, 100 mA, 30 s limit) | `hakios.torch8998.c` |  | `torch_max_s=`, `torch_secs=` |  |  |  | |

## core

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_SOCINFO`**<br>the chip's identity from the firmware's shared memory: kern.hakios.soc_* (socinfo=1). Any Qualcomm SoC that keeps SMEM item 137; where the shared memory is comes from soc_smem= | `hakios.socinfo.c` |  | `soc_smem=`, `soc_smem_size=`, `socinfo=` | built |  | built | |

## gpu

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_ADRENO`**<br>the Adreno 642L of the SC7280 woken step by step (adreno=N), and HakiosGPU, the IOKit service Mesa, Metal and the window server draw through (gpu=1, adreno_keep=1; docs/reference/metal.md). Needs the GPU's firmware from the phone (fw-gpu/) | `hakios.adreno.c`<br>`hakios.gpu.cpp` |  | `adreno=`, `adreno_blind=`, `adreno_dirty=`, `adreno_fine=`, `adreno_keep=`, `adreno_only=`, `adreno_pause=`, `adreno_return=` and 17 more | built |  | built | |
| **`HAKIOS_DSIBL`**<br>OnePlus 6T DSI0 command-mode OLED backlight (dsibl=1, Settings + Control Center) | `hakios.dsibl.c` |  | `dsibl_test=` |  |  |  | |

## haptic

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_HAPTIC`**<br>haptic lifecycle and AW86927 LRA (haptic=N), or the selected device backend; fw-haptic/ waveforms are needed only by AW86927, not PMI8998 | `hakios.haptic.c` |  | `haptic=`, `haptic_effect=` |  |  | built | |
| **`HAKIOS_HAPTIC8998`**<br>PMI8998 vibration motor for OnePlus 6T (fajita, haptic=1..5, /dev/hakios-haptic) | `hakios.haptic8998.c` |  | `haptic=`, `haptic_ms=`, `haptic_strength=` |  |  |  | |

## input

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_VIRTIO_INPUT`**<br>QEMU's virtio tablet and keyboard as the touch screen and the buttons (virtio_input=1). QEMU only | `hakios.virtio_input.c` |  | `virtio_input=` | built | built | built | |
| **`HAKIOS_GOODIX`**<br>the touch screen: a Goodix GT9916 ("Berlin-D") or a FocalTech FT3680 on SPI (touchscreen=1). The bus, pins and supplies are the POCO X5 Pro's; another phone with one of these controllers changes those | `hakios.goodix.c` |  | `touch_flip=`, `touch_poll_us=`, `touch_rate=`, `touch_spi_hz=`, `touchscreen=` | built |  | built | |
| **`HAKIOS_RMI4`**<br>OnePlus 6T Synaptics RMI4 touch over I2C12 with USB charger anti-noise bit (rmi4=1) | `hakios.rmi4.c` |  | `rmi4=`, `rmi4_charger=`, `rmi4_hz=`, `rmi4_khz=`, `rmi4_peek=`, `rmi4_steps=`, `rmi4_x=`, `rmi4_y=` and 2 more |  |  |  | |
| **`HAKIOS_BUTTONS`**<br>the power and volume keys, read from the PMIC through the SPMI arbiter (buttons=1) | `hakios.buttons.c` |  | `buttons=`, `buttons_steps=`, `press_power=`, `press_power_ms=`, `touchscreen=` | built |  | built | |
| **`HAKIOS_HIDRESOURCE`**<br>IOHIDResource for BLE keyboards/mice (bluetoothd + /dev/hakios-hid) | `hakios.hidres.c`<br>`hakios.hidresource.cpp` |  | `hid_resource=` |  |  |  | |

## modem

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_QMI`**<br>QMI messages over the IPC router: how the Wi-Fi firmware's service and the modem's are spoken to | `hakios.qmi.c` |  |  | built |  | built | |
| **`HAKIOS_MODEM`**<br>the modem (modem=1): started, its file systems served from the flash, the IPA's data path as en1, the SIM and the network registration. Research; needs fw-modem/ from the phone | `hakios.mpss.c`<br>`hakios.cell.c`<br>`hakios.nas.c`<br>`hakios.ipa.c` | `HAKIOS_QMI`, `HAKIOS_UFS` | `modem=`, `modem_again=`, `modem_apn=`, `modem_buffer=`, `modem_data_nobind=`, `modem_data_off=`, `modem_data_wait=`, `modem_dpm_off=` and 45 more |  |  | built | |

## net

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_VIRTIO_NET`**<br>QEMU's virtio network device as the link behind en0 (virtio_net=1). QEMU only | `hakios.virtio_net.c` |  | `virtio_net=` | built | built | built | |

## power

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_BATTERY`**<br>the battery: kern.hakios.battery_*, and HakiosBattery, the IOPMPowerSource Darwin reads the charge from (audio DSP, firmware cache, or a device-local fuel-gauge backend; no charging-policy changes) | `hakios.battery.c`<br>`hakios.battery.cpp` |  | `battery_bq=`, `battery_shared_pa=` | built |  | built | |
| **`HAKIOS_CPUFREQ`**<br>the clock of the cores the kernel runs on (cpufreq=1), and the memory bus's votes (ddr=) | `hakios.cpufreq.c` |  | `cpufreq=`, `cpuload=`, `ddr=`, `ddr_rest=`, `ddr_vote=`, `membench=` | built |  | built | |
| **`HAKIOS_THERMAL`**<br>the SoC's temperature sensors (thermal=1): kern.hakios.thermal_*, and the run handed back to the loader when the phone gets too hot (thermal_stop=) | `hakios.thermal.c` |  | `thermal=`, `thermal_log=`, `thermal_poll=`, `thermal_stop=`, `thermal_tm0=`, `thermal_tm1=` | built |  | built | |
| **`HAKIOS_THERMAL_SDM845`**<br>SDM845 13+8 channel TSENS layout selected at build time; thermal=1 and Kryo 385 identity required | `hakios.thermal_sdm845.c` | `HAKIOS_THERMAL` |  | built |  |  | |
| **`HAKIOS_PMIC`**<br>the blocks of the power-management chips the SPMI arbiter shows, and the PMIC's clock (pmic=1); read only | `hakios.pmic.c` |  | `pmic=`, `pmic_list=` | built |  | built | |
| **`HAKIOS_BATTGUARD`**<br>the run handed back to the loader before the battery is flat (battery_stop=<percent>) | `hakios.battguard.c` |  | `battery_stop=`, `battery_stop_poll=` |  |  | built | |
| **`HAKIOS_FG8998`**<br>OnePlus 6T PMI8998 fuel gauge and USB 1 A charger control with 45 C thermal cutoff (fg8998=0: off) | `hakios.fg8998.c` | `HAKIOS_BATTERY`, `HAKIOS_BUTTONS` | `fg8998=`, `fg_charge=`, `fg_charge_ma=`, `fg_charger_look=`, `fg_input_ma=` |  |  |  | |

## storage

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_UFS`**<br>the phone's UFS flash: a block device for each GPT partition (ufs=1, ufs=2), and the UFS host controller driven from the kernel (ufs_native=). THE ONLY CODE OF THE KERNEL THAT MAY WRITE TO THE PHONE (ufs_write=1, the partition `darwin` only): see tools/provenance.allow | `hakios.ufs.c`<br>`hakios.ufshc.c`<br>`hakios.ufs_write.c` |  | `ufs_bench=`, `ufs_check=`, `ufs_gpt_check=`, `ufs_native_bench=`, `ufs_native_buffer=`, `ufs_native_check=`, `ufs_native_hang=`, `ufs_native_leave=` and 5 more | built |  | built | |
| **`HAKIOS_VIRTIO_BLK`**<br>a disk image of the host as /dev/rvblk0 (virtio_blk=1). QEMU only | `hakios.virtio_blk.c` |  | `virtio_blk=` | built | built | built | |

## wifi

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_WIFI`**<br>Wi-Fi of the WCN6750 (wifi=1, wifi_step=N): the DSP that runs the radio's firmware, Linux's ath11k (its object, made by tools/mk-ath11k.sh, is linked in only with this), a station, and the Apple80211 surface Darwin's wifid talks to. Needs fw-wifi/ from the phone | `hakios.wifi.c`<br>`hakios.wlfw.c`<br>`hakios.lx.c`<br>`hakios.sta.c`<br>`hakios.apple80211.c`<br>`hakios.wlan.cpp` | `HAKIOS_QMI` | `wifi=`, `wifi_again=`, `wifi_ask=`, `wifi_cal=`, `wifi_dirty=`, `wifi_file=`, `wifi_fine=`, `wifi_keep=` and 16 more | built |  | built | |

## audio (devices/fajita)

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_AUDIO_SDM845`**<br>Fajita read-only audio pins and optional single-file ADSP firmware validation (audio_probe=1/2) | `hakios.audio_sdm845.c` |  |  |  |  |  | |
| **`HAKIOS_ADSP_SDM845`**<br>Isolated cold-RAM SDM845 PAS1 lifecycle (audio_adsp=1/2, audio_adsp_isolated=1); no PCM or amplifier activation | `hakios.adsp_lifecycle.c`<br>`hakios.adsp_sdm845.c`<br>`hakios.audio_adsp.c` |  | `audio_adsp=`, `audio_adsp_isolated=`, `audio_adsp_xo_skip=`, `audio_after=`, `audio_probe=`, `ddr=` |  |  |  | |

## bluetooth (devices/fajita)

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_BT_FAJITA`**<br>fajita WCN3990: bt=1 read-only UART pin snapshot; H4/QCA parser host-tested, native transport unavailable | `hakios.bt_fajita.c`<br>`hakios.bt_fajita_protocol.c` |  | `bt=`, `bt_again=` |  |  |  | |

## camera (devices/fajita)

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_CAMERA_SDM845`**<br>SDM845 camera clock and pin snapshot (cam=1); rejects power/capture modes | `hakios.camera_sdm845.c` | `HAKIOS_CAMERA` | `cam_after=`, `cam_fake=` |  |  |  | |
| **`HAKIOS_CAMERA_IMX371`**<br>Isolated IMX371 and SDM845 CAMSS RAW capture; explicit power/baseline authorization required, not phone-tested | `hakios.camera_imx371.c`<br>`hakios.camera_imx519.c`<br>`hakios.camera_imx371_capture.c`<br>`hakios.camera_imx371_xnu.c`<br>`hakios.camera_camss845.c`<br>`hakios.camera_imx371_hw.c` | `HAKIOS_CAMERA_SDM845` | `cam_after=`, `cam_baseline=`, `cam_fake=`, `cam_isolated=`, `cam_keep_mb=`, `cam_power=`, `cam_raw=`, `cam_sensor=` and 1 more |  |  |  | |

## haptic (devices/fajita)

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_HAPTIC_PMI8998`**<br>fajita PMI8998 LRA: haptic=1 observer survey, haptic=5 bounded PCM envelope; no firmware | `hakios.haptic_pmi8998.c` | `HAKIOS_HAPTIC` | `haptic=` |  |  |  | |

## input (devices/fajita)

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_SLIDER_FAJITA`**<br>fajita alert slider: slider=1 observes; slider_configure=1 additionally permits temporary pull disable with verified restore; no native ringer policy | `hakios.slider_fajita.c` |  | `slider=`, `slider_configure=`, `slider_seconds=` |  |  |  | |

## led (devices/fajita)

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_TORCH_PMI8998`**<br>fajita PMI8998: torch=1 observer, torch=2/3 opt-in <=100mA/2s software-bounded torch; flash unavailable | `hakios.fajita_torch.c` | `HAKIOS_TORCH`, `HAKIOS_BATTERY`, `HAKIOS_THERMAL` | `flash_fajita=` |  |  |  | |

## power (devices/fajita)

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_BQ27441`**<br>BQ274xx fuel gauge on fajita I2C10, gpio55/56, address 0x55 (battery=1 battery_bq=1) read-only measurements plus PMI8998 USB plug status; no charging control | `hakios.bq27441.c` | `HAKIOS_BATTERY` | `battery_bq=` | built |  |  | |
| **`HAKIOS_HEALTH_FAJITA`**<br>passive health snapshot logging for a bounded health-only RAM test (health_diag=1, loader_return_after=60) | `hakios.health_diag.c` | `HAKIOS_BQ27441`, `HAKIOS_THERMAL_SDM845` | `epoch=`, `health_diag=` |  |  |  | |

## wifi (devices/fajita)

| Driver | Files | Requires | Boot arguments | fajita | qemu | redwood | |
|---|---|---|---|---|---|---|
| **`HAKIOS_WCN3990`**<br>OnePlus 6T WCN3990 Wi-Fi and SDM845 remote processors (wcn3990=1) MPSS/MBA bringup, GLINK transport, WLFW service, ath10k SNOC | `hakios.wcn3990.c`<br>`hakios.sdm845_glink.c`<br>`hakios.sdm845_hostsvc.c`<br>`hakios.sdm845_wlfw.c`<br>`hakios.sdm845_wlfw_v01.c` | `HAKIOS_WIFI`, `HAKIOS_QMI` | `mi8rp_again=`, `mi8rp_back=`, `mi8rp_bdf=`, `mi8rp_hold=`, `mi8rp_lx=`, `mi8rp_lxirq=`, `mi8rp_mss=`, `mi8rp_pause=` and 11 more | built |  |  | |

The columns on the right are the devices' defconfigs: "built" means that defconfig builds the driver in.
