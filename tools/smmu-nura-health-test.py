#!/usr/bin/env python3
"""Offline actual-parser tests. No SSH, serial or phone operations."""
import importlib.util
from pathlib import Path
import unittest
spec=importlib.util.spec_from_file_location('health',Path(__file__).with_name('smmu-nura-health.py'))
h=importlib.util.module_from_spec(spec); spec.loader.exec_module(h)

def sample():
    data={'boot_before':'12345678-1234-1234-1234-123456789abc','boot_after':'12345678-1234-1234-1234-123456789abc',
          'model':'OnePlus 6T','release':'6.14.0-rc5-sdm845','battery_type':'Battery','battery_present':'1','battery_capacity':'90','battery_temp':'270',
          'pmic_adc_providers':'1','pmic_adc_readings':'1','pmic_adc_millic':'30000'}
    for i,kind in enumerate(h.TYPES): data[f'zone_{i}_type']=kind; data[f'zone_{i}_temp']='30000'
    return data

def raw(data): return ''.join(f'{k}={v}\n' for k,v in data.items()).encode()

class Test(unittest.TestCase):
    def test_valid(self):
        result=h.parse(raw(sample()),1794614400)
        self.assertEqual(result['chip_celsius'],30)
        self.assertEqual(result['phase'],'PRE_TRANSITION_NURA')
        self.assertEqual(result['observed_at'],'2026-11-14T00:00:00+00:00')
        self.assertFalse(result['boot_authorized'])
        self.assertIsNone(result['observed_serial'])
    def test_faults(self):
        for key,value in [('battery_capacity','19'),('battery_capacity','101'),('battery_capacity','nan'),
                          ('battery_temp','950'),('battery_present','0'),('model','Other'),
                          ('boot_after','changed'),('zone_0_temp','95000'),('zone_0_temp','nan'),
                          ('zone_0_type',h.TYPES[1]),('zone_0_type','unknown'),('release',''),
                          ('pmic_adc_providers','0'),('pmic_adc_providers','2'),('pmic_adc_readings','0'),
                          ('pmic_adc_millic','95000'),('pmic_adc_millic','nan')]:
            data=sample(); data[key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError): h.parse(raw(data),1794614400)
    def test_missing_each(self):
        for key in sample():
            data=sample(); data.pop(key)
            with self.subTest(key=key),self.assertRaises(ValueError): h.parse(raw(data),1794614400)
    def test_format(self):
        for data in (b'',raw(sample())+b'model=OnePlus 6T\n',raw(sample())+b'unknown=x\n',b'x'*32769):
            with self.assertRaises(ValueError): h.parse(data,1794614400)
    def test_command(self):
        command=h.ssh_command('192.0.2.1')
        self.assertIn('StrictHostKeyChecking=yes',command)
        self.assertIn('BatchMode=yes',command)
        self.assertEqual(command[-3:],['user@192.0.2.1','sh','-s'])
        for host in ('example.com','-oProxyCommand=x','192.0.2.1;reboot'):
            with self.assertRaises(ValueError): h.ssh_command(host)
    def test_pid1_contract(self):
        import re
        source=Path(__file__).with_name('smmu-ram-init.c').read_text()
        part=source.split('static const char *const thermal_types[] = {',1)[1].split('};',1)[0]
        self.assertEqual(set(re.findall(r'"([^"]+)"',part)),set(h.TYPES))

if __name__=='__main__': unittest.main(verbosity=2)
