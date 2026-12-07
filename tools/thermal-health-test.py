#!/usr/bin/env python3
"""Run the complete thermal C driver/profile with host-only XNU boundary mocks.
No kernel build or device access. --out must be a new evidence directory.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
PRELUDE = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include <string.h>
#include <sys/hakios.health.h>
#define __unused __attribute__((unused))
#define __printflike(a,b) __attribute__((format(printf,a,b)))
#define __startup_func
#define STARTUP(...)
#define SYSCTL_DECL(...)
#define SYSCTL_INT(...)
#define SYSCTL_STRING(...)
#define NSEC_PER_SEC 1000000000ULL
#define NSEC_PER_MSEC 1000000ULL
typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef void *thread_call_t;
typedef void *thread_call_param_t;
static uint64_t midr = (0x51ULL << 24) | (0x802 << 4), fake_ns = 1000000000;
static unsigned midr_reads, maps, allocated, scheduled, returns, stops, invalidates, publishes;
static int map_fail, alloc_fail;
static bool health_valid;
static uint64_t published_started, published_mask, published_required;
static unsigned published_source;
static int published_max;
static uint32_t mmio[2][128];
static const char *arg_names[12];
static uint32_t arg_values[12];
static unsigned nargs;
static void arg(const char *name, uint32_t value) { arg_names[nargs]=name; arg_values[nargs++]=value; }
static bool PE_parse_boot_argn(const char *name, void *out, int size) {
    assert(size == 4);
    for (unsigned i=0;i<nargs;i++) if (!strcmp(name,arg_names[i])) { memcpy(out,&arg_values[i],4); return true; }
    return false;
}
static uint64_t read_midr(const char *name) { assert(!strcmp(name,"MIDR_EL1")); ++midr_reads; return midr; }
#define __builtin_arm_rsr64(name) read_midr(name)
vm_offset_t ml_io_map(vm_offset_t pa, vm_size_t size) {
    assert(size==0x200 && maps<2); ++maps;
    assert(pa==(maps==1 ? 0xc263000u : 0xc265000u) || pa==(maps==1 ? 0x12340000u : 0x12350000u));
    return (int)maps==map_fail ? 0 : (uintptr_t)mmio[maps-1];
}
void loader_log_putc(char c) { (void)c; }
void loader_stop_native_media(void) { ++stops; }
void hakios_var_save_on_return(void) { ++stops; }
void hakios_adreno_stop(void) { ++stops; }
void hakios_wifi_stop(void) { ++stops; }
void hakios_adsp_stop(void) { ++stops; }
void loader_return(void) { ++returns; }
uint64_t hakios_health_now_ns(void) { return ++fake_ns; }
void hakios_health_thermal_invalidate(void) { ++invalidates; health_valid=false; }
void hakios_health_thermal_publish(uint64_t started, unsigned source, uint64_t mask, uint64_t required, int max) {
    assert(!health_valid && started==fake_ns && mask==required);
    health_valid=true; ++publishes;
    published_started=started; published_source=source; published_mask=mask; published_required=required; published_max=max;
}
static uint64_t mach_absolute_time(void) { return fake_ns; }
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *out) { *out=t; }
static void clock_interval_to_deadline(unsigned ms, uint64_t unit, uint64_t *out) {
    assert(ms>=200 && ms<=60000 && unit==NSEC_PER_MSEC); *out=fake_ns+ms*unit;
}
static thread_call_t thread_call_allocate(void (*fn)(void *,void *), void *p) {
    assert(fn && !p); ++allocated; return alloc_fail ? NULL : (void *)1;
}
static void thread_call_enter_delayed(thread_call_t c, uint64_t deadline) {
    assert(c && deadline>fake_ns); ++scheduled;
}
#define strlcpy mock_strlcpy
#define strlcat mock_strlcat
static size_t strlcpy(char *dst, const char *src, size_t n) {
    size_t len=strlen(src); if(n) { size_t copy=len<n-1?len:n-1; memcpy(dst,src,copy); dst[copy]=0; } return len;
}
static size_t strlcat(char *dst, const char *src, size_t n) {
    size_t len=strlen(dst); assert(len<n); return len+strlcpy(dst+len,src,n-len);
}
#include "thermal.c"
static void fill(int value) {
    for(unsigned b=0;b<2;b++) for(unsigned i=0;i<128;i++) mmio[b][i]=TM_VALID | ((uint32_t)value & 0xfff);
}
static void set(unsigned i, int value, bool valid) {
    mmio[sensors[i].block][TM_STATUS(sensors[i].number)/4]=(valid ? TM_VALID : 0) | ((uint32_t)value & 0xfff);
}
static void unavailable(int state) {
    assert(!health_valid && thermal_valid==state && hakios_thermal_max_mc()==-273000);
    assert(!thermal_hottest[0] && !thermal_list[0]);
}
static void healthy(void) {
    assert(health_valid && thermal_valid==2 && thermal_max_mc==30000 && published_max==30000);
    assert(published_mask==HAKIOS_HEALTH_SDM845_MASK && published_required==published_mask);
    assert(published_source==HAKIOS_HEALTH_SOURCE_TSENS_SDM845 && nsensors==21);
}
int main(int argc, char **argv) {
    assert(argc==2); const char *test=argv[1]; fill(300);
    if(!strcmp(test,"default-off")) { thermal_init(); assert(!maps && !midr_reads && !invalidates && !allocated); return 0; }
    if(!strcmp(test,"stop-only")) { arg("thermal_stop",95); thermal_init(); assert(!maps && !midr_reads); return 0; }
    if(!strcmp(test,"zero-off")) { arg("thermal",0); thermal_init(); assert(!maps && !midr_reads); return 0; }
    if(!strcmp(test,"non-one-off")) { arg("thermal",2); thermal_init(); assert(!maps && !midr_reads); return 0; }
    arg("thermal",1);
    if(!strcmp(test,"reference") || !strcmp(test,"reference-override")) {
        midr=0x410fd034;
        if(!strcmp(test,"reference-override")) { arg("thermal_tm0",0x12340000); arg("thermal_tm1",0x12350000); }
        thermal_init();
#if HAKIOS_THERMAL_SDM845
        assert(!maps && !allocated && !publishes); unavailable(0);
#else
        assert(nsensors==27 && health_valid && published_source==HAKIOS_HEALTH_SOURCE_TSENS_REFERENCE);
        assert(published_mask==0x7ffffff && maps==2 && scheduled==1);
#endif
        return 0;
    }
    if(!strcmp(test,"wrong-impl")) midr=(0x41ULL<<24)|(0x802<<4);
    if(!strcmp(test,"wrong-part")) midr=(0x51ULL<<24)|(0x804<<4);
    if(!strcmp(test,"part803") || !strcmp(test,"not-built803")) midr=(0x51ULL<<24)|(0x803<<4);
    if(!strcmp(test,"override0")) arg("thermal_tm0",0xc263000);
    if(!strcmp(test,"override1")) arg("thermal_tm1",0xc265000);
    if(!strcmp(test,"zero-override")) arg("thermal_tm0",0);
    if(!strcmp(test,"map1-fail")) map_fail=1;
    if(!strcmp(test,"map2-fail")) map_fail=2;
    if(!strcmp(test,"alloc-fail")) alloc_fail=1;
    if(!strcmp(test,"stop-disabled")) arg("thermal_stop",0);
    if(!strcmp(test,"loader-args")) arg("thermal_stop",95);
    thermal_init();
    if(!strcmp(test,"wrong-impl") || !strcmp(test,"wrong-part") || strstr(test,"override") || strstr(test,"not-built")) {
        assert(!maps && !allocated && !publishes); unavailable(0); return 0;
    }
    if(map_fail || alloc_fail) { assert(!reads && !publishes && !scheduled); unavailable(0); assert(maps==(map_fail? (unsigned)map_fail:2)); return 0; }
    healthy(); assert(maps==2 && allocated==1 && scheduled==1 && reads==1 && published_started==fake_ns);
    if(!strcmp(test,"healthy") || !strcmp(test,"part803")) return 0;
    if(!strcmp(test,"ids-labels")) {
        const char *names[]={"aoss0","cpu0","cpu1","cpu2","cpu3","cluster0","cluster1","cpu4","cpu5","cpu6","cpu7","gpu-top","gpu-bottom","aoss1","q6-modem","mem","wlan","q6-hvx","camera","video","modem"};
        for(unsigned i=0;i<21;i++) {
            assert(!strcmp(sensors[i].name,names[i]) && sensors[i].block==(i<13?0u:1u) && sensors[i].number==(i<13?i:i-13));
            fill(300); set(i,400,true); look(); assert(thermal_max_mc==40000 && !strcmp(thermal_hottest,names[i]));
            uint32_t before[2][128]; memcpy(before,mmio,sizeof mmio); look(); assert(!memcmp(before,mmio,sizeof mmio));
        } return 0;
    }
    if(!strcmp(test,"all-ones")) {
        memset(mmio,0xff,sizeof mmio); look();
        fprintf(stderr,"RAW_SENTINEL_TRACE health=%d valid=%d max_mc=%d publishes=%u\n",health_valid,thermal_valid,thermal_max_mc,publishes);
        unavailable(0); assert(publishes==1); return 0;
    }
    if(!strcmp(test,"one-all-ones")) {
        mmio[sensors[0].block][TM_STATUS(sensors[0].number)/4]=UINT32_MAX;
        look(); unavailable(1); assert(publishes==1);
        set(0,-1,true); look(); healthy(); return 0;
    }
    if(!strcmp(test,"all-invalid")) { memset(mmio,0,sizeof mmio); look(); unavailable(0); assert(publishes==1); fill(300); look(); healthy(); return 0; }
    if(!strcmp(test,"partial")) {
        for(unsigned i=0;i<21;i++) {
            unsigned before=publishes; set(i,300,false); look(); unavailable(1); assert(publishes==before);
            fill(300); look(); healthy();
        } return 0;
    }
    if(!strcmp(test,"bounds")) {
        set(0,-400,true); look(); assert(thermal_valid==2); set(0,1600,true); look(); assert(thermal_max_mc==160000);
        set(0,-401,true); look(); unavailable(1); set(0,1601,true); look(); unavailable(1); return 0;
    }
    if(!strcmp(test,"negative")) { fill(-5); look(); assert(thermal_max_mc==-500 && strstr(thermal_list,"=-0.5")); return 0; }
    if(!strcmp(test,"invalid-breaks-strikes")) {
        fill(1050); look(); look(); assert(strikes==2 && !returns);
        memset(mmio,0,sizeof mmio); look(); assert(!strikes); fill(1050); look(); look(); assert(!returns); return 0;
    }
    if(!strcmp(test,"cool-breaks-strikes")) {
        fill(1050); look(); look(); fill(1049); look(); assert(!strikes); fill(1050); look(); look(); assert(!returns); return 0;
    }
    if(!strcmp(test,"hot-invalid")) { set(0,1050,true); set(20,300,false); }
    else if(!strcmp(test,"loader-args")) { assert(stop_celsius==95); fill(950); }
    else fill(1050);
    if(!strcmp(test,"stop-disabled")) { for(unsigned i=0;i<5;i++) tick(NULL,NULL); assert(!returns && !strikes && health_valid); return 0; }
    assert(!strcmp(test,"hot-invalid") || !strcmp(test,"stop") || !strcmp(test,"loader-args"));
    tick(NULL,NULL); tick(NULL,NULL); assert(strikes==2 && !returns);
    tick(NULL,NULL); assert(returns==1 && stops==5 && !health_valid && stopping);
    unsigned n=scheduled, p=publishes; tick(NULL,NULL); assert(returns==1 && scheduled==n && publishes==p);
    if(!strcmp(test,"hot-invalid")) unavailable(1);
    return 0;
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--dt', type=Path, help='optional fixed sdm845.dtsi for independent channel/label comparison')
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    paths = ['drivers/power/hakios.thermal.c', 'drivers/power/hakios.thermal_sdm845.c',
             'xnu/files/bsd/sys/hakios.thermal.h', 'xnu/files/bsd/sys/hakios.health.h', 'tools/thermal-health-test.py']
    hashes = {p: hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in paths}
    (out/'input-hashes.json').write_text(json.dumps(hashes, indent=2)+'\n')
    inc = out/'include'
    for header in ['kern/clock.h','kern/startup.h','kern/thread_call.h','libkern/libkern.h',
                   'mach/mach_types.h','pexpert/pexpert.h','sys/sysctl.h','sys/systm.h']:
        dest = inc/header
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text('/* host boundary mocked by harness */\n')
    for name in ['health','thermal']:
        shutil.copyfile(ROOT/f'xnu/files/bsd/sys/hakios.{name}.h', inc/f'sys/hakios.{name}.h')
    shutil.copyfile(ROOT/paths[0], out/'thermal.c')
    shutil.copyfile(ROOT/paths[1], out/'thermal_sdm845.c')
    shutil.copyfile(Path(__file__), out/'thermal-health-test.snapshot.py')
    (out/'harness.c').write_text(PRELUDE)
    results = []
    def run(command, label):
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                env={**os.environ, 'ASAN_OPTIONS':'detect_leaks=1:halt_on_error=1', 'UBSAN_OPTIONS':'halt_on_error=1'})
        (out/f'{label}.log').write_text(result.stdout)
        results.append({'command':command, 'exit_code':result.returncode, 'log':f'{label}.log'})
        (out/'result.json').write_text(json.dumps({'inputs':hashes, 'commands':results}, indent=2)+'\n')
        if result.returncode:
            raise SystemExit(f'{label} failed ({result.returncode}); see {out}')
    cases = ['default-off','zero-off','non-one-off','stop-only',
             'override0','override1','zero-override','reference','reference-override']
    on_cases = ['wrong-impl','wrong-part','healthy','part803','ids-labels','all-ones','one-all-ones','all-invalid','partial','hot-invalid','stop','stop-disabled','loader-args',
                'bounds','negative','invalid-breaks-strikes','cool-breaks-strikes','map1-fail','map2-fail','alloc-fail']
    for variant in ['undefined','zero','enabled']:
        exe = out/f'thermal-{variant}'
        cmd = ['clang','-std=gnu11','-Wall','-Wextra','-Werror','-Wno-unused-variable','-O1','-g',
               '-fsanitize=address,undefined','-fno-sanitize-recover=all','-I',str(inc),str(out/'harness.c')]
        if variant != 'undefined':
            cmd.append('-DHAKIOS_THERMAL_SDM845='+('1' if variant=='enabled' else '0'))
        if variant == 'enabled':
            cmd.append(str(out/'thermal_sdm845.c'))
        run(cmd+['-o',str(exe)], f'compile-{variant}')
        for case in cases+(on_cases if variant=='enabled' else ['not-built','not-built803']):
            run([str(exe),case], f'{variant}-{case}')
    if args.dt:
        dt = args.dt.read_text()
        entries = re.findall(r'([\w-]+)-thermal\s*\{\s*polling-delay-passive\s*=\s*<\d+>;\s*thermal-sensors\s*=\s*<&tsens([01])\s+(\d+)>;', dt)
        actual = {(name,int(block),int(channel)) for name,block,channel in entries}
        profile = (out/'thermal_sdm845.c').read_text()
        table = {(name,int(block),int(channel)) for name,block,channel in re.findall(r'\{ "([\w-]+)", ([01]), (\d+) \}',profile)}
        windows = re.findall(r'tsens([01]): thermal-sensor@[^}]+?reg = <0 (0x[0-9a-f]+) 0 0x1ff>[^}]+?#qcom,sensors = <(\d+)>;', dt)
        windows = [(int(block),int(pa,16),int(count)) for block,pa,count in windows]
        dt_hash = hashlib.sha256(args.dt.read_bytes()).hexdigest()
        evidence = {'path':str(args.dt), 'sha256':dt_hash, 'tm_windows':windows,
                    'actual':sorted(actual), 'profile':sorted(table), 'equal':actual==table and len(actual)==21,
                    'pinned_hash_matches':dt_hash in profile,
                    'windows_match':windows==[(0,0xc263000,13),(1,0xc265000,8)]}
        (out/'dt-comparison.json').write_text(json.dumps(evidence,indent=2)+'\n')
        assert evidence['equal'] and evidence['pinned_hash_matches'] and evidence['windows_match'], evidence
    print(f'thermal-health: {len(results)} compile/run commands passed (ASan/UBSan), evidence {out}')

if __name__ == '__main__':
    main()
