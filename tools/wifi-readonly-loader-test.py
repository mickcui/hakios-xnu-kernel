#!/usr/bin/env python3
"""Host-only tests of the actual Wi-Fi loader policy and payload parser."""
import json
import os
from pathlib import Path
import random
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BASE = ('loader_return_after=240 epoch=1794136008 sb_delay=8 bootcpu=7 cpus=8 cpufreq=1 '
        'touchscreen=1 gpu=1 gpu_recover=0 thermal=1 thermal_stop=95 battery=1 battery_bq=1 '
        'battery_stop=20 ufs=2 ufs_write=0 ufs_native=0 mi8rp_mss=6 mi8rp_hold=240 mi8rp_svc=1 '
        'mi8rp_servreg=1 mi8rp_wlfw=1 mi8rp_bdf=1 mi8rp_wsmmu=3 mi8rp_lx=1 mi8rp_lxirq=1 '
        'wifi_lx=2 wifi_station=1 wifi=1 wifi_mac=02:00:00:00:00:01')


def main():
    cases = [('c', BASE, True), ('c', '', False), ('c', '  '+BASE+'  ', True)]
    tokens = BASE.split()
    rng = random.Random(845)
    for _ in range(12):
        shuffled = tokens.copy(); rng.shuffle(shuffled)
        cases.append(('c', ' '.join(shuffled), True))
    for token in tokens:
        cases.append(('c', ' '.join(t for t in tokens if t != token), False))
        cases.append(('c', BASE+' '+token, False))
        key = token.split('=')[0]
        cases.append(('c', BASE+' '+key+'=999', False))
    for extra in ['ufs=0', 'ufs=1', 'ufs_write=1', 'ufs_native=1', 'ufs_probe=1', 'root_apfs=ufs_darwin',
                  'rd=md0', 'rd=disk0', 'var_save_ms=1', 'modem=1', 'rmtfs=1', 'wifi_join=1', 'wifi_file=0',
                  'mi8rp_mss=5', 'mi8rp_wait=1', 'soc_mpss_mem=0', 'debug=1', 'unknown=1']:
        cases.append(('c', BASE+' '+extra, False))
    for value in ['0', '119', '2101', '-1', '+240', '0240', '240x', '4294967296', '9'*200]:
        cases.append(('c', BASE.replace('loader_return_after=240', 'loader_return_after='+value), False))
    for duration in [120, 1800, 2100]:
        cases.append(('c', BASE.replace('after=240', f'after={duration}').replace('hold=240', f'hold={duration}'), True))
    cases.append(('c', BASE.replace('hold=240', 'hold=180'), False))
    for mac in ['01:00:00:00:00:01', '00:00:00:00:00:00', 'ff:ff:ff:ff:ff:ff', '02:00:00:00:00', 'zz:00:00:00:00:01']:
        cases.append(('c', BASE.replace('02:00:00:00:00:01', mac), False))
    for sep in ['\t', '\n', '\r', '\v', '\u0085']:
        cases.append(('c', BASE.replace(' ', sep, 1), False))
    for name in ['modem', 'modem_a', 'modem_b', 'modemst1', 'modemst2', 'fsg', 'fsc']:
        cases.append(('p', name, True))
    for name in ['userdata', 'darwin', 'boot_a', 'boot_b', 'unit0', 'persist', 'xbl', 'modemst1_a', '../modem', 'a'*80, '']:
        cases.append(('p', name, False))
    for version in ['2.3.4-hakios-darwin22.5-sdm845-gcdb6d70f-dirty', 'test_1']:
        cases.append(('v', version, True))
    for version in ['', 'a'*96, 'v\tufs_write=1', 'v\nufs_native=1', 'v root_apfs=x']:
        cases.append(('v', version, False))
    def c_string(value):
        return '"' + ''.join(f'\\{b:03o}' if b < 32 or b >= 127 or b in (34, 92) else chr(b) for b in value.encode()) + '"'
    checks = '\n'.join(f'assert(check({c_string(kind)}, {c_string(value)}) == {int(ok)});' for kind, value, ok in cases)
    source = (ROOT / 'xnuloader/loader.c').read_text()
    payload = source[source.index('struct payload_info {'):source.index('/* ------------------------------------------------------------------------ */', source.index('parse_payload('))]
    harness = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "ramonly.h"
