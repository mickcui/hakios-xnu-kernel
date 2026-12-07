#!/usr/bin/env python3
"""Offline-only fajita diagnostic profile. Never builds an Image or accesses a device.
Run under WSL with python3 -I; outputs must be inside the dedicated profile directory.
"""
import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess

SOURCE = Path(os.environ.get('SMMU_LINUX_SOURCE', str(Path.home() / 'smmu-linux-source-20261113-npwzf5yj/downloads/linux')))
WORKSPACE = Path(__file__).resolve().parents[2]
PROFILE = WORKSPACE / 'work/smmu-ram-safe-20261114/profile'
BASE = WORKSPACE / 'work/smmu-diag-kernel-20261113/artifacts-r1'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')


def strings(data):
    return data.rstrip(b'\0').decode('ascii').split('\0')


def cells(data):
    assert len(data) % 4 == 0
    return list(struct.unpack('>' + 'I' * (len(data) // 4), data))


def parse_dtb(path):
    data = Path(path).read_bytes()
    magic, total, off, soff, _, version, _, _, ssize, tsize = struct.unpack_from('>10I', data)
    assert magic == 0xd00dfeed and version == 17 and total == len(data)
    assert off + tsize <= total and soff + ssize <= total
    names = data[soff:soff + ssize]
    end = off + tsize
    stack, nodes = [], {}
    while off < end:
        token, = struct.unpack_from('>I', data, off); off += 4
        if token == 1:
            z = data.index(0, off, end)
            name = data[off:z].decode('ascii'); off = (z + 4) & ~3
            stack.append(name)
            node = '/' + '/'.join(stack[1:]); assert node not in nodes
            nodes[node] = {}
        elif token == 2:
            stack.pop()
        elif token == 3:
            length, noff = struct.unpack_from('>2I', data, off); off += 8
            assert off + length <= end and noff < len(names)
            name = names[noff:names.index(0, noff)].decode('ascii')
            node = '/' + '/'.join(stack[1:]); assert name not in nodes[node]
            nodes[node][name] = data[off:off + length]; off = (off + length + 3) & ~3
        elif token == 4:
            pass
        elif token == 9:
            assert not stack
            return nodes
        else:
            raise ValueError('Unknown FDT token')
    raise ValueError('Missing FDT_END')


def available(nodes, path):
    while path:
        if strings(nodes[path].get('status', b'okay\0'))[0] not in ('ok', 'okay'):
            return False
        path = path.rsplit('/', 1)[0]
    return True


def references(nodes):
    """Decode typed DT provider references, not arbitrary matching integers.
    Pinctrl state and endpoint links are included. Special driver-private tuples
    not described here are also exposed by the conservative candidate scan.
    """
    handles = {}
    for path, props in nodes.items():
        if 'phandle' in props:
            handle, = cells(props['phandle']); assert handle not in handles
            handles[handle] = path
    rows = []
    typed = {'clocks': '#clock-cells', 'assigned-clocks': '#clock-cells',
             'assigned-clock-parents': '#clock-cells', 'resets': '#reset-cells',
             'power-domains': '#power-domain-cells', 'phys': '#phy-cells',
             'iommus': '#iommu-cells', 'dmas': '#dma-cells',
             'interconnects': '#interconnect-cells', 'io-channels': '#io-channel-cells',
             'interrupts-extended': '#interrupt-cells', 'pwms': '#pwm-cells',
             'sound-dai': '#sound-dai-cells', 'mboxes': '#mbox-cells',
             'thermal-sensors': '#thermal-sensor-cells', 'nvmem-cells': None}
    single = {'interrupt-parent', 'remote-endpoint', 'cpu', 'next-level-cache',
              'monitored-battery', 'panel', 'msi-parent', 'operating-points-v2'}
    for path, props in nodes.items():
        for prop, data in props.items():
            kind = typed.get(prop)
            is_typed = prop in typed
            if prop.endswith('-supply') or prop in single or re.fullmatch(r'pinctrl-\d+', prop) or prop in ('memory-region', 'cooling-device'):
                is_typed = True
                kind = '#cooling-cells' if prop == 'cooling-device' else None
            if prop == 'gpio' or prop == 'gpios' or prop.endswith('-gpios') or prop.endswith('-gpio'):
                is_typed = True; kind = '#gpio-cells'
            if not is_typed:
                continue
            values = cells(data); i = 0
            while i < len(values):
                h = values[i]; i += 1
                if not h:  # Optional empty assigned parent.
                    continue
                assert h in handles, (path, prop, h)
                provider = handles[h]
                count = cells(nodes[provider][kind])[0] if kind else 0
                assert i + count <= len(values), (path, prop)
                rows.append({'consumer': path, 'property': prop, 'provider': provider,
                             'args': values[i:i + count], 'consumer_available': available(nodes, path),
                             'provider_available': available(nodes, provider)})
                i += count
    return rows


def inventory(out):
    out.mkdir(parents=True, exist_ok=False)
    nodes = parse_dtb(BASE / 'sdm845-oneplus-fajita.dtb')
    write_json(out / 'nodes.json', {p: {'available': available(nodes, p),
               'properties': {k: v.hex() for k, v in props.items()}} for p, props in nodes.items()})
    write_json(out / 'references.json', references(nodes))
    lines = []
    for path, props in nodes.items():
        if 'compatible' in props or 'regulator-name' in props or 'dr_mode' in props:
            description = ' '.join(f'{key}={strings(props[key])}' for key in
                                   ('compatible', 'regulator-name', 'status', 'dr_mode') if key in props)
            lines.append(f'{available(nodes, path)} {path} {description}')
    (out / 'inventory.txt').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines))


CMDLINE = ('console=ttyMSM0,115200 rdinit=/init arm_smmu.sw_state=1 '
           'smmu_ram_diag=1 panic=0 clk_ignore_unused regulator_ignore_unused pd_ignore_unused')
RELEASE = '-sdm845-smmu-ram-20261114'
# Disable entire functional families, then opt back into the explicit dependencies.
DISABLE = '''MODULES BLOCK MTD SCSI ATA MMC NVME_CORE NVMEM_SYSFS
NET NETDEVICES WLAN WIRELESS BT NFC RFKILL WWAN REMOTEPROC RPMSG
MEDIA_SUPPORT I2C_QCOM_CCI SDM_CAMCC_845 SDM_GPUCC_845 SDM_DISPCC_845
SDM_VIDEOCC_845 SDM_LPASSCC_845 DRM FB FB_CORE BACKLIGHT_CLASS_DEVICE
SOUND SND SLIMBUS SOUNDWIRE INPUT HID USB_HID SERIO VT
LEDS_CLASS LEDS_CLASS_FLASH NEW_LEDS PWM IIO HWMON RTC_CLASS
USB USB_STORAGE USB_CONFIGFS USB_MASS_STORAGE USB_DWC3_HOST USB_DWC3_DUAL_ROLE
USB_DWC3_ULPI USB_DWC3_PCI USB_DWC3_HAPS USB_DWC3_OF_SIMPLE USB_DWC3_RTK
PHY_QCOM_QMP PHY_QCOM_QMP_COMBO PHY_QCOM_QMP_PCIE PHY_QCOM_QMP_UFS
PHY_QCOM_QMP_USB PHY_QCOM_EDP PHY_QCOM_USB_HS PHY_QCOM_USB_SNPS_FEMTO_V2
PCI PCIEPORTBUS ACPI EFI EFIVAR_FS EFI_VARS_PSTORE PSTORE
DEVMEM DEVPORT I2C_CHARDEV SPI SPI_SPIDEV UIO VFIO VFIO_PLATFORM
NVMEM_QCOM_SEC_QFPROM QCOM_RMTFS_MEM QCOM_Q6V5_COMMON QCOM_Q6V5_PAS QCOM_Q6V5_MSS
QCOM_SMP2P QCOM_SYSMON QCOM_APR QCOM_FASTRPC QCOM_IPA QCOM_DCC CORESIGHT
QCOM_GLINK_SMEM QCOM_GLINK_RPM QCOM_SMD QCOM_WDT QCOM_SPMI_TEMP_ALARM
RPMSG_QCOM_GLINK_RPM RPMSG_QCOM_GLINK_SMEM RPMSG_QCOM_GLINK RPMSG_QCOM_SMD RPMSG_VIRTIO
QCOM_WCNSS_CTRL QCOM_SMD_RPM MFD_QCOM_RPM REGULATOR_QCOM_SMD_RPM
QCOM_CLK_SMD_RPM INTERCONNECT_QCOM_SMD_RPM QCOM_RPMPD
WATCHDOG U_SERIAL_CONSOLE GPIO_CDEV GPIO_SYSFS
THERMAL_EMULATION
CPU_FREQ CPU_IDLE SUSPEND HIBERNATION PM_AUTOSLEEP PM_WAKELOCKS
BATTERY_BQ27XXX_DT_UPDATES_NVM BATTERY_BQ27XXX_PLATFORM
CHARGER_QCOM_SMB2 CHARGER_QCOM_SMBB REGULATOR_QCOM_LABIBB
ARM_SMMU_V3 ARM_SMMU_QCOM_DEBUG KEXEC KEXEC_FILE CRASH_DUMP
CMDLINE_FROM_BOOTLOADER LOCALVERSION_AUTO'''.split()
ENABLE = '''EXPERT ARM_SMMU ARM_SMMU_QCOM ARM_SMMU_SW_STATE
POWER_SUPPLY BATTERY_BQ27XXX BATTERY_BQ27XXX_I2C I2C I2C_QCOM_GENI
THERMAL QCOM_TSENS TTY SERIAL_QCOM_GENI SERIAL_QCOM_GENI_CONSOLE
USB_SUPPORT USB_GADGET USB_DWC3 USB_DWC3_GADGET USB_DWC3_QCOM USB_G_SERIAL
PHY_QCOM_QUSB2 NVMEM NVMEM_QCOM_QFPROM
DEVTMPFS DEVTMPFS_MOUNT PROC_FS SYSFS TMPFS DEBUG_FS BLK_DEV_INITRD
BINFMT_ELF RD_GZIP RD_ZSTD CMDLINE_FORCE'''.split()
CAMERA_ROOTS = ['/' + name for name in '''main-cam-vdig-regulator main-cam-vana-regulator
front-cam-vdig-regulator front-cam-vana-regulator sub-cam-vana-regulator
sub-cam-vdig-regulator sub-cam-vaf-supply main-cam-ois-regulator main-cam-vaf-regulator'''.split()]
SOC = '/soc@0/'
BQ = SOC + 'geniqup@ac0000/i2c@a88000/bq27441-battery@55'
USB0 = SOC + 'usb@a6f8800/usb@a600000'
CAMERA_RPMH = [SOC + 'rsc@179c0000/regulators-0/' + x for x in ('ldo21', 'lvs1')]
EXPLICIT_DISABLED = CAMERA_ROOTS + CAMERA_RPMH + [SOC + x for x in '''
camss@acb3000 cci@ac4a000 clock-controller@ad00000
ufshc@1d84000 phy@1d87000 mmc@8804000 pcie@1c00000 pcie@1c08000
phy@1c06000 phy@1c0a000 spi@88df000
usb@a8f8800 phy@88e3000 phy@88e8000 phy@88eb000
clock-controller@5090000 clock-controller@af00000 clock-controller@ab00000
clock-controller@17014000 gpu@5000000 gmu@506a000 iommu@5040000
video-codec@aa00000 display-subsystem@ae00000 slim-ngd@171c0000
wifi@18800000 ipa@1e40000 remoteproc@4080000 remoteproc@5c00000
geniqup@8c0000 geniqup@ac0000/i2c@a90000
dma@10a2000 dma-controller@1dc4000 dma-controller@17184000
spmi@c440000/pmic@0/pon@800/pwrkey
spmi@c440000/pmic@0/adc@3100 spmi@c440000/pmic@0/rtc@6000
spmi@c440000/pmic@0/temp-alarm@2400
spmi@c440000/pmic@2/charger@1000 spmi@c440000/pmic@2/adc@4500
spmi@c440000/pmic@3/labibb spmi@c440000/pmic@3/led-controller@d300
spmi@c440000/pmic@3/haptics@c000
rsc@179c0000/regulators-0/ldo14 rsc@179c0000/regulators-0/ldo20
rsc@179c0000/regulators-0/ldo28 rsc@179c0000/regulators-0/ldo5
rsc@179c0000/regulators-0/ldo7 rsc@179c0000/regulators-0/ldo17
rsc@179c0000/regulators-0/ldo23 rsc@179c0000/regulators-0/ldo25
'''.split()] + ['/' + x for x in '''remoteproc-adsp remoteproc-cdsp
smp2p-cdsp smp2p-lpass smp2p-mpss smp2p-slpi sound alert-slider gpio-hall-sensor
gpio-keys ts-1p8-regulator panel-vci-3v3-regulator panel-vddi-poc-regulator
chosen/framebuffer@9d400000 thermal-zones/pm8998-thermal'''.split()]


def config_values(text):
    result = {}
    for line in text.splitlines():
        if line.startswith('CONFIG_'):
            k, v = line.split('=', 1); result[k[7:]] = v
        elif line.startswith('# CONFIG_') and line.endswith(' is not set'):
            result[line[9:-11]] = 'n'
    return result


def validate_config(values):
    for key in ('MODULES', 'BLOCK', 'MTD', 'SCSI', 'MMC', 'NET', 'WLAN', 'BT', 'USB',
                'USB_CONFIGFS', 'USB_MASS_STORAGE', 'USB_F_MASS_STORAGE', 'MEDIA_SUPPORT',
                'INPUT', 'DRM', 'SOUND', 'REMOTEPROC', 'PSTORE', 'EFI', 'EFIVAR_FS',
                'NVMEM_SYSFS', 'DEVMEM', 'DEVPORT', 'BATTERY_BQ27XXX_DT_UPDATES_NVM',
                'QCOM_WDT', 'WATCHDOG', 'I2C_QCOM_CCI', 'SDM_CAMCC_845', 'U_SERIAL_CONSOLE', 'RPMSG'):
        assert values.get(key, 'n') == 'n', key
    for key in ENABLE + ['SDM_GCC_845', 'REGULATOR_QCOM_RPMH', 'QCOM_RPMH', 'QCOM_RPMHPD',
                         'INTERCONNECT_QCOM_SDM845', 'QCOM_GENI_SE', 'PINCTRL_SDM845',
                         'USB_F_ACM', 'USB_U_SERIAL', 'USB_LIBCOMPOSITE', 'CONFIGFS_FS']:
        assert values.get(key) == 'y', key
    assert not any(v == 'm' for v in values.values())
    assert values['CMDLINE'] == json.dumps(CMDLINE) and values['CMDLINE_FORCE'] == 'y'
    assert values['LOCALVERSION'] == json.dumps(RELEASE)
    assert values['INITRAMFS_SOURCE'] == '\"\"' and values['EXTRA_FIRMWARE'] == '\"\"'


def validate_tree(original, derived):
    assert original.keys() == derived.keys(), 'No added/deleted nodes allowed'
    for path in original:
        a, b = original[path], derived[path]
        allowed = {'status'}
        if path == BQ:
            allowed.add('monitored-battery')
        if path == USB0:
            allowed.add('dr_mode')
        if path == USB0 + '/ports/port@1/endpoint':
            allowed.add('remote-endpoint')
        assert {k: v for k, v in a.items() if k not in allowed} == {k: v for k, v in b.items() if k not in allowed}, path
        if a.get('status') != b.get('status'):
            assert b.get('status') == b'disabled\0', path
        if path.startswith('/reserved-memory') or path.startswith('/memory'):
            assert a == b, 'Memory layout/attributes must be identical'
    for path in CAMERA_ROOTS + CAMERA_RPMH + [SOC + 'camss@acb3000', SOC + 'cci@ac4a000', SOC + 'clock-controller@ad00000',
                 SOC + 'ufshc@1d84000', SOC + 'phy@1d87000', SOC + 'usb@a8f8800']:
        assert not available(derived, path), path
    for path in [BQ, USB0, SOC + 'iommu@15000000', SOC + 'clock-controller@100000',
                 SOC + 'rsc@179c0000/regulators-0/ldo1', SOC + 'rsc@179c0000/regulators-0/smps3',
                 SOC + 'rsc@179c0000/regulators-1/bob']:
        assert available(derived, path), path
    assert derived[USB0]['dr_mode'] == b'peripheral\0'
    assert 'monitored-battery' not in derived[BQ]
    # CPU/TSENS thermal trip values and USB/GPIO/regulator numeric values are immutable.


def blocking_findings():
    return [
        {'id': 'GCC_CAMERA_AHB_CRITICAL', 'source': 'drivers/clk/qcom/gcc-sdm845.c', 'line': 1248,
         'reason': 'gcc_camera_ahb_clk is CLK_IS_CRITICAL (line 1258), enable_reg 0xb008 bit 0. Shared GCC registration invokes clk_core_prepare/enable in drivers/clk/clk.c:4053-4066, even with CAMCC/CCI/CAMSS disabled. clk_ignore_unused only skips late cleanup, not this path.'},
        {'id': 'GCC_CAMERA_XO_CRITICAL', 'source': 'drivers/clk/qcom/gcc-sdm845.c', 'line': 1277,
         'reason': 'gcc_camera_xo_clk is CLK_IS_CRITICAL (line 1285), enable_reg 0xb02c bit 0. Same mandatory initialization as AHB; must not disable shared GCC or merely remove flags without a separate driver-level safety review.'},
        {'id': 'GCC_MMSS_GPU_EARLY_WRITE', 'source': 'drivers/clk/qcom/gcc-sdm845.c', 'line': 3989,
         'reason': 'core_initcall probe unconditionally writes regmap_update_bits at 0x09ffc and 0x71028 with mask/value 0x3 (lines 3999-4001), disabling GPLL0 active input to MMSS/GPU. The three ignore_unused options do not intercept probe.'},
        {'id': 'GCC_GDSC_REGISTRATION_SIDE_EFFECTS', 'source': 'drivers/clk/qcom/gdsc.c', 'line': 403,
         'reason': 'qcom_cc_really_probe registers GCC GDSCs (common.c:314-321); gdsc_init writes GDSCR control/wait fields (427) and may change retention/collapse behavior. GCC registers UFS/USB and MMNOC TBU domains even if leaf DT nodes are disabled. No independent proof of Camera resource noninterference.'},
        {'id': 'SHARED_RPMH_REGULATOR_INITIALIZATION', 'source': 'drivers/regulator/core.c', 'line': 1429,
         'reason': 'Shared RPMh rails remain necessary for USB/SoC; machine constraints and initial_mode can cause writes (1460-1466). regulator_ignore_unused only bypasses late unused disabling, after pending supply resolution. LDO1/SMPS3/BOB cannot be claimed untouched.'},
        {'id': 'HEALTH_I2C_FIRMWARE_MODE_UNVERIFIED', 'source': 'drivers/i2c/busses/i2c-qcom-geni.c', 'line': 879,
         'reason': 'Retained battery bus has pre-existing dmas references to disabled GPI provider. If firmware sets FIFO_IF_DISABLE, setup_gpi_dma fails/defer; FIFO/SE-DMA path is selected only at runtime. BQ probe and fail-closed health data need real validation.'},
        {'id': 'USB_TRANSPORT_UNVERIFIED', 'source': 'drivers/usb/gadget/legacy/serial.c', 'line': 89,
         'reason': 'ACM defaults are source-confirmed but USB0 DWC3/QUSB2 enumeration, ttyGS0 output and host receipt have not been tested on this phone. The protocol is bidirectional; output-only is a PID1 policy, not a USB hardware property.'}
    ]


def build_profile(out):
    out.mkdir(parents=True, exist_ok=False)
    logs = out / 'logs'; logs.mkdir()
    state = {'state': 'preparing', 'commands': [], 'phone_operations': 0,
             'kernel_built': False, 'hardware_authorized': False}
    shutil.copyfile(__file__, out / 'tool.frozen.py')
    def save():
        write_json(out / 'result.json', state)
    def command(label, argv):
        log = logs / (label + '.log')
        row = {'label': label, 'argv': [str(x) for x in argv], 'cwd': str(out), 'log': str(log)}
        state['commands'].append(row); save()
        with log.open('wb') as output:
            proc = subprocess.run(row['argv'], cwd=out, stdout=output, stderr=subprocess.STDOUT,
                                  env={**os.environ, 'LC_ALL': 'C'}, timeout=300)
        row['exit'] = proc.returncode; row['sha256'] = sha(log); save()
        if proc.returncode:
            raise RuntimeError(f'{label}: exit {proc.returncode}; see {log}')
        return log.read_text()
    try:
        reference = json.loads((WORKSPACE / 'work/smmu-sw-state-a-20261113/target-build/result.json').read_text())
        expected = reference['patched_sources_after']
        assert len(expected) == 7
        for rel, digest in expected.items():
            assert sha(SOURCE / rel) == digest, rel
        state['seven_patched_sources_before'] = expected
        head = command('source-head', ['git', '-C', SOURCE, 'rev-parse', 'HEAD']).strip()
        assert head == reference['head']
        state['source_head'] = head
        command('source-status-before', ['git', '-C', SOURCE, 'status', '--porcelain=v1'])
        for repo, path in [('main', WORKSPACE / 'hakios-xnu-kernel'),
                           ('device', WORKSPACE / 'hakios-xnu-kernel/devices/fajita')]:
            command(repo + '-status-before', ['git', '-C', path, 'status', '--short'])
        manifest = json.loads((BASE / 'manifest.json').read_text())
        for filename in ('diagnostic.config', 'sdm845-oneplus-fajita.dtb', 'Image', 'Image.gz'):
            expected_hash = manifest['config_sha256'] if filename == 'diagnostic.config' else manifest['artifacts'][filename]['sha256']
            assert sha(BASE / filename) == expected_hash
        inputs = {str(BASE / n): sha(BASE / n) for n in ('diagnostic.config', 'sdm845-oneplus-fajita.dtb', 'Image', 'Image.gz')}
        state['input_hashes'] = inputs
        source_files = ['scripts/config', 'scripts/kconfig/Makefile', 'arch/arm64/Kconfig',
                        'drivers/of/fdt.c', 'drivers/usb/gadget/legacy/serial.c',
                        'drivers/usb/gadget/legacy/Kconfig', 'drivers/usb/gadget/Kconfig',
                        'drivers/clk/clk.c', 'drivers/clk/qcom/gcc-sdm845.c',
                        'drivers/clk/qcom/common.c', 'drivers/clk/qcom/gdsc.c',
                        'block/Kconfig', 'drivers/i2c/busses/i2c-qcom-geni.c',
                        'include/dt-bindings/clock/qcom,gcc-sdm845.h',
                        'drivers/regulator/core.c', 'drivers/regulator/qcom-rpmh-regulator.c',
                        'drivers/pmdomain/core.c', 'drivers/power/supply/bq27xxx_battery.c',
                        'drivers/power/supply/bq27xxx_battery_i2c.c', 'drivers/power/supply/power_supply_core.c',
                        'arch/arm64/boot/dts/qcom/sdm845-oneplus-fajita.dts',
                        'arch/arm64/boot/dts/qcom/sdm845-oneplus-common.dtsi']
        # Only public code snapshots; no credentials, firmware or device logs.
        evidence = out / 'source-evidence'; evidence.mkdir()
        for rel in source_files:
            dest = evidence / rel; dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SOURCE / rel, dest)
        state['source_evidence_sha256'] = {rel: sha(SOURCE / rel) for rel in source_files}
        original = (BASE / 'diagnostic.config').read_text()
        (out / 'input.config').write_text(original)
        original_values = config_values(original)
        # Crucial ordering: all old m -> explicit n BEFORE MODULES=n and Kconfig.
        module_keys = sorted(k for k, v in original_values.items() if v == 'm')
        stage = re.sub(r'^(CONFIG_\w+)=m$', r'# \1 is not set', original, flags=re.M)
        (out / 'all-original-modules-disabled.config').write_text(stage)
        write_json(out / 'original-modules-disabled.json', module_keys)
        kbuild = out / 'kconfig-out'; kbuild.mkdir()
        config = kbuild / '.config'; config.write_text(stage)
        disable = set(DISABLE)
        # No alternative host/gadget controller or serial console driver needed.
        for key in original_values:
            if key.startswith(('USB_', 'PHY_QCOM_')) and original_values[key] in ('y', 'm'):
                disable.add(key)
        disable -= set(ENABLE)
        argv = ['bash', SOURCE / 'scripts/config', '--file', config]
        for key in sorted(disable):
            argv += ['--disable', key]
        for key in ENABLE:
            argv += ['--enable', key]
        argv += ['--set-str', 'LOCALVERSION', RELEASE, '--set-str', 'CMDLINE', CMDLINE,
                 '--set-str', 'INITRAMFS_SOURCE', '', '--set-str', 'EXTRA_FIRMWARE', '']
        command('scripts-config', argv)
        shutil.copyfile(config, out / 'requested.config')
        write_json(out / 'policy.json', {'explicit_disable': sorted(disable), 'explicit_enable': ENABLE,
                                       'cmdline': CMDLINE, 'release': RELEASE})
        make = ['make', '-C', SOURCE, f'O={kbuild}', 'ARCH=arm64', 'LLVM=-21',
                'HOSTCC=clang-21', 'HOSTCXX=clang++-21', 'olddefconfig']
        command('olddefconfig', make)
        resolved = config.read_text(); values = config_values(resolved)
        shutil.copyfile(config, out / 'resolved.config')
        write_json(out / 'resolved-values.json', values)
        changes = {k: {'before': original_values.get(k, 'n'), 'after': values.get(k, 'n')}
                   for k in sorted(original_values.keys() | values.keys())
                   if original_values.get(k, 'n') != values.get(k, 'n')}
        write_json(out / 'config-changes.json', changes)
        (out / 'config.diff').write_text(''.join(difflib.unified_diff(original.splitlines(True), resolved.splitlines(True),
                                                                 fromfile='artifacts-r1/diagnostic.config', tofile='resolved.config')))
        promoted = sorted(k for k in module_keys if values.get(k) == 'y')
        state['original_m_promoted_y'] = promoted
        state['disable_requests_resolved_y'] = sorted(k for k in disable if values.get(k) == 'y')
        state['missing_requested_y'] = sorted(k for k in ENABLE if values.get(k) != 'y')
        assert not state['missing_requested_y'], state['missing_requested_y']
        validate_config(values)
        assert set(promoted) <= {'BATTERY_BQ27XXX', 'BATTERY_BQ27XXX_I2C'}, promoted
        # Idempotence is checked using the actual Kconfig parser, not a mock.
        command('olddefconfig-idempotence', make)
        assert config.read_text() == resolved
        dtb = out / 'sdm845-oneplus-fajita-ram-diag.dtb'
        shutil.copyfile(BASE / 'sdm845-oneplus-fajita.dtb', dtb)
        nodes = parse_dtb(dtb); before = references(nodes)
        disabled = set(EXPLICIT_DISABLED)
        # Explicit descendants too: protects consumers from nonstandard enumeration.
        for path, props in nodes.items():
            compat = strings(props.get('compatible', b'\0'))
            if any(c.startswith('arm,coresight-') for c in compat):
                disabled.add(path)
            if any(path.startswith(root + '/') for root in EXPLICIT_DISABLED):
                disabled.add(path)
        assert all(p in nodes for p in disabled), disabled - nodes.keys()
        # Never disable a shared provider that retains an active typed consumer.
        projected = {p: dict(props) for p, props in nodes.items()}
        for path in disabled:
            projected[path]['status'] = b'disabled\0'
        # Superspeed endpoint link is not used by the retained USB2-only PHY.
        usb3_ep = USB0 + '/ports/port@1/endpoint'
        projected[usb3_ep].pop('remote-endpoint')
        projected[BQ].pop('monitored-battery')
        projected[USB0]['dr_mode'] = b'peripheral\0'
        graph = references(projected)
        broken = [r for r in graph if r['consumer_available'] and not r['provider_available']]
        write_json(out / 'disabled-provider-active-references.json', broken)
        # A pre-existing GPU thermal cooling link is harmless without the driver;
        # record it instead of deleting thermal policy or changing trip values.
        baseline_broken = [r for r in before if r['consumer_available'] and not r['provider_available']]
        write_json(out / 'baseline-disabled-provider-references.json', baseline_broken)
        blocking = [r for r in broken if r not in baseline_broken and r['property'] != 'cooling-device']
        assert not blocking, blocking
        state['remaining_disabled_provider_references'] = broken
        state['health_i2c_gpi_firmware_mode_unverified'] = True
        changes_dt = []
        # fdtput accepts ONE property per invocation; remaining args are values.
        for index, path in enumerate(sorted(disabled)):
            command(f'dt-disable-{index:03d}', ['fdtput', '-t', 's', dtb, path, 'status', 'disabled'])
            changes_dt.append({'path': path, 'property': 'status', 'before': strings(nodes[path].get('status', b'\0')), 'after': 'disabled'})
        command('dt-usb-peripheral', ['fdtput', '-t', 's', dtb, USB0, 'dr_mode', 'peripheral'])
        for label, path, prop in [('dt-no-battery-settings', BQ, 'monitored-battery'),
                                  ('dt-no-unused-usb3-link', usb3_ep, 'remote-endpoint')]:
            command(label, ['fdtput', '-d', dtb, path, prop])
            changes_dt.append({'path': path, 'property': prop, 'before_hex': nodes[path][prop].hex(), 'after': None})
        changes_dt.append({'path': USB0, 'property': 'dr_mode', 'after': 'peripheral', 'already_peripheral_in_input': True})
        derived = parse_dtb(dtb)
        assert derived == projected, 'DT changes must match the exact reviewed property allowlist'
        validate_tree(nodes, derived)
        assert len(CAMERA_ROOTS) == 9 and all(not available(derived, p) for p in CAMERA_ROOTS + CAMERA_RPMH)
        assert available(derived, BQ) and available(derived, USB0) and available(derived, SOC + 'iommu@15000000')
        assert all(derived[p] == nodes[p] for p in nodes if p == '/memory' or p.startswith('/memory@') or p == '/reserved-memory' or p.startswith('/reserved-memory/'))
        write_json(out / 'dt-changes.json', changes_dt)
        write_json(out / 'references-before.json', before)
        write_json(out / 'references-after.json', graph)
        regulators = [p for p in nodes if '/regulators-' in p or p in CAMERA_ROOTS]
        write_json(out / 'regulator-reverse-references.json', {p: {'available_after': available(derived, p),
                   'consumers': [r for r in graph if r['provider'] == p]} for p in regulators})
        # Conservative all-cell matches catch private phandle bindings omitted by typed decoder.
        handles = {cells(nodes[p]['phandle'])[0]: p for p in disabled if 'phandle' in nodes[p]}
        candidates = []
        for path, props in derived.items():
            if not available(derived, path):
                continue
            for prop, data in props.items():
                if len(data) % 4 or prop in ('phandle', 'linux,phandle'):
                    continue
                for index, val in enumerate(cells(data)):
                    if val in handles:
                        candidates.append({'consumer': path, 'property': prop, 'cell_index': index,
                                           'disabled_handle_candidate': handles[val],
                                           'warning': 'untyped numeric matches are NOT proven references'})
        write_json(out / 'conservative-cell-candidates.json', candidates)
        command('dtc-input', ['dtc', '-I', 'dtb', '-O', 'dts', '-o', out / 'input.dts', BASE / 'sdm845-oneplus-fajita.dtb'])
        command('dtc-derived', ['dtc', '-I', 'dtb', '-O', 'dts', '-o', out / 'derived.dts', dtb])
        command('dtc-roundtrip', ['dtc', '-I', 'dts', '-O', 'dtb', '-o', out / 'roundtrip.dtb', out / 'derived.dts'])
        assert parse_dtb(out / 'roundtrip.dtb') == derived
        (out / 'dt.diff').write_text(''.join(difflib.unified_diff((out / 'input.dts').read_text().splitlines(True),
                                                                (out / 'derived.dts').read_text().splitlines(True),
                                                                fromfile='input.dts', tofile='derived.dts')))
        for path, digest in inputs.items():
            assert sha(path) == digest
        for rel, digest in expected.items():
            assert sha(SOURCE / rel) == digest
        for rel, digest in state['source_evidence_sha256'].items():
            assert sha(SOURCE / rel) == digest
        command('source-status-after', ['git', '-C', SOURCE, 'status', '--porcelain=v1'])
        assert (logs / 'source-status-before.log').read_bytes() == (logs / 'source-status-after.log').read_bytes()
        state.update(state='profile_no_go_due_to_gcc_camera_writes', offline_checks_passed=True,
                     config_changes=len(changes),
                     disabled_nodes=len(disabled), typed_references=len(graph),
                     seven_patched_sources_after=expected, input_files_unchanged=True,
                     memory_reserved_memory_unchanged=True, kconfig_idempotent=True,
                     dt_roundtrip_properties_identical=True)
        state['artifact_hashes'] = {n: sha(out / n) for n in ('input.config', 'requested.config', 'resolved.config',
                                      'sdm845-oneplus-fajita-ram-diag.dtb', 'tool.frozen.py')}
        state.update(derived_dtb_sha256=sha(dtb), resolved_config_sha256=sha(out / 'resolved.config'),
                     source_commit=head, software_checks_passed=True,
                     blocking_findings=blocking_findings(), phone_boot_eligible=False,
                     derived_dtb=str(dtb), resolved_config=str(out / 'resolved.config'),
                     mandatory_cmdline=CMDLINE, kernel_release='6.14.0-rc5' + RELEASE)
        write_json(out / 'blocking-findings.json', blocking_findings())
        save()
        (out / 'SHA256SUMS').write_text(''.join(f'{sha(p)}  {p.relative_to(out)}\n' for p in sorted(out.rglob('*'))
                                              if p.is_file() and 'kconfig-out' not in p.parts and p.name != 'SHA256SUMS'))
        print(json.dumps({k: state[k] for k in ('state', 'offline_checks_passed', 'config_changes',
                         'disabled_nodes', 'original_m_promoted_y', 'disable_requests_resolved_y', 'artifact_hashes')}, indent=2))
    except Exception as error:
        state.update(state='FAILED', error=repr(error)); save()
        raise


