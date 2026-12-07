#!/usr/bin/env python3
"""Compile real battguard callbacks against the XNU CTLFLAG_KERN access rule."""
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
source = (ROOT / 'drivers/power/hakios.battguard.c').read_text()
battery = (ROOT / 'drivers/power/hakios.battery.c').read_text()
callbacks = source[source.index('static thread_call_t call;'):source.index('__startup_func')]
flags = []
for name in ('battery_soc', 'battery_present', 'battery_charger_present'):
    match = re.search(r'SYSCTL_INT\(_kern_hakios, OID_AUTO, ' + name + r', ([^,]+),', battery)
    assert match, name
    flags.append(match.group(1))
code = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>
#define __unused __attribute__((unused))
#define NSEC_PER_SEC 1000000000u
#define CTLFLAG_RD 1
#define CTLFLAG_LOCKED 2
#define CTLFLAG_KERN 4
#define CTLFLAG_WR 8
typedef void *thread_call_t;
typedef void *thread_call_param_t;
static unsigned kernel_flags[3] = {FLAGS};
static int values[3], fail_index, short_index;
static unsigned returned, saved, gpu_stopped, wifi_stopped, adsp_stopped, scheduled, tests;
static char logbuf[8192];
static int say(const char *fmt, ...) { (void)fmt; return 0; }
static int kernel_sysctlbyname(const char *name, void *value, size_t *size, void *newp, size_t newlen) {
    const char *names[] = {"kern.hakios.battery_soc", "kern.hakios.battery_present", "kern.hakios.battery_charger_present"};
    assert(!newp && !newlen && *size == sizeof(int));
    for (unsigned i=0; i<3; ++i) if (!strcmp(name,names[i])) {
        if (!(kernel_flags[i] & CTLFLAG_KERN) || (int)i == fail_index) return EPERM;
        memcpy(value, &values[i], sizeof(int));
        *size = (int)i == short_index ? 0 : sizeof(int);
        return 0;
    }
    assert(0); return ENOENT;
}
static void loader_stop_native_media(void) {}
static void hakios_var_save_on_return(void) { ++saved; }
static void hakios_adreno_stop(void) { ++gpu_stopped; }
static void hakios_wifi_stop(void) { ++wifi_stopped; }
static void hakios_adsp_stop(void) { ++adsp_stopped; }
static void loader_return(void) { ++returned; }
static void clock_interval_to_deadline(unsigned s, unsigned scale, uint64_t *deadline) {
    assert(s == 20 && scale == NSEC_PER_SEC); *deadline = s;
}
static void thread_call_enter_delayed(thread_call_t c, uint64_t deadline) {
    (void)c; assert(deadline == 20); ++scheduled;
}
CALLBACKS
static void reset(int soc, int present, int charger) {
    values[0]=soc; values[1]=present; values[2]=charger;
    fail_index=short_index=-1;
    returned=saved=gpu_stopped=wifi_stopped=adsp_stopped=scheduled=0;
    looks=strikes=0; stopping=false; last_said_minute=~0u; stop_percent=20; poll_seconds=20;
}
static void ticks(unsigned n) { while(n--) tick(NULL,NULL); }
static void no_stop(int soc, int present, int charger) {
    reset(soc,present,charger); ticks(4); assert(!returned && !strikes); ++tests;
}
int main(void) {
    for(unsigned i=0;i<3;++i) { assert(kernel_flags[i] & CTLFLAG_KERN); assert(!(kernel_flags[i] & CTLFLAG_WR)); ++tests; }
    no_stop(100,1,0); no_stop(21,1,0); no_stop(-1,1,0); no_stop(101,1,0);
    no_stop(0,0,0); no_stop(0,1,1);
    for(int soc=0;soc<=20;soc+=10) {
        reset(soc,1,0); ticks(2); assert(!returned && strikes==2);
        ticks(1); assert(returned==1 && saved==1 && gpu_stopped==1 && wifi_stopped==1 && adsp_stopped==1);
        ticks(2); assert(returned==1); ++tests;
    }
    reset(20,1,0); ticks(2); values[0]=21; ticks(1); assert(!strikes); values[0]=20; ticks(2); assert(!returned); ++tests;
    for(int i=0;i<3;++i) {
        reset(0,1,0); fail_index=i; ticks(4); assert(!returned && !strikes); ++tests;
        reset(0,1,0); short_index=i; ticks(4); assert(!returned && !strikes); ++tests;
        unsigned previous=kernel_flags[i]; kernel_flags[i] &= ~CTLFLAG_KERN;
        reset(0,1,0); ticks(4); assert(!returned && !strikes); kernel_flags[i]=previous; ++tests;
    }
    reset(100,1,1); int soc=-1; assert(read_int("kern.hakios.battery_soc", &soc) && soc==100); ++tests;
    printf("battguard-host: %u checks passed; pre-fix EPERM reproduced, kernel-readable nodes and stop policy verified\n", tests);
}
'''.replace('FLAGS', ','.join(flags)).replace('CALLBACKS', callbacks)
with tempfile.TemporaryDirectory(prefix='battguard-test-') as temp:
    c, exe = Path(temp)/'test.c', Path(temp)/'test'
    c.write_text(code)
    subprocess.run(['clang','-std=gnu11','-Wall','-Wextra','-Werror','-Wno-unused-variable','-g','-O1',
                    '-fsanitize=address,undefined','-fno-sanitize-recover=all',str(c),'-o',str(exe)],check=True)
    subprocess.run([str(exe)],check=True,env={**os.environ,'ASAN_OPTIONS':'detect_leaks=1:halt_on_error=1'})
