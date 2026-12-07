#!/usr/bin/env python3
"""Run the actual HAL actuator sink against delayed/failing fake device nodes."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
STUB = r'''
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <sys/types.h>
#include <errno.h>
#define O_WRONLY 1
#define O_NONBLOCK 4
#define HAKIOS_AUDIO_RATE 48000
#define say(...) ((void)0)
typedef uint32_t UInt32;
typedef uint64_t UInt64;
static double ticks_per_frame = 1e9/48000;
static UInt64 ticks=1000000000;
static unsigned opens,writes,closes;
static int open_error=ENOENT,write_error;
static int bool_short;
static UInt64 mach_absolute_time(void) { return ticks; }
static int open(const char *p,int flags) {
    (void)p;assert(flags==(O_WRONLY|O_NONBLOCK));++opens;
    if(open_error) { errno=open_error;return -1; }return 9;
}
static int close(int fd) { assert(fd==9);++closes;return 0; }
static ssize_t write(int fd,const void *p,size_t n) {
    assert(fd==9&&p&&n==4);++writes;
    if(write_error) { errno=write_error;return -1; }
    return bool_short ? 2:(ssize_t)n;
}
'''
TEST = r'''
int main(void) {
    int16_t silent[2]={0,0},pcm[2]={-32768,32767};
    actuator_write(silent,2);assert(!opens&&!writes);
    actuator_write(pcm,2);assert(opens==1&&!writes);
    for(int i=0;i<1000;++i) actuator_write(pcm,2);
    assert(opens==1&&!writes);
    ticks+=1000000000;open_error=0;actuator_write(pcm,2);
    assert(opens==2&&writes==1&&haptic==9);
    actuator_write(silent,2);assert(writes==2);
    write_error=EAGAIN;actuator_write(pcm,2);assert(haptic==9&&!closes);
    write_error=EINTR;actuator_write(pcm,2);assert(haptic==9&&!closes);
    write_error=ENXIO;actuator_write(pcm,2);assert(haptic==-1&&closes==1);
    actuator_write(pcm,2);assert(opens==2);
    ticks+=1000000000;write_error=0;actuator_write(pcm,2);assert(haptic==9&&opens==3);
    bool_short=1;actuator_write(pcm,2);assert(haptic==-1&&closes==2);
    puts("HAL actuator: delayed node, rate limit, silence, EAGAIN/EINTR, ENXIO, short write PASS");
}
'''


def main():
    source = (ROOT / 'userland/src/audio_plugin.c').read_text()
    start = source.index('static int haptic = -1;')
    end = source.index('\nstatic OSStatus', start)
    with tempfile.TemporaryDirectory(prefix='haptic-hal-test-') as directory:
        path = Path(directory)
        (path / 'test.c').write_text(STUB + source[start:end] + TEST)
        subprocess.run(['clang', '-std=c11', '-Wall', '-Wextra', '-Werror',
                        '-fsanitize=address,undefined', str(path / 'test.c'), '-o', str(path / 'test')], check=True)
        subprocess.run([str(path / 'test')], check=True)


if __name__ == '__main__':
    main()
