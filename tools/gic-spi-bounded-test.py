#!/usr/bin/env python3
"""Compile the real bounded GIC SPI APIs against fake distributor registers."""
from pathlib import Path
import os
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
text = (ROOT / 'xnu/files/osfmk/arm64/gic_v3_irq.c').read_text()
code = text[text.index('struct gic_spi_budget {'):text.index('/* How many have arrived since it was attached. */')]
defines = '\n'.join(line for line in text.splitlines() if line.startswith('#define GICD_') or re.match(r'#define (GIC_INTID_SPI_MIN|GIC_INTID_SPURIOUS_MIN|GIC_PRIORITY_DEFAULT|GIC_SPI_MOST)\s', line))
slot = re.search(r'struct gic_spi \{.*?\n\};', text, re.S).group()
stub = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uintptr_t vm_offset_t;
typedef int kern_return_t;
#define KERN_SUCCESS 0
#define KERN_INVALID_ARGUMENT 1
#define KERN_OPERATION_TIMED_OUT 2
#define KERN_NAME_EXISTS 3
#define KERN_RESOURCE_SHORTAGE 4
#define KERN_ABORTED 5
#define LCK_GRP_NULL 0
#define os_atomic_store(p,v,order) __atomic_store_n(p,v,__ATOMIC_RELEASE)
#define os_atomic_load(p,order) __atomic_load_n(p,__ATOMIC_ACQUIRE)
DEFINES
SLOT
static struct gic_spi gic_spi[GIC_SPI_MOST];
static unsigned char regs[0x10000] __attribute__((aligned(8)));
static vm_offset_t gicd_base;
static int gic_spi_lock;
static bool lock_fail, mask_fail, config_fail, group_fail, enable_fail, late_rwp;
static uint64_t ticks, hz, busy_clear_at, active_clear_at;
static unsigned writes, cases, delivered;
static uint64_t rsr(const char *name) {
    if(!strcmp(name,"CNTFRQ_EL0"))return hz;
    if(!strcmp(name,"MPIDR_EL1"))return 0x700;
    assert(!strcmp(name,"CNTVCT_EL0"));ticks+=100;
    if(busy_clear_at && ticks>=busy_clear_at)gic_spi[0].busy=0;
    if(active_clear_at && ticks>=active_clear_at) {
        assert(gic_spi[0].intid==194);
        gic_spi[0].handler(gic_spi[0].context,194);
        *(uint32_t *)(regs+GICD_ISACTIVER(6))&=~4u;
        active_clear_at=0;
    }
    return ticks;
}
#define __builtin_arm_rsr64(name) rsr(name)
static int simple_lock_try(int *lock, int group) {
    (void)group; if(lock_fail)return 0; assert(!*lock);*lock=1;return 1;
}
static void simple_unlock(int *lock) { assert(*lock);*lock=0; }
static uint32_t gic_read32(vm_offset_t addr) {
    assert(addr>=gicd_base && addr-gicd_base<sizeof(regs) && !(addr&3));
    return *(uint32_t *)addr;
}
static void gic_write32(vm_offset_t addr,uint32_t value) {
    assert(addr>=gicd_base && addr-gicd_base<sizeof(regs) && !(addr&3)); ++writes;
    unsigned off=addr-gicd_base;
    if(off>=GICD_ICENABLER(0) && off<GICD_ICENABLER(32)) {
        if(!mask_fail)*(uint32_t *)(regs+GICD_ISENABLER((off-GICD_ICENABLER(0))/4))&=~value;
        return;
    }
    if(off>=GICD_ISENABLER(0) && off<GICD_ISENABLER(32)) {
        if(!enable_fail)*(uint32_t *)addr|=value;return;
    }
    if(off>=GICD_ICFGR(0) && off<GICD_ICFGR(64)) {
        if(!config_fail)*(uint32_t *)addr=value;
        if(late_rwp)*(uint32_t *)(regs+GICD_CTLR)|=GICD_CTLR_RWP;
        return;
    }
    if(group_fail && off>=GICD_IGROUPR(0) && off<GICD_IGROUPR(32))return;
    *(uint32_t *)addr=value;
}
static void handler(void *context,uint32_t id) { assert(context==(void*)0x1234&&id==194);++delivered; }
static void reset(void) {
    memset(regs,0,sizeof(regs));memset(gic_spi,0,sizeof(gic_spi));gicd_base=(uintptr_t)regs;
    *(uint32_t *)(regs+GICD_CTLR)=GICD_CTLR_DS;
    lock_fail=mask_fail=config_fail=group_fail=enable_fail=late_rwp=false;
    ticks=busy_clear_at=active_clear_at=0;hz=1000000;writes=delivered=0;gic_spi_lock=0;
}
#define CHECK(x) do { assert(x);++cases; } while(0)
CODE
int main(void) {
    void *ctx=(void *)0x1234;
    const unsigned invalid[]={0,31,1020,UINT32_MAX};
    for(unsigned i=0;i<4;++i) { reset();CHECK(gic_v3_spi_attach_bounded(invalid[i],true,handler,ctx,1000)==KERN_INVALID_ARGUMENT&&!writes); }
    reset();gicd_base=0;CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_INVALID_ARGUMENT&&!writes);
    reset();CHECK(gic_v3_spi_attach_bounded(194,true,NULL,ctx,1000)==KERN_INVALID_ARGUMENT&&!writes);
    for(unsigned us=0;us<=100001;us+=100001) { reset();CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,us)==KERN_INVALID_ARGUMENT&&!writes); }
    reset();hz=0;CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_INVALID_ARGUMENT&&!writes);
    reset();hz=UINT64_MAX;CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_INVALID_ARGUMENT&&!writes);
    reset();lock_fail=true;CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_OPERATION_TIMED_OUT&&!writes&&!gic_spi[0].intid);
    reset();for(unsigned i=0;i<GIC_SPI_MOST;++i)gic_spi[i].intid=32+i;
    CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_RESOURCE_SHORTAGE&&!writes);
    reset();CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_SUCCESS);
    CHECK(gic_spi[0].intid==194&&gic_spi[0].context==ctx&&!gic_spi_lock);
    CHECK((gic_read32(gicd_base+GICD_ISENABLER(6))&4)!=0);
    CHECK(((gic_read32(gicd_base+GICD_ICFGR(12))>>4)&3)==2);
    CHECK(*(uint64_t *)(regs+GICD_IROUTER(194))==0x700);
    unsigned old_writes=writes;CHECK(gic_v3_spi_attach_bounded(194,false,handler,ctx,1000)==KERN_NAME_EXISTS&&writes==old_writes);
    CHECK(gic_v3_spi_detach_bounded(194,(void*)0x5678,1000)==KERN_INVALID_ARGUMENT&&writes==old_writes);
    CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_SUCCESS&&!gic_spi[0].intid);
    CHECK(!(gic_read32(gicd_base+GICD_ISENABLER(6))&4));
    reset();CHECK(gic_v3_spi_attach_bounded(194,false,handler,ctx,1000)==KERN_SUCCESS);
    CHECK(((gic_read32(gicd_base+GICD_ICFGR(12))>>4)&3)==0);
    reset();*(uint32_t *)(regs+GICD_CTLR)=GICD_CTLR_RWP;
    CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_ABORTED&&gic_spi[0].intid==194&&!gic_spi_lock);
    CHECK(ticks>=1000&&ticks<2000);
    *(uint32_t *)(regs+GICD_CTLR)=0;CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_SUCCESS);
    reset();late_rwp=true;CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_ABORTED&&gic_spi[0].intid==194);
    reset();config_fail=true;CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_ABORTED&&gic_spi[0].intid==194);
    reset();group_fail=true;CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_ABORTED&&gic_spi[0].intid==194);
    reset();enable_fail=true;CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_ABORTED&&gic_spi[0].intid==194);
    reset();*(uint32_t *)(regs+GICD_ISENABLER(6))=4;mask_fail=true;
    CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_ABORTED&&gic_spi[0].intid==194);
    reset();assert(!gic_v3_spi_attach_bounded(194,true,handler,ctx,1000));gic_spi[0].busy=1;
    CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_OPERATION_TIMED_OUT&&gic_spi[0].intid==194&&!gic_spi_lock);
    CHECK(!(gic_read32(gicd_base+GICD_ISENABLER(6))&4));
    gic_spi[0].busy=0;CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_SUCCESS);
    reset();assert(!gic_v3_spi_attach_bounded(194,true,handler,ctx,1000));gic_spi[0].busy=1;busy_clear_at=ticks+300;
    CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_SUCCESS&&!gic_spi[0].intid);
    reset();assert(!gic_v3_spi_attach_bounded(194,true,handler,ctx,1000));mask_fail=true;
    CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_ABORTED&&gic_spi[0].intid==194);
    reset();assert(!gic_v3_spi_attach_bounded(194,true,handler,ctx,1000));old_writes=writes;lock_fail=true;
    CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_OPERATION_TIMED_OUT&&writes==old_writes&&gic_spi[0].intid==194);
    reset();CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_INVALID_ARGUMENT&&!writes);
    reset();*(uint32_t *)(regs+GICD_ISPENDR(6))=4;
    CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_ABORTED&&gic_spi[0].intid==194);
    CHECK(gic_read32(gicd_base+GICD_ISPENDR(6))==4);
    reset();*(uint32_t *)(regs+GICD_ISACTIVER(6))=4;
    CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_ABORTED);
    reset();assert(!gic_v3_spi_attach_bounded(194,true,handler,ctx,1000));*(uint32_t *)(regs+GICD_ISPENDR(6))=4;
    CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_ABORTED&&gic_spi[0].intid==194&&gic_read32(gicd_base+GICD_ISPENDR(6))==4);
    reset();assert(!gic_v3_spi_attach_bounded(194,true,handler,ctx,1000));*(uint32_t *)(regs+GICD_ISACTIVER(6))=4;
    active_clear_at=ticks+300;
    CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_SUCCESS&&delivered==1&&!gic_spi[0].intid);
    reset();assert(!gic_v3_spi_attach_bounded(194,true,handler,ctx,1000));*(uint32_t *)(regs+GICD_ISACTIVER(6))=4;
    CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_OPERATION_TIMED_OUT&&gic_spi[0].intid==194&&!delivered);
    reset();*(uint32_t *)(regs+GICD_CTLR)=0;group_fail=true;
    CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_SUCCESS);
    CHECK(gic_read32(gicd_base+GICD_IGROUPR(6))==0&&gic_read32(gicd_base+GICD_CTLR)==0);
    CHECK(gic_v3_spi_detach_bounded(194,ctx,1000)==KERN_SUCCESS);
    reset();*(uint32_t *)(regs+GICD_CTLR)=0;group_fail=true;config_fail=true;
    CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_ABORTED);
    reset();*(uint32_t *)(regs+GICD_CTLR)=0;group_fail=true;enable_fail=true;
    CHECK(gic_v3_spi_attach_bounded(194,true,handler,ctx,1000)==KERN_ABORTED);
    printf("gic-spi-bounded: %u checks passed; RWP/lock/ISR-busy deadlines and ownership verified\n",cases);
}
'''.replace('DEFINES',defines).replace('SLOT',slot).replace('CODE',code)
with tempfile.TemporaryDirectory(prefix='gic-spi-test-') as tmp:
    c, exe=Path(tmp)/'test.c',Path(tmp)/'test'
    c.write_text(stub)
    subprocess.run(['clang','-std=gnu11','-Wall','-Wextra','-Werror','-g','-O1','-fsanitize=address,undefined',
                    '-fno-sanitize-recover=all',str(c),'-o',str(exe)],check=True)
    subprocess.run([str(exe)],check=True,env={**os.environ,'ASAN_OPTIONS':'detect_leaks=1:halt_on_error=1'})
