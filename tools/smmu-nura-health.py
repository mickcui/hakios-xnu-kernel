#!/usr/bin/env python3
"""Explicit next-session Nura health collection; no reboot, boot or device writes by this tool.
Nura's existing thermal getter may itself perform normal ADC conversion writes.
"""
import argparse
import datetime
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import time

TYPES = ('aoss0-thermal cpu0-thermal cpu1-thermal cpu2-thermal cpu3-thermal cluster0-thermal '
         'cluster1-thermal cpu4-thermal cpu5-thermal cpu6-thermal cpu7-thermal gpu-top-thermal '
         'gpu-bottom-thermal aoss1-thermal q6-modem-thermal mem-thermal wlan-thermal q6-hvx-thermal '
         'camera-thermal video-thermal modem-thermal pm8998-thermal bq27411-0').split()
SCRIPT = r'''set -eu
export LC_ALL=C
printf 'boot_before=%s\n' "$(cat /proc/sys/kernel/random/boot_id)"
printf 'model=%s\n' "$(tr -d '\000' </sys/firmware/devicetree/base/model)"
printf 'release=%s\n' "$(cat /proc/sys/kernel/osrelease)"
for field in type present capacity temp; do
    printf 'battery_%s=%s\n' "$field" "$(cat /sys/class/power_supply/bq27411-0/$field)"
done
i=0
while [ "$i" -lt 64 ]; do
    if [ -d "/sys/class/thermal/thermal_zone$i" ]; then
        printf 'zone_%s_type=%s\n' "$i" "$(cat /sys/class/thermal/thermal_zone$i/type)"
        printf 'zone_%s_temp=%s\n' "$i" "$(cat /sys/class/thermal/thermal_zone$i/temp)"
    fi
    i=$((i+1))
done
if [ -d /sys/class/thermal/thermal_zone64 ]; then exit 9; fi
providers=0
readings=0
for provider in /sys/bus/platform/drivers/qcom-spmi-adc5/*3100*; do
    [ -L "$provider" ] || continue
    providers=$((providers+1))
    for value in "$provider"/iio:device*/in_temp*_input; do
        [ -f "$value" ] || continue
        readings=$((readings+1))
        printf 'pmic_adc_millic=%s\n' "$(cat "$value")"
    done
done
printf 'pmic_adc_providers=%s\n' "$providers"
printf 'pmic_adc_readings=%s\n' "$readings"
printf 'boot_after=%s\n' "$(cat /proc/sys/kernel/random/boot_id)"
'''


