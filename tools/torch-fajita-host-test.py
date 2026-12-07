#!/usr/bin/env python3
"""Compile the actual fajita torch C with mocked XNU/SPMI (clang, Linux/WSL).
No phone, kernel build, downloaded code execution, or generated repo files.
Tests both provenance approval states and common dispatch with/without backend.
"""
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "devices/fajita/drivers/led/hakios.fajita_torch.c"
COMMON = ROOT / "drivers/camera/hakios.torch.c"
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
struct proc;
struct uio { char *data; long bytes; int error; bool output; };
struct cdevsw {
 int (*d_open)(dev_t,int,int,struct proc*), (*d_close)(dev_t,int,int,struct proc*);
 int (*d_read)(dev_t,struct uio*,int), (*d_write)(dev_t,struct uio*,int);
 void *d_ioctl,*d_stop,*d_reset,*d_select,*d_mmap,*d_strategy;
 int d_type;
};
static struct { struct { uintptr_t v_baseAddr; } video; } PE_state;
static uint64_t mock_midr, ticks;
static unsigned maps, starts, writes, reads, bus_lock, mutex_lock;
static unsigned fail_map, fail_start, ver, count, owner, pmic_type, pmic_subtype;
static unsigned bus_error, fail_write_n, corrupt_write_n, fail_read_reg;
static bool has_arg, have_flash, have_pmic, bad_mapping, duplicate;
static uint32_t arg_mode, arg_flash;
static uint8_t regs[256], readreg[512];
static unsigned stored_value, write_reg, cases, failed_reg_writes[256];
static int temp_c, temp_mc, valid, gauge, present, soc, sys_error;
static int cdev_error, devfs_error, removes;
static char logs[65536];
static size_t loglen;
static unsigned command_status;
static uint32_t mock_read32(vm_offset_t);
static void mock_write32(vm_offset_t,uint32_t);
void loader_log_putc(char c) { assert(loglen+1<sizeof(logs)); logs[loglen++]=c; logs[loglen]=0; }
static uint64_t mach_absolute_time(void) { ticks+=1000; return ticks; }
static void absolutetime_to_nanoseconds(uint64_t t,uint64_t *n) { *n=t; }
static void lck_mtx_lock(int *p) { (void)p; assert(!mutex_lock); ++mutex_lock; }
static void lck_mtx_unlock(int *p) { (void)p; assert(mutex_lock==1); --mutex_lock; }
static void hakios_spmi_lock(void) { assert(!bus_lock); ++bus_lock; }
static void hakios_spmi_unlock(void) { assert(bus_lock==1); --bus_lock; }
static bool PE_parse_boot_argn(const char *k,void *p,size_t n) {
 assert(n==4); if (!strcmp(k,"torch")) { if (!has_arg) return false; *(uint32_t*)p=arg_mode; return true; }
 assert(!strcmp(k,"flash_fajita")); *(uint32_t*)p=arg_flash; return true;
}
vm_offset_t ml_io_map(vm_offset_t pa,vm_size_t n) {
 ++maps; if (maps==fail_map) return 0;
 assert((pa==0xc440000 && n==0x1100)||(pa==0xc40a000 && n==0x1000)||
        (pa==0xe600000 && n==0x10000)||(pa==0xc610000 && n==0x1000)); return pa;
}
static kern_return_t kernel_thread_start(void (*fn)(void*,wait_result_t),void *p,thread_t *t) {
 (void)fn;(void)p; ++starts;*t=1;return fail_start?1:0;
}
static void thread_deallocate(thread_t t) { assert(t==1); }
static thread_t current_thread(void) { return 1; }
kern_return_t thread_terminate(thread_t t) { assert(t==1); return 0; }
static void delay_for_interval(unsigned v,unsigned unit) { ticks+=(uint64_t)v*unit; }
static long uio_resid(struct uio *u) { return u->bytes; }
static int uiomove(char *p,int n,struct uio *u) {
 if (u->error) return u->error; assert(n<=u->bytes);
 if (u->output) memcpy(u->data,p,n); else memcpy(p,u->data,n);
 u->data+=n;u->bytes-=n;return 0;
}
static int cdevsw_add(int m,const struct cdevsw *s) { (void)m;(void)s;return cdev_error?-1:7; }
static int cdevsw_remove(int m,const struct cdevsw *s) { (void)m;(void)s;++removes;return 7; }
static void *devfs_make_node(int d,int t,int u,int g,int mode,const char *name) {
 (void)d;(void)t;(void)u;(void)g;assert(mode==0600 && !strcmp(name,"hakios-torch"));return devfs_error?NULL:(void*)1;
}
int hakios_battery_temperature(void) { return temp_c; }
int hakios_thermal_max_mc(void) { return temp_mc; }
int kernel_sysctlbyname(const char *n,void *out,size_t *size,void *in,size_t len) {
 (void)in;(void)len;assert(*size==sizeof(int));if(sys_error)return sys_error;
 int v=-1;
 if(!strcmp(n,"kern.hakios.battery_valid"))v=valid;
 else if(!strcmp(n,"kern.hakios.battery_from_gauge"))v=gauge;
 else if(!strcmp(n,"kern.hakios.battery_present"))v=present;
 else if(!strcmp(n,"kern.hakios.battery_soc"))v=soc;
 else assert(0);
 *(int*)out=v;return 0;
}
'''
TEST = r'''
static uint32_t mock_read32(vm_offset_t a) {
 if(a==CORE_PA)return ver;
 if(a==CORE_PA+4)return count;
 if(a>=CORE_PA+0x900 && a<CORE_PA+0x1100) {
  unsigned n=(a-CORE_PA-0x900)/4;
  if(n==1 && have_flash)return (bad_mapping?0x3c0:FLASH_ID)<<8;
  if(n==2 && have_pmic)return PMIC_ID<<8;
  if(n==3 && duplicate)return FLASH_ID<<8;
  return 0;
 }
 if(a>=CNFG_PA+0x700 && a<CNFG_PA+0xf00)return owner;
 if(a>=OBS_PA && a<OBS_PA+0x10000) {
  unsigned n=(a-OBS_PA)/0x80,off=(a-OBS_PA)%0x80;
  if(off==8)return readreg[n]==fail_read_reg?2:1;
  assert(off==0x18);
  if(n==2)return readreg[n]==4?pmic_type:pmic_subtype;
  return regs[readreg[n]];
 }
 assert(a==CHNL_PA+0x10000+8);return command_status;
}
static void mock_write32(vm_offset_t a,uint32_t v) {
 assert(bus_lock==1 || leaving);
 if(a>=OBS_PA && a<OBS_PA+0x10000) {
  assert((a-OBS_PA)%0x80==0 && v>>27==1 && !(v&15));
  readreg[(a-OBS_PA)/0x80]=(v>>4)&255;++reads;return;
 }
 assert(a==CHNL_PA+0x10000 || a==CHNL_PA+0x10000+0x10);
 if(a&0x10) { stored_value=v;return; }
 assert(v>>27==0 && !(v&15));write_reg=(v>>4)&255;++writes;
 assert(allowed_mask(write_reg));
 assert(write_reg!=0x4e && write_reg!=0x42 && write_reg!=0x3e);
 ++failed_reg_writes[write_reg];
 /* Failed acknowledgement may follow a write that physically landed. */
 regs[write_reg]=stored_value;
 command_status=bus_error?bus_error: writes==fail_write_n?2:1;
 if(writes==corrupt_write_n)regs[write_reg]^=1;
}
static void reset(void) {
 ++cases;memset(regs,0,sizeof(regs));memset(readreg,0,sizeof(readreg));
 memset(failed_reg_writes,0,sizeof(failed_reg_writes));
 core=cnfg=observer=writer=0;flash_apid=pmic_apid=0;
 mode=3;flash_authorized=0;writable=touched=broken=leaving=active=need_zero=false;
 ready=started=shown=0;module_off=channel_off=target_code=0;began=rest_until=0;
 ticks=0;maps=starts=writes=reads=bus_lock=mutex_lock=0;
 fail_map=fail_start=bus_error=fail_write_n=corrupt_write_n=0;fail_read_reg=256;
 has_arg=have_flash=have_pmic=true;bad_mapping=duplicate=false;
 arg_mode=3;arg_flash=0;ver=0x50000000;count=4;owner=0;pmic_type=0x51;pmic_subtype=0x15;
 regs[4]=0x18;regs[5]=3;regs[DETECT]=7;
 temp_c=25;temp_mc=35000;valid=gauge=present=1;soc=80;sys_error=0;
 cdev_error=devfs_error=removes=0;command_status=1;logs[0]=0;loglen=0;
 PE_state.video.v_baseAddr=0x9d400000;mock_midr=0x517f803c;
}
static void prepare(void) { reset();assert(survey());assert(!writes);ready=1; }
static int set(uint32_t v) {
 struct uio u={(char*)&v,4,0,false};return torch_write(0,&u,0);
}
static uint32_t read_level(void) {
 uint32_t v=~0u;struct uio u={(char*)&v,4,0,true};assert(!torch_read(0,&u,0));return v;
}
static void off_confirmed(void) {
 assert(!(regs[MODULE]&0x80) && !(regs[CHANNEL]&7));assert(!active && !shown);
}
int main(void) {
 reset();has_arg=false;hakios_fajita_torch_init();assert(!starts && !maps && !writes && !reads);
 for(unsigned n=0;n<6;n++) { reset();arg_mode=n;if(n>=1 && n<=3)continue;
  hakios_fajita_torch_init();assert(!starts && !maps); }
 reset();mock_midr=0;hakios_fajita_torch_init();assert(!starts && !maps);
 reset();PE_state.video.v_baseAddr=0;hakios_fajita_torch_init();assert(!starts && !maps);
 reset();hakios_fajita_torch_init();hakios_fajita_torch_init();assert(starts==1 && !maps);
 reset();fail_start=1;hakios_fajita_torch_init();assert(starts==1 && !maps);
 reset();mode=1;assert(survey());assert(!writes && !writer);hakios_fajita_torch_quiesce();assert(!writes);
 reset();assert(hakios_fajita_torch_flash(100000,10000)==EPERM && !writes && !maps);
 arg_flash=1;hakios_fajita_torch_init();assert(hakios_fajita_torch_flash(100000,10000)==ENOTSUP && !writes && !maps);
 flash_authorized=2;assert(hakios_fajita_torch_flash(1,1)==EPERM);
#ifndef HAKIOS_TORCH_PMI8998
 reset();assert(!survey() && !writer && !writes);ready=1;assert(set(1000)==EIO && !writes);
 for(unsigned r=0;r<256;r++)assert(!put(r,0,true));
 printf("torch provenance-disabled: %u cases passed\n",cases);return 0;
#else
 for(unsigned i=1;i<=4;i++) { reset();fail_map=i;assert(!survey() && !writes); }
 reset();ver=0x70000000;assert(!survey() && !writes);
 reset();count=0;assert(!survey() && !writes);
 reset();count=513;assert(!survey() && !writes);
 reset();have_flash=false;assert(!survey() && !writes);
 reset();have_pmic=false;assert(!survey() && !writes);
 reset();duplicate=true;assert(!survey() && !writes);
 reset();pmic_type=0xff;assert(!survey() && !writes);
 reset();pmic_subtype=0x14;assert(!survey() && !writes);
 reset();regs[5]=7;assert(!survey() && !writes);
 reset();owner=1;assert(!survey() && !writes);
 reset();regs[MODULE]=0x80;assert(!survey() && !writes);
 reset();regs[CHANNEL]=2;assert(!survey() && !writes);
 reset();regs[DETECT]=0;assert(!survey() && !writes);
 for(unsigned r=0;r<256;r++) {
  prepare();if(!allowed_mask(r))assert(!put(r,0,false) && !writes);
 }
 prepare();assert(!put(TIMER0,0x80,false) && !writes);
 assert(!put(TARGET0,20,false) && !writes);assert(!put(CHANNEL,2,false) && !writes);
 assert(!put(MODULE,0x80,true) && !writes);
 for(unsigned v=1;v<=1000;v++) {
  prepare();int err=set(v);
  if(v<50) { assert(err==EINVAL && !writes);continue; }
  assert(!err);unsigned ua=(regs[TARGET0]+1)*5000;
  assert(ua<=100000 && ua<=100*v && (regs[IRES]&3)==3);
  assert(read_level()==ua/100);assert(!set(0));off_confirmed();
 }
 prepare();assert(!set(1000));unsigned initial=writes;uint64_t start=began;
 assert(!set(1000) && writes==initial && began==start);
 ticks+=1000000000ULL;assert(!set(500) && began==start);
 ticks=start*1000+MAX_ON_US*1000;service_step();off_confirmed();assert(need_zero);
 assert(set(1000)==EBUSY);ticks+=REST_US*1000+1000000;assert(set(1000)==EBUSY);
 assert(!set(0));assert(!set(1000));assert(!torch_close(0,0,0,NULL));off_confirmed();
 assert(set(1000)==EBUSY);ticks+=REST_US*1000+1000000;assert(!set(1000));
 prepare();assert(!set(1000));ticks+=MAX_ON_US*1000;assert(set(500)==EBUSY);off_confirmed();
 /* Every write in a successful activation: bus error or corrupted readback,
  * including both enable writes that physically land before failing. */
 prepare();assert(!set(1000));unsigned activation_writes=writes;assert(activation_writes==8);
 for(unsigned n=1;n<=activation_writes;n++)for(unsigned kind=0;kind<2;kind++) {
  prepare();if(kind)corrupt_write_n=n;else fail_write_n=n;
  assert(set(1000)==EIO && broken && !ready);off_confirmed();
  assert(failed_reg_writes[CHANNEL]>=1 && failed_reg_writes[MODULE]>=1);
  assert(set(1000)==ENXIO);
 }
 for(unsigned bit=0;bit<8;bit++) {
  prepare();assert(!set(1000));regs[STATUS2]=1u<<bit;service_step();assert(broken);off_confirmed();
 }
 for(unsigned r=STATUS1;r<=STATUS3;r++) {
  prepare();assert(!set(1000));regs[r]=1;service_step();assert(broken);off_confirmed();
  prepare();assert(!set(1000));fail_read_reg=r;service_step();assert(broken);off_confirmed();
 }
 const unsigned watch[]={TIMER0,TARGET0,MODULE,IRES,STROBE0,CHANNEL,DETECT};
 for(unsigned i=0;i<sizeof(watch)/sizeof(watch[0]);i++) {
  prepare();assert(!set(1000));regs[watch[i]]^=1;service_step();
  /* MODULE bit 0 is reserved, so corrupt its actual enable instead. */
  if(watch[i]==MODULE) { assert(!broken);regs[MODULE]^=0x80;service_step(); }
  assert(broken);off_confirmed();
 }
 for(unsigned i=0;i<11;i++) {
  prepare();assert(!set(1000));
  switch(i) {
  case 0:temp_c=-273;break;case 1:temp_c=45;break;case 2:temp_mc=-273000;break;
  case 3:temp_mc=70000;break;case 4:valid=0;break;case 5:gauge=0;break;
  case 6:present=0;break;case 7:soc=20;break;case 8:soc=101;break;
  case 9:sys_error=EIO;break;case 10:regs[DETECT]=3;break;
  }
  service_step();assert(broken);off_confirmed();
 }
 prepare();assert(!set(1000));owner=1;unsigned before=writes;service_step();
 /* Readback still works, but stop must recheck ownership and refuse writing. */
 ticks+=MAX_ON_US*1000;service_step();assert(broken && writes==before && active);
 assert(strstr(logs,"OFF UNCONFIRMED"));
 prepare();assert(!set(1000));bad_mapping=true;before=writes;service_step();assert(broken && writes==before);
 prepare();assert(!set(1000));fail_write_n=writes+1;assert(set(0)==EIO);assert(broken);off_confirmed();
 prepare();assert(!set(1000));bus_error=2;assert(set(0)==EIO && broken);
 assert(failed_reg_writes[MODULE]>=2 && strstr(logs,"OFF UNCONFIRMED"));
 uint32_t out;struct uio ru={(char*)&out,4,0,true};assert(torch_read(0,&ru,0)==EIO);
 prepare();assert(!set(1000));fail_read_reg=CHANNEL;assert(set(0)==EIO && broken);
 assert(!(regs[MODULE]&0x80));assert(strstr(logs,"OFF UNCONFIRMED"));
 for(unsigned code=0;code<4;code++) {
  prepare();bus_error=code==0?0x10:code==1?4:code==2?8:0xf;
  uint64_t t=ticks;assert(set(1000)==EIO && broken);assert(ticks-t<20000000);
 }
 prepare();assert(!set(1000));hakios_fajita_torch_quiesce();off_confirmed();assert(!ready && !bus_lock);
 before=writes;hakios_fajita_torch_quiesce();assert(writes==before+2);assert(set(1000)==ENXIO);
 prepare();assert(set(UINT32_MAX)==EINVAL && !writes);
 uint32_t value=1000;for(int n=-1;n<=8;n++)if(n!=4) {
  struct uio u={(char*)&value,n,0,false};assert(torch_write(0,&u,0)==EINVAL && !writes);
 }
 struct uio u={(char*)&value,4,EFAULT,false};assert(torch_write(0,&u,0)==EFAULT && !writes);
 reset();mode=3;cdev_error=1;torch_thread(NULL,0);assert(broken && !ready && !writes);
 reset();mode=3;devfs_error=1;torch_thread(NULL,0);assert(broken && !ready && !writes && removes==1);
 reset();mode=2;torch_thread(NULL,0);off_confirmed();assert(!ready && !broken && writes==10);
 printf("torch approved: %u cases passed (all levels, transactions, faults, timers, shutdown)\n",cases);
 return 0;
#endif
}
'''

DISPATCH = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#define KERN_SUCCESS 0
#define __builtin_arm_rsr64(x) dispatch_midr
static struct { struct { uintptr_t v_baseAddr; } video; } PE_state;
typedef int thread_t;
static uint64_t dispatch_midr;
static uint32_t level,arg;
static unsigned starts,backends;
static bool has_arg;
static bool PE_parse_boot_argn(const char *k,void *v,size_t n) { (void)k;assert(n==4);*(uint32_t*)v=arg;return has_arg; }
static void say(const char *s) { (void)s; }
static void torch_thread(void) {}
static int kernel_thread_start(void(*fn)(void),void *p,thread_t *t) { (void)fn;(void)p;(void)t;++starts;return 0; }
static void thread_deallocate(thread_t t) { (void)t; }
void hakios_fajita_torch_init(void) { ++backends; }
'''
DISPATCH_TEST = r'''
int main(void) {
 for(unsigned cpu=0;cpu<4;cpu++)for(unsigned fb=0;fb<2;fb++)for(unsigned m=0;m<5;m++) {
  dispatch_midr=cpu==0?0x517f803c:cpu==1?0x516f802d:cpu==2?0x517f8031:0x410fd0b0;
  PE_state.video.v_baseAddr=fb?0x9d400000:0xdead0000;arg=m;has_arg=true;
  level=starts=backends=0;hakios_torch_init();
#ifdef HAKIOS_TORCH_PMI8998
  assert(starts==0 && backends==(m!=0));
#else
  assert(backends==0 && starts==(m!=0 && cpu==3 && !fb));
#endif
 }
 has_arg=false;starts=backends=0;hakios_torch_init();assert(!starts && !backends);
 puts("common torch dispatch: 41 cases passed");return 0;
}
'''