def selftest(out):
    import copy
    result_path = out / 'static-tests.json'
    assert not result_path.exists()
    rows = []
    def test(name, fn, rejection=False):
        try:
            fn()
        except (AssertionError, ValueError, KeyError):
            if not rejection:
                raise
        else:
            assert not rejection, name + ' should have been rejected'
        rows.append({'name': name, 'passed': True})
    result = json.loads((out / 'result.json').read_text())
    assert result['state'] == 'profile_no_go_due_to_gcc_camera_writes'
    values = config_values((out / 'resolved.config').read_text())
    nodes = parse_dtb(BASE / 'sdm845-oneplus-fajita.dtb')
    derived = parse_dtb(out / 'sdm845-oneplus-fajita-ram-diag.dtb')
    test('resolved configuration invariants', lambda: validate_config(values))
    test('DT changes and memory immutability', lambda: validate_tree(nodes, derived))
    for key in ('MODULES', 'BLOCK', 'MTD', 'NET', 'USB_CONFIGFS', 'USB_MASS_STORAGE', 'MEDIA_SUPPORT',
                'QCOM_WDT', 'DEVMEM', 'BATTERY_BQ27XXX_DT_UPDATES_NVM'):
        bad = dict(values); bad[key] = 'y'
        test('reject enabled ' + key, lambda: validate_config(bad), True)
    for key in ('BATTERY_BQ27XXX_I2C', 'QCOM_TSENS', 'USB_G_SERIAL', 'ARM_SMMU_SW_STATE', 'CMDLINE_FORCE'):
        bad = dict(values); bad[key] = 'n'
        test('reject missing ' + key, lambda: validate_config(bad), True)
    bad = dict(values); bad['UNEXPECTED_DRIVER'] = 'm'
    test('reject residual module', lambda: validate_config(bad), True)
    bad = dict(values); bad['CMDLINE'] = '\"root=/dev/sda\"'
    test('reject unexpected command line', lambda: validate_config(bad), True)
    for path in CAMERA_ROOTS + CAMERA_RPMH:
        bad = copy.deepcopy(derived); bad[path]['status'] = b'okay\0'
        test('reject camera re-enable ' + path, lambda: validate_tree(nodes, bad), True)
    for name, path, prop, data in [
        ('GPIO number modification', CAMERA_ROOTS[0], 'gpio', b'\0' * 12),
        ('shared regulator disabled', SOC + 'rsc@179c0000/regulators-1/bob', 'status', b'disabled\0'),
        ('memory attribute modified', '/reserved-memory', '#size-cells', b'\0' * 4),
        ('USB switched to host', USB0, 'dr_mode', b'host\0'),
        ('battery settings link restored', BQ, 'monitored-battery', nodes[BQ]['monitored-battery']),
        ('fdtput multiple-value status mistake', CAMERA_ROOTS[0], 'status', b'disabled\0/another-node\0')]:
        bad = copy.deepcopy(derived); bad[path][prop] = data
        test('reject ' + name, lambda: validate_tree(nodes, bad), True)
    for filename, digest in result['artifact_hashes'].items():
        test('artifact hash ' + filename, lambda: assert_equal(sha(out / filename), digest))
    for filename, digest in result['input_hashes'].items():
        test('input unchanged ' + filename, lambda: assert_equal(sha(filename), digest))
    for rel, digest in result['seven_patched_sources_after'].items():
        test('A patch unchanged ' + rel, lambda: assert_equal(sha(SOURCE / rel), digest))
    write_json(result_path, {'tests': rows, 'passed': len(rows), 'exit': 0,
                            'phone_operations': 0, 'hardware_authorized': False,
                            'command': ['python3', '-I', str(Path(__file__).resolve()), 'selftest', '--name', out.name]})
    print(f'{len(rows)} static checks passed; NO_GO remains')


def assert_equal(a, b):
    assert a == b


def main():
    global WORKSPACE, PROFILE, BASE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['inventory', 'generate', 'selftest'])
    parser.add_argument('--name', required=True)
    parser.add_argument('--workspace', type=Path, help='Explicit workspace when replaying the frozen tool')
    args = parser.parse_args()
    if args.workspace:
        WORKSPACE = args.workspace.resolve()
        assert (WORKSPACE / 'AGENTS.md').is_file()
        PROFILE = WORKSPACE / 'work/smmu-ram-safe-20261114/profile'
        BASE = WORKSPACE / 'work/smmu-diag-kernel-20261113/artifacts-r1'
    assert re.fullmatch('[a-zA-Z0-9_-]+', args.name)
    if args.action == 'inventory':
        inventory(PROFILE / args.name)
    elif args.action == 'generate':
        build_profile(PROFILE / args.name)
    else:
        selftest(PROFILE / args.name)


if __name__ == '__main__':
    main()