def parse(raw, observed_at):
    if not raw or len(raw) > 32768: raise ValueError('invalid health output size')
    fields = {}
    for line in raw.decode('ascii').splitlines():
        key, sep, value = line.partition('=')
        if not sep or key in fields or not value or len(value)>128: raise ValueError('invalid or duplicate health field')
        fields[key] = value
    fixed = {'boot_before','boot_after','model','release','battery_type','battery_present','battery_capacity','battery_temp',
             'pmic_adc_providers','pmic_adc_readings','pmic_adc_millic'}
    if not fixed <= fields.keys(): raise ValueError('missing identity/battery field')
    if fields['model'] != 'OnePlus 6T': raise ValueError('wrong model')
    if not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',fields['boot_before']) or fields['boot_before'] != fields['boot_after']:
        raise ValueError('boot identity changed or invalid')
    if fields['battery_type']!='Battery' or fields['battery_present']!='1': raise ValueError('battery not present')
    def integer(value):
        if not re.fullmatch(r'-?[0-9]{1,6}',value): raise ValueError('invalid number')
        return int(value)
    soc=integer(fields['battery_capacity']); battery=integer(fields['battery_temp'])
    if not 20<=soc<=100 or not -400<=battery<950: raise ValueError('unsafe or invalid battery reading')
    zones={}
    for key in fields.keys()-fixed:
        if not re.fullmatch(r'zone_(?:[0-9]|[1-5][0-9]|6[0-3])_(?:type|temp)',key): raise ValueError('unknown health field')
    for i in range(64):
        name,temp=f'zone_{i}_type',f'zone_{i}_temp'
        if name not in fields and temp not in fields: continue
        if name not in fields or temp not in fields: raise ValueError('incomplete thermal zone')
        kind=fields[name]
        if kind not in TYPES or kind in zones: raise ValueError('unknown or duplicate thermal type')
        value=integer(fields[temp])
        if not -40000<=value<95000: raise ValueError('unsafe or invalid thermal reading')
        zones[kind]=value
    if set(zones)!=set(TYPES): raise ValueError('incomplete thermal set')
    if fields['pmic_adc_providers']!='1' or fields['pmic_adc_readings']!='1':
        raise ValueError('unique bound PMIC ADC temperature provider required')
    pmic=integer(fields['pmic_adc_millic'])
    if not -40000<=pmic<95000: raise ValueError('unsafe or invalid direct PMIC ADC reading')
    timestamp=datetime.datetime.fromtimestamp(observed_at,datetime.timezone.utc).isoformat()
    maximum=max(max(zones.values())/1000,battery/10,pmic/1000)
    return dict(source='PRE_TRANSITION_NURA', phase='PRE_TRANSITION_NURA', observed_at=timestamp,
                observed_at_epoch=observed_at, observed_at_utc=timestamp,
                measurement_source='Pinned SSH; existing Nura thermal/power sysfs; see raw_sha256 and thermal_millic',
                chip_celsius=maximum, pmic_adc_millic=pmic,
                pmic_measurement='Direct processed IIO temperature from the unique bound ADC at 3100; not alarm-stage/default temperature',
                boot_identity=fields['boot_before'], model=fields['model'], kernel_release=fields['release'],
                battery_percent=soc, battery_temp_deci_c=battery, max_temperature_c=maximum,
                temperature_valid=True, thermal_millic=zones, observed_serial=None,
                raw_sha256=hashlib.sha256(raw).hexdigest(),current_fastboot_temperature_verified=False,
                sampling_side_effects='Existing Nura kernel thermal callbacks can trigger ADC conversions; no raw PMIC access or takeover.',
                boot_authorized=False)


def ssh_command(host, host_key_alias=None):
    ipaddress.ip_address(host)
    alias = host_key_alias or os.environ.get('NURA_HOST_KEY_ALIAS') or host
    ssh = str(Path(os.environ['WINDIR'])/'System32/OpenSSH/ssh.exe') if os.name=='nt' else 'ssh'
    return [ssh,'-T','-F','none','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
            '-o','HostKeyAlias='+alias,'-o','IdentitiesOnly=yes','-o','ConnectTimeout=8',
            '-o','ConnectionAttempts=1','-o','ServerAliveInterval=5','-o','ServerAliveCountMax=2',
            '-i',str(Path.home()/'.ssh/fajita_ed25519'),'user@'+host,'sh','-s']


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host',required=True)
    parser.add_argument('--expected-serial',required=True)
    parser.add_argument('--confirm',choices=['COLLECT_NURA_HEALTH'],required=True)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    command=ssh_command(args.host)
    args.out.mkdir(parents=True,exist_ok=False)
    start=time.time(); code=124
    try:
        run=subprocess.run(command,input=SCRIPT.encode(),capture_output=True,timeout=40)
        code,stdout,stderr=run.returncode,run.stdout,run.stderr
    except subprocess.TimeoutExpired as error:
        stdout,stderr=error.stdout or b'',error.stderr or b''
    end=time.time()
    (args.out/'stdout.log').write_bytes(stdout); (args.out/'stderr.log').write_bytes(stderr)
    metadata=dict(argv=command,exit=code,started_at=start,ended_at=end,script_sha256=hashlib.sha256(SCRIPT.encode()).hexdigest())
    (args.out/'command.json').write_text(json.dumps(metadata,indent=2),encoding='utf-8')
    if code: raise SystemExit('Health collection failed; no health receipt issued')
    try: result=parse(stdout,start)
    except ValueError as error: raise SystemExit(str(error))
    result['expected_serial']=args.expected_serial
    result['serial_association']='Operator supplied; not observed via SSH'
    result['started_at']=start
    result['sampling_completed_at']=end
    (args.out/'health.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result,indent=2))

if __name__=='__main__': main()
