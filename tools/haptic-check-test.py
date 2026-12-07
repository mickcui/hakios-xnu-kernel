#!/usr/bin/env python3
"""Run the real bounded motor stimulus against host mocks, never hardware."""
from pathlib import Path
import os
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
source = (ROOT / 'userland/src/haptic_check.c').read_text()
source = re.sub(r'^#include.*$', '', source, flags=re.M).replace('int main(void)', 'int stimulus_main(void)')
stub = r'''
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
static int telemetry[5], unavailable, short_value, fail_open, fail_write, fail_sleep, fail_usleep, fail_close;
static unsigned reads, opens, closes, writes, nonzero, zeros, rests, usleeps, tests;
static int mock_printf(const char *fmt, ...) { (void)fmt; return 0; }
static int mock_setvbuf(FILE *f, char *b, int mode, size_t size) { (void)f; (void)b; (void)mode; (void)size; return 0; }
static int mock_sysctl(const char *name, void *out, size_t *size, void *newp, size_t len) {
    const char *names[]={"kern.hakios.battery_valid","kern.hakios.battery_soc","kern.hakios.battery_present","kern.hakios.battery_temperature_c","kern.hakios.thermal_max_mc"};
    assert(!newp && !len && *size==sizeof(int)); ++reads;
    for(int i=0;i<5;++i) if(!strcmp(name,names[i])) {
        if(i==unavailable) { errno=ENOENT; return -1; }
        memcpy(out,&telemetry[i],sizeof(int)); if(i==short_value)*size=0; return 0;
    }
    assert(0); return -1;
}
static int mock_open(const char *path, int flags) {
    assert(!strcmp(path,"/dev/hakios-haptic") && flags==(O_WRONLY|O_NONBLOCK)); ++opens;
    if(fail_open) { errno=ENXIO; return -1; } return 42;
}
static ssize_t mock_write(int fd, const void *data, size_t size) {
    assert(fd==42 && size==960); ++writes;
    if(fail_write && writes==(unsigned)fail_write) { errno=EIO; return 2; }
    const int16_t *p=data; int amplitude=p[0];
    assert(amplitude==0 || amplitude==16384 || amplitude==24576 || amplitude==32767);
    for(unsigned i=0;i<480;++i) assert(p[i]==((i&1)?-amplitude:amplitude));
    if(amplitude) ++nonzero; else ++zeros;
    return size;
}
static int mock_close(int fd) { assert(fd==42); ++closes; return fail_close?-1:0; }
static unsigned mock_sleep(unsigned seconds) { assert(seconds==30 || seconds==1); ++rests; return fail_sleep?seconds:0; }
static int mock_usleep(useconds_t usec) { assert(usec==10000); ++usleeps; return fail_usleep?-1:0; }
#define printf mock_printf
#define setvbuf mock_setvbuf
#define sysctlbyname mock_sysctl
#define open mock_open
#define write mock_write
#define close mock_close
#define sleep mock_sleep
#define usleep mock_usleep
'''
test = r'''
#undef printf
static void reset(void) {
    telemetry[0]=1; telemetry[1]=100; telemetry[2]=1; telemetry[3]=28; telemetry[4]=40000;
    unavailable=short_value=-1; fail_open=fail_write=fail_sleep=fail_usleep=fail_close=0;
    reads=opens=closes=writes=nonzero=zeros=rests=usleeps=0;
}
static void refusal(void) { assert(stimulus_main()==1 && !opens && !writes); ++tests; }
int main(void) {
    reset(); assert(stimulus_main()==0); assert(opens==1 && closes==1 && nonzero==30 && zeros==3 && writes==33 && usleeps==30 && rests==4); ++tests;
    for(int i=0;i<5;++i) { reset(); unavailable=i; refusal(); reset(); short_value=i; refusal(); }
    const int bad[][2]={{0,0},{0,2},{1,-1},{1,19},{1,101},{2,0},{2,2},{3,-1},{3,60},{4,-1},{4,95000}};
    for(unsigned i=0;i<sizeof(bad)/sizeof(bad[0]);++i) { reset(); telemetry[bad[i][0]]=bad[i][1]; refusal(); }
    reset(); telemetry[1]=20; telemetry[3]=59; telemetry[4]=94999; assert(stimulus_main()==0 && writes==33); ++tests;
    reset(); fail_open=1; assert(stimulus_main()==1 && opens==1 && !writes && !closes); ++tests;
    reset(); fail_sleep=1; refusal();
    reset(); fail_write=2; assert(stimulus_main()==1 && nonzero==1 && zeros==1 && closes==1); ++tests;
    reset(); fail_usleep=1; assert(stimulus_main()==1 && nonzero==1 && zeros==1 && closes==1); ++tests;
    reset(); fail_close=1; assert(stimulus_main()==1 && writes==33); ++tests;
    printf("haptic-check: %u cases passed; bounded pulses, telemetry refusal and failure cleanup verified\n", tests);
}
'''
with tempfile.TemporaryDirectory(prefix='haptic-check-') as temp:
    c, exe = Path(temp)/'test.c', Path(temp)/'test'
    c.write_text(stub + source + test)
    subprocess.run(['clang','-std=gnu11','-Wall','-Wextra','-Werror','-g','-O1','-fsanitize=address,undefined',
                    '-fno-sanitize-recover=all',str(c),'-o',str(exe)],check=True)
    subprocess.run([str(exe)],check=True,env={**os.environ,'ASAN_OPTIONS':'detect_leaks=1:halt_on_error=1'})
