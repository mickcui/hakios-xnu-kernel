#!/usr/bin/env python3
"""Derive the attended diagnostic profile. Offline only; never authorizes boot."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('profile_base', Path(__file__).with_name('fajita-smmu-ram-profile.py'))
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
SOC = '/soc@0/'
PMIC = SOC + 'spmi@c440000/pmic@0/'
ADC = PMIC + 'adc@3100'
ALARM = PMIC + 'temp-alarm@2400'
ZONE = '/thermal-zones/pm8998-thermal'
GPI = SOC + 'dma-controller@a00000'
ENABLE = ['IIO', 'QCOM_SPMI_ADC5', 'QCOM_SPMI_TEMP_ALARM', 'DMADEVICES', 'QCOM_GPI_DMA',
          'SDM845_GCC_SMMU_DIAG', 'FAJITA_SMMU_PMIC_DIAG']


def config_set(text, key, value):
    lines = [line for line in text.splitlines() if not line.startswith('CONFIG_' + key + '=') and line != '# CONFIG_' + key + ' is not set']
    lines.append('CONFIG_' + key + '=' + value)
    return '\n'.join(lines) + '\n'


def validate(original, isolated, tree, config):
    p.validate_config(config)
    for key in ENABLE:
        if config.get(key) != 'y': raise ValueError('required symbol: ' + key)
    if original.keys() != tree.keys(): raise ValueError('node set changed')
    restored = (ADC, ALARM, ZONE)
    for path, props in tree.items():
        expected = dict(isolated[path])
        if any(path == r or path.startswith(r + '/') for r in restored):
            if 'status' in original[path]: expected['status'] = original[path]['status']
            else: expected.pop('status', None)
        if path == GPI: expected['status'] = b'okay\0'
        if path in (ADC, ALARM):
            expected.pop('interrupts', None)
            expected.pop('interrupt-names', None)
        if props != expected: raise ValueError('unauthorized DT change: ' + path)
    for path in p.CAMERA_ROOTS + p.CAMERA_RPMH + [SOC+'camss@acb3000', SOC+'cci@ac4a000', SOC+'clock-controller@ad00000', SOC+'ufshc@1d84000', SOC+'phy@1d87000']:
        if p.available(tree, path): raise ValueError('forbidden active node: ' + path)
    for path in (ADC, ALARM, ZONE, GPI, p.BQ, p.USB0):
        if not p.available(tree, path): raise ValueError('required node unavailable: ' + path)
    for path in (ADC, ALARM):
        if 'interrupts' in tree[path] or 'interrupts-extended' in tree[path]:
            raise ValueError('PMIC peripheral IRQ mapping forbidden')
    for path, props in original.items():
        if path.startswith('/memory') or path.startswith('/reserved-memory'):
            if tree[path] != props: raise ValueError('memory layout changed')
    users = [r for r in p.references(tree) if r['provider'] == GPI and r['consumer_available']]
    if len(users) != 2 or any(r['consumer'] != SOC+'geniqup@ac0000/i2c@a88000' or r['property'] != 'dmas' for r in users):
        raise ValueError('GPI consumers exceed the battery I2C bus')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    out = args.out; logs = out/'logs'; logs.mkdir()
    rows = []
    def run(label, argv):
        r = subprocess.run(list(map(str, argv)), capture_output=True)
        (logs/(label+'.log')).write_bytes(r.stdout+r.stderr)
        rows.append(dict(argv=list(map(str,argv)), exit=r.returncode))
        (out/'commands.json').write_text(json.dumps(rows,indent=2))
        if r.returncode: raise RuntimeError(label)
    old = ROOT/'work/smmu-ram-safe-20261114/profile/r6'
    original_path = ROOT/'work/smmu-diag-kernel-20261113/artifacts-r1/sdm845-oneplus-fajita.dtb'
    expected = json.loads((old/'result.json').read_text())
    assert p.sha(old/'resolved.config') == expected['resolved_config_sha256']
    assert p.sha(old/'sdm845-oneplus-fajita-ram-diag.dtb') == expected['derived_dtb_sha256']
    assert p.sha(original_path) == 'e9bb10c66b9593d22007e47e0875c6e1f448e8e7b7d0550e96d33ace78ea16f9'
    for rel in ('drivers/clk/qcom/gcc-sdm845-diag.h', 'drivers/soc/qcom/fajita-smmu-pmic-diag.c'):
        assert (args.source/rel).is_file(), rel
    kbuild = out/'kconfig'; kbuild.mkdir()
    text = (old/'resolved.config').read_text()
    for key in ENABLE: text = config_set(text,key,'y')
    (kbuild/'.config').write_text(text)
    (out/'requested.config').write_text(text)
    make = ['make','-C',args.source,f'O={kbuild}','ARCH=arm64','LLVM=-21','HOSTCC=clang-21','HOSTCXX=clang++-21','LOCALVERSION=','olddefconfig']
    run('olddefconfig',make)
    config = (kbuild/'.config').read_text()
    run('olddefconfig-repeat',make)
    assert config == (kbuild/'.config').read_text()
    (out/'diagnostic.config').write_text(config)
    dtb = out/'sdm845-oneplus-fajita.dtb'
    shutil.copyfile(old/'sdm845-oneplus-fajita-ram-diag.dtb',dtb)
    original, isolated = p.parse_dtb(original_path), p.parse_dtb(dtb)
    for i,path in enumerate(sorted(original)):
        if any(path == r or path.startswith(r+'/') for r in (ADC, ALARM, ZONE)):
            if 'status' in original[path]:
                run(f'restore-{i}',['fdtput','-t','s',dtb,path,'status',p.strings(original[path]['status'])[0]])
            elif 'status' in isolated[path]:
                run(f'restore-{i}',['fdtput','-d',dtb,path,'status'])
    run('gpi-enable',['fdtput','-t','s',dtb,GPI,'status','okay'])
    for i,path in enumerate((ADC,ALARM)):
        for prop in ('interrupts','interrupt-names'):
            if prop in original[path]: run(f'no-irq-{i}-{prop}',['fdtput','-d',dtb,path,prop])
    tree = p.parse_dtb(dtb)
    values = p.config_values(config)
    validate(original,isolated,tree,values)
    # Exercise the exact admission function against relevant corruptions.
    tests=1
    for key in ENABLE + ['BLOCK','MODULES','NET','MEDIA_SUPPORT','BATTERY_BQ27XXX_DT_UPDATES_NVM']:
        bad=dict(values); bad[key]='n' if key in ENABLE else 'y'
        try: validate(original,isolated,tree,bad)
        except (ValueError,AssertionError): tests+=1
        else: raise AssertionError('accepted bad '+key)
    for path in (ADC, ALARM, ZONE, GPI, p.CAMERA_ROOTS[0], SOC+'ufshc@1d84000'):
        bad={k:dict(v) for k,v in tree.items()}; bad[path]['status']=b'bad\0'
        try: validate(original,isolated,bad,values)
        except (ValueError,AssertionError): tests+=1
        else: raise AssertionError('accepted bad DT '+path)
    for path in (ADC,ALARM):
        bad={k:dict(v) for k,v in tree.items()}; bad[path]['interrupts']=original[path]['interrupts']
        try: validate(original,isolated,bad,values)
        except (ValueError,AssertionError): tests+=1
        else: raise AssertionError('accepted IRQ')
    run('decode',['dtc','-I','dtb','-O','dts','-o',out/'derived.dts',dtb])
    run('roundtrip',['dtc','-I','dts','-O','dtb','-o',out/'roundtrip.dtb',out/'derived.dts'])
    assert p.parse_dtb(out/'roundtrip.dtb') == tree
    result=dict(state='ATTENDED_PROFILE_OFFLINE_VALIDATED',kernel_release='6.14.0-rc5'+p.RELEASE,
                cmdline=p.CMDLINE, config_sha256=p.sha(out/'diagnostic.config'),dtb_sha256=p.sha(dtb),
                static_tests=tests, pmic_irq_properties_removed=True, thermal_contract_expected_types=23,
                gpi_active_consumers=[r for r in p.references(tree) if r['provider']==GPI and r['consumer_available']],
                native_gdsc_rpmh_initialization_retained=True, pmic_adc_conversion_writes_required=True,
                automatic_recovery_verified=False, hardware_verified=False,boot_authorized=False)
    (out/'result.json').write_text(json.dumps(result,indent=2))
    shutil.copyfile(__file__,out/'tool.frozen.py')
    print(json.dumps(result,indent=2))

if __name__ == '__main__': main()