def compile_run(folder, name, source, defines=()):
    path = folder / (name + ".c")
    binary = folder / name
    path.write_text(source)
    subprocess.run(["clang", "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                    "-Wno-unused-function", "-Wno-unused-variable", "-Wno-sign-compare",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer", *defines,
                    str(path), "-o", str(binary)], check=True, cwd=folder)
    subprocess.run([str(binary)], check=True, cwd=folder)


def main():
    source = re.sub(r"^#include .*\n", "", DRIVER.read_text(), flags=re.M)
    source, n1 = re.subn(r"static uint32_t read32\(vm_offset_t a\) \{[^\n]+\}",
                        "static uint32_t read32(vm_offset_t a) { return mock_read32(a); }", source)
    source, n2 = re.subn(r"static void write32\(vm_offset_t a, uint32_t v\) \{[^\n]+\}",
                        "static void write32(vm_offset_t a, uint32_t v) { mock_write32(a,v); }", source)
    assert n1 == n2 == 1
    common = COMMON.read_text()
    begin = common.index("void\nhakios_torch_init(void)")
    end = common.index("/* At the run's end", begin)
    dispatch = common[begin:end]
    # Verify the actual common shutdown redirects before entering Redwood state.
    quiesce = common[common.index("hakios_torch_quiesce(void)"):]
    assert quiesce.index("hakios_fajita_torch_quiesce();") < quiesce.index("if (level < 2")
    with tempfile.TemporaryDirectory(prefix="torch-fajita-host-") as tmp:
        folder = Path(tmp)
        compile_run(folder, "approved", STUB + source + TEST,
                    ["-DHAKIOS_TORCH_PMI8998=1"])
        compile_run(folder, "unapproved", STUB + source + TEST)
        compile_run(folder, "dispatch-device", DISPATCH + dispatch + DISPATCH_TEST,
                    ["-DHAKIOS_TORCH_PMI8998=1"])
        compile_run(folder, "dispatch-common", DISPATCH + dispatch + DISPATCH_TEST)


if __name__ == "__main__":
    main()
