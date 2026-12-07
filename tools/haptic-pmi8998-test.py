#!/usr/bin/env python3
"""Exercise the real PMI8998 driver against a fake v5 arbiter (Linux/WSL, clang).
No phone access. ASan/UBSan cover PCM parsing and the bus/state-machine paths.
"""
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / 'devices/fajita/drivers/haptic/hakios.haptic_pmi8998.c'
STUB = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <sys/types.h>
#define __unused __attribute__((unused))
#define __printflike(a,b) __attribute__((format(printf,a,b)))
#define NSEC_PER_USEC 1000u
#define NSEC_PER_MSEC 1000000u
#define KERN_SUCCESS 0
#define UID_ROOT 0
#define GID_WHEEL 0
#define DEVFS_CHAR 0
#define LCK_GRP_DECLARE(n,s) int n
#define LCK_MTX_DECLARE(n,g) int n
#define makedev(a,b) ((a)*256+(b))
#define eno_rdwrt NULL
#define eno_ioctl NULL
#define eno_stop NULL
#define eno_reset NULL
#define eno_select NULL
#define eno_mmap NULL
#define eno_strat NULL
#define __builtin_arm_rsr64(x) mock_midr

typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef int thread_t;
typedef int kern_return_t;
typedef int wait_result_t;
typedef long user_ssize_t;
struct proc;
struct uio { const char *data; long bytes; int error; };
struct cdevsw {
    int (*d_open)(dev_t,int,int,struct proc*), (*d_close)(dev_t,int,int,struct proc*);
    void *d_read;
    int (*d_write)(dev_t,struct uio*,int);
    void *d_ioctl,*d_stop,*d_reset,*d_select,*d_mmap,*d_strategy;
    int d_type;
};
static struct { struct { uintptr_t v_baseAddr; } video; } PE_state;
static uint64_t mock_midr, ticks;
static unsigned maps, starts, writes, reads, lock_depth, fail_map, fail_start;
static unsigned version, channels, owner, pmic_type, pmic_subtype;
static unsigned read_status, write_status, fail_reg, corrupt_reg;
static bool has_arg, have_hap, have_pmic, play_busy, play_self_clear;
static uint32_t arg_mode;
static uint8_t regs[256], readreg[4];
static unsigned stored_value, write_reg, total_cases;
static char logs[65536];
static size_t loglen;
static uint32_t mock_read32(vm_offset_t);
static void mock_write32(vm_offset_t,uint32_t);
void loader_log_putc(char c) { assert(loglen+1 < sizeof(logs)); logs[loglen++]=c; logs[loglen]=0; }
static uint64_t mach_absolute_time(void) { ticks += 1000; return ticks; }
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *ns) { *ns=t; }
static void (*lock_hook)(void);
static void lck_mtx_lock(int *p) {
    (void)p;
    if (lock_hook) { void (*fn)(void)=lock_hook;lock_hook=NULL;fn(); }
}
static void lck_mtx_unlock(int *p) { (void)p; }
static void hakios_spmi_lock(void) { assert(!lock_depth); ++lock_depth; }
static void hakios_spmi_unlock(void) { assert(lock_depth==1); --lock_depth; }
static bool PE_parse_boot_argn(const char *key, void *out, size_t n) {
    assert(!strcmp(key,"haptic") && n==4); if (!has_arg) return false;
    *(uint32_t*)out=arg_mode; return true;
}
vm_offset_t ml_io_map(vm_offset_t pa, vm_size_t sz) {
    ++maps; if (fail_map==maps) return 0;
    assert((pa==0xc440000 && sz==0x1100) || (pa==0xc40a000 && sz==0x1000) ||
           (pa==0xe600000 && sz==0x10000) || (pa==0xc610000 && sz==0x1000));
    return pa;
}
static kern_return_t kernel_thread_start(void (*fn)(void*,wait_result_t), void *p, thread_t *t) {
    (void)fn; (void)p; ++starts; *t=1; return fail_start ? 1:0;
}
static void thread_deallocate(thread_t t) { assert(t==1); }
static thread_t current_thread(void) { return 1; }
kern_return_t thread_terminate(thread_t t) { assert(t==1); return 0; }
static void delay_for_interval(unsigned v,unsigned unit) { ticks+=(uint64_t)v*unit; }
static long uio_resid(struct uio *u) { return u->bytes; }
static int uiomove(char *p,int n,struct uio *u) {
    if (u->error) return u->error; assert(n<=u->bytes);
    memcpy(p,u->data,n); u->data+=n; u->bytes-=n; return 0;
}
static int cdevsw_add(int m,const struct cdevsw *s) { (void)m;(void)s;return 7; }
static int cdevsw_remove(int m,const struct cdevsw *s) { (void)m;(void)s;return 7; }
static void *devfs_make_node(int d,int t,int u,int g,int mode,const char *n) {
    (void)d;(void)t;(void)u;(void)g;(void)mode; assert(!strcmp(n,"hakios-haptic"));return (void*)1;
}
'''
TEST = r'''
static uint32_t mock_read32(vm_offset_t a) {
    if (a==CORE_PA) return version;
    if (a==CORE_PA+4) return channels;
    if (a>=CORE_PA+0x900 && a<CORE_PA+0x1100) {
        unsigned n=(a-CORE_PA-0x900)/4;
        return n==1 && have_hap ? HAP_ID<<8 : n==2 && have_pmic ? PMIC_ID<<8 : 0;
    }
    if (a>=CNFG_PA+0x700 && a<CNFG_PA+0xf00) return owner;
    if (a>=OBS_PA && a<OBS_PA+0x200) {
        unsigned n=(a-OBS_PA)/0x80, off=(a-OBS_PA)%0x80;
        if (off==8) return readreg[n]==fail_reg ? 2 : read_status;
        assert(off==0x18);
        if (n==2) return readreg[n]==4 ? pmic_type : pmic_subtype;
        return readreg[n]==corrupt_reg ? regs[readreg[n]]^1 : regs[readreg[n]];
    }
    assert(a==CHNL_PA+0x10000+8);
    return write_reg==fail_reg ? 2 : write_status;
}
static void mock_write32(vm_offset_t a,uint32_t v) {
    if (a>=OBS_PA && a<OBS_PA+0x200) {
        assert((a-OBS_PA)%0x80==0 && (v>>27)==1 && !(v&15));
        readreg[(a-OBS_PA)/0x80]=(v>>4)&255; ++reads; return;
    }
    assert(a==CHNL_PA+0x10000 || a==CHNL_PA+0x10000+0x10);
    if (a&0x10) { stored_value=v; return; }
    assert(!(v&15) && v>>27==0);
    write_reg=(v>>4)&255; ++writes;
    assert(allowed(write_reg));
    if (write_status==1 && write_reg!=fail_reg) {
        regs[write_reg]=stored_value;
        if (write_reg==HAP_PLAY) {
            if (stored_value==0x80 && play_busy) regs[HAP_STATUS]|=2;
            if (stored_value==0) regs[HAP_STATUS]&=~2;
            if (play_self_clear) regs[HAP_PLAY]=0;
        }
    }
}
static void reset(void) {
    core=cnfg=observer=writer=0; hap_channel=pmic_channel=0;
    writable=touched=broken=leaving=playing=false;
    mode=ready=plays=stops=capped=0; input_us=began_us=rest_until=0;
    input_peak=pending_peak=0;
    memset(regs,0,sizeof(regs)); regs[4]=0x20; regs[5]=1;
    maps=starts=writes=reads=lock_depth=fail_map=fail_start=0;
    version=0x50000000;channels=3;owner=0;pmic_type=0x51;pmic_subtype=0x15;
    read_status=write_status=1;fail_reg=corrupt_reg=256;
    has_arg=have_hap=have_pmic=play_busy=true;play_self_clear=false;arg_mode=5;
    PE_state.video.v_baseAddr=0x9d400000;mock_midr=0x517f803c;
    ticks=1000000000;loglen=0;logs[0]=0;
}
static void initialized(void) {
    hakios_haptic_pmi8998_init(); assert(starts==1 && !maps);
    assert(survey()); assert(configure()); ready=1;
    assert(regs[HAP_RATE_LO]==0x53 && regs[HAP_RATE_HI]==3);
    assert(regs[HAP_BRAKE]==0x6f && regs[HAP_ILIM]==0);
    assert(!regs[HAP_EN] && !regs[HAP_PLAY]);
}
static void concurrent_input(void) {
    ticks+=10000000;input_us=now_us();input_peak=32768;pending_peak=32768;
}
#define CHECK(x) do { assert(x); ++total_cases; } while(0)
int main(void) {
    reset();has_arg=false;hakios_haptic_pmi8998_init();CHECK(!maps&&!starts);
    for(unsigned m=0;m<8;++m) if(m!=1&&m!=5) {
        reset();arg_mode=m;hakios_haptic_pmi8998_init();CHECK(!maps&&!starts);
    }
    reset();arg_mode=UINT32_MAX;hakios_haptic_pmi8998_init();CHECK(!maps&&!starts);
    reset();mock_midr=0;hakios_haptic_pmi8998_init();CHECK(!maps&&!starts);
    reset();PE_state.video.v_baseAddr=0xe1000000;hakios_haptic_pmi8998_init();CHECK(!maps&&!starts);
    reset();fail_start=1;hakios_haptic_pmi8998_init();CHECK(!maps&&starts==1);
    reset();arg_mode=1;hakios_haptic_pmi8998_init();CHECK(survey()&&!writes&&!writer);
    hakios_haptic_pmi8998_quiesce();CHECK(!writes);
    for(unsigned m=1;m<=4;++m) { reset();mode=5;fail_map=m;CHECK(!survey()&&!writes); }
    reset();mode=5;version=0x70000000;CHECK(!survey()&&!reads&&!writes);
    reset();mode=5;channels=0;CHECK(!survey()&&!reads&&!writes);
    reset();mode=5;channels=513;CHECK(!survey()&&!reads&&!writes);
    reset();mode=5;have_hap=false;CHECK(!survey()&&!reads&&!writes);
    reset();mode=5;have_pmic=false;CHECK(!survey()&&!reads&&!writes);
    reset();mode=5;owner=1;CHECK(!survey()&&!writes);
    reset();mode=1;owner=1;CHECK(survey()&&!writes&&!writer);
    reset();mode=5;pmic_type=0;CHECK(!survey()&&!writes);
    reset();mode=5;pmic_subtype=0;CHECK(!survey()&&!writes);
    for(unsigned s=0;s<16;++s) if(s!=1) {
        reset();mode=5;read_status=s;CHECK(!survey()&&!writes);
    }
    reset();initialized();lock_hook=concurrent_input;service_step();CHECK(playing);
    reset();initialized();CHECK(!playing);
    CHECK(!put(0xd0,0xa5,false)&&!put(0x41,0xff,false));
    unsigned before=writes;owner=1;CHECK(!put(HAP_EN,0x80,false)&&writes==before);
    reset();initialized();int16_t pcm[]={-32768,0,32767};struct uio u={(char*)pcm,6,0};
    CHECK(haptic_write(0,&u,0)==0&&u.bytes==0&&input_peak==32768);
    service_step();CHECK(playing&&regs[HAP_VMAX]==28&&regs[HAP_EN]==0x80&&regs[HAP_PLAY]==0x80);
    for(unsigned i=0;i<50;++i) { ticks+=5000000;hakios_haptic_pmi8998_pretend(32768);service_step(); }
    CHECK(!playing&&capped==1&&plays==1&&regs[HAP_EN]==0&&regs[HAP_PLAY]==0);
    ticks+=REST_US*1000;hakios_haptic_pmi8998_pretend(32768);service_step();CHECK(playing&&plays==2);
    hakios_haptic_pmi8998_pretend(0);service_step();CHECK(playing);
    ticks+=20000000;service_step();CHECK(!playing&&!regs[HAP_EN]);
    reset();initialized();hakios_haptic_pmi8998_pretend(32768);haptic_close(0,0,0,NULL);
    service_step();CHECK(!playing&&!pending_peak);
    reset();initialized();u=(struct uio){(char*)pcm,1,0};CHECK(haptic_write(0,&u,0)==EINVAL&&u.bytes==1);
    u=(struct uio){(char*)pcm,65538,0};CHECK(haptic_write(0,&u,0)==EINVAL);
    u=(struct uio){(char*)pcm,6,EFAULT};CHECK(haptic_write(0,&u,0)==EFAULT&&!input_peak);
    u=(struct uio){(char*)pcm,0,0};CHECK(haptic_write(0,&u,0)==0&&!input_peak);
    ready=0;u=(struct uio){(char*)pcm,6,0};CHECK(haptic_write(0,&u,0)==ENXIO);
    reset();initialized();hakios_haptic_pmi8998_pretend(UINT32_MAX);service_step();CHECK(regs[HAP_VMAX]<=28);
    ticks+=31000000;service_step();CHECK(!playing&&!regs[HAP_EN]);
    reset();initialized();hakios_haptic_pmi8998_pretend(256);service_step();CHECK(!playing);
    reset();initialized();regs[HAP_STATUS]=8;hakios_haptic_pmi8998_pretend(32768);service_step();CHECK(broken&&!ready&&!regs[HAP_EN]);
    reset();initialized();hakios_haptic_pmi8998_pretend(32768);service_step();regs[HAP_STATUS]=16;service_step();CHECK(broken&&!ready&&!regs[HAP_EN]);
    reset();initialized();fail_reg=HAP_PLAY;hakios_haptic_pmi8998_pretend(32768);service_step();CHECK(broken&&!ready&&!regs[HAP_EN]);
    reset();mode=5;assert(survey());corrupt_reg=HAP_RATE_LO;CHECK(!configure());fail("test");CHECK(!regs[HAP_EN]);
    for(unsigned s=0;s<16;++s) if(s!=1) {
        reset();initialized();write_status=s;CHECK(!put(HAP_EN,0x80,false));
    }
    reset();initialized();hakios_haptic_pmi8998_pretend(32768);service_step();lock_depth=1;
    hakios_haptic_pmi8998_quiesce();CHECK(!ready&&!regs[HAP_EN]&&!regs[HAP_PLAY]&&lock_depth==1);
    reset();initialized();hakios_haptic_pmi8998_pretend(32768);service_step();
    fail_reg=HAP_PLAY;hakios_haptic_pmi8998_quiesce();CHECK(!regs[HAP_EN]&&strstr(logs,"OFF UNCONFIRMED"));
    reset();initialized();fail_reg=HAP_PLAY;CHECK(!put(HAP_PLAY,0x80,false)&&strstr(logs,"owner=1 bus=0x2 read=0 back=0xff"));
    reset();initialized();corrupt_reg=HAP_PLAY;CHECK(!put(HAP_PLAY,0x80,false)&&strstr(logs,"owner=1 bus=0x1 read=1 back=0x81"));
    fail("readback mismatch");CHECK(!regs[HAP_EN]&&strstr(logs,"after-stop status="));
    reset();initialized();play_self_clear=true;hakios_haptic_pmi8998_pretend(16384);service_step();CHECK(playing&&plays==1&&regs[HAP_PLAY]==0&&(regs[HAP_STATUS]&2));
    hakios_haptic_pmi8998_quiesce();CHECK(!regs[HAP_EN]&&!(regs[HAP_STATUS]&2));
    reset();initialized();play_self_clear=true;play_busy=false;uint64_t before_wait=ticks;hakios_haptic_pmi8998_pretend(16384);service_step();CHECK(broken&&!ready&&!plays&&!regs[HAP_EN]&&strstr(logs,"BUSY not observed"));
    CHECK(ticks-before_wait>=5000000&&ticks-before_wait<8000000);
    reset();initialized();play_busy=false;hakios_haptic_pmi8998_pretend(16384);service_step();CHECK(broken&&!ready&&!plays&&!regs[HAP_EN]);
    printf("PMI8998: %u checks PASS\n",total_cases);
}
'''


def main():
    source = re.sub(r'^#include .*\n', '', DRIVER.read_text(), flags=re.M)
    source = source.replace('return *(volatile uint32_t *)address;', 'return mock_read32(address);')
    source = source.replace('*(volatile uint32_t *)address = value;', 'mock_write32(address, value);')
    with tempfile.TemporaryDirectory(prefix='haptic-pmi8998-test-') as directory:
        path = Path(directory)
        (path / 'test.c').write_text(STUB + source + TEST)
        subprocess.run(['clang', '-std=gnu11', '-g', '-O1', '-Wall', '-Wextra', '-Werror',
                        '-Wno-unused-function', '-Wno-unused-variable',
                        '-fsanitize=address,undefined', str(path / 'test.c'), '-o', str(path / 'test')], check=True)
        subprocess.run([str(path / 'test')], check=True)


if __name__ == '__main__':
    main()