static int check(const char *kind, const char *value) {
    if (*kind=='c') return ramonly_cmdline_safe(value);
    if (*kind=='p') return wifi_readonly_partition(value);
    return wifi_readonly_version(value);
}
static uint8_t buffer[8192];
#define PAYLOAD_BASE ((uintptr_t)buffer)
#define PAYLOAD_MAX_SIZE (sizeof(buffer)+0x100000ULL)
#define PAYLOAD_MAGIC 0x50554e58u
struct payload_header { uint32_t magic, size; };
struct payload_entry { char name[16]; uint32_t size, reserved; };
#define print(...) ((void)0)
static int str_eq(const char *a,const char *b) { return strcmp(a,b)==0; }
'''+payload+r'''
static void reset(void) {
    memset(buffer,0,sizeof(buffer));
    ((struct payload_header *)buffer)->magic=PAYLOAD_MAGIC;
}
static struct payload_entry *add(const char *name,const void *data,uint32_t size) {
    struct payload_header *h=(void *)buffer;
    struct payload_entry *e=(void *)(buffer+sizeof(*h)+h->size);
    assert(h->size+sizeof(*e)+size+16<sizeof(buffer)-sizeof(*h));
    strcpy(e->name,name); e->size=size;
    memcpy(e+1,data,size); h->size+=sizeof(*e)+((size+15)&~15u);
    return e;
}
int main(void) {
'''+checks+r'''
    assert(ramonly_block_read(0));
    for(unsigned i=1;i<100;i++) assert(!ramonly_block_read(i));
    assert(!ramonly_block_read(0xffffffffu));
    struct payload_info pi;
    reset(); add("loader.efi","x",1); add("usb","1",2); assert(parse_payload(&pi,0) && pi.usb_mode);
    reset(); add("kernel","x",1); add("ramdisk","x",1); add("cmdline","x",2); add("kernel.ver","test-1",7);
    assert(parse_payload(&pi,0) && pi.kernel_size==1 && pi.ramdisk_size==1);
    add("cmdline","y",2); assert(!parse_payload(&pi,0));
    reset(); add("physbase","1000",5); assert(!parse_payload(&pi,0));
    reset(); add("rdres","1000",5); assert(!parse_payload(&pi,0));
    reset(); add("checkpoint","999",4); assert(!parse_payload(&pi,0));
    reset(); add("cmdline","abc",3); assert(!parse_payload(&pi,0));
    reset(); add("cmdline","a\0b",4); assert(!parse_payload(&pi,0));
    reset(); struct payload_entry *e=add("cmdline","a",2); memset(e->name,'x',16); assert(!parse_payload(&pi,0));
    reset(); e=add("cmdline","a",2); e->size=0xffffffffu; assert(!parse_payload(&pi,0));
    reset(); add("cmdline","",0); assert(!parse_payload(&pi,0));
    puts("PASS: policy, partition/version allowlists, 100 forbidden block opcodes, 11 payload parser checks");
}
'''
    with tempfile.TemporaryDirectory(prefix='hakios-wifi-policy-') as tmp:
        folder=Path(tmp); c=folder/'test.c'; exe=folder/'test'; c.write_text(harness)
        command=[os.environ.get('CC','clang'), '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                 '-fsanitize=address,undefined', '-fno-omit-frame-pointer', '-DLOADER_RAM_ONLY=1',
                 '-DLOADER_WIFI_READ_ONLY=1', '-I', str(ROOT/'xnuloader'), str(c), '-o', str(exe)]
        subprocess.run(command,check=True); subprocess.run([str(exe)],check=True)
        invalid=command.copy(); invalid[invalid.index('-DLOADER_RAM_ONLY=1')]='-DLOADER_RAM_ONLY=0'
        result=subprocess.run(invalid,capture_output=True,text=True)
        assert result.returncode and 'requires all RAM-only write exclusions' in result.stderr
    print(f'PASS: {len(cases)} table-driven policy cases; Wi-Fi without RAM-only fails compilation')

if __name__=='__main__':
    main()
