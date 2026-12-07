#!/usr/bin/env python3
"""Compile and execute the REAL SDM845 provider against bounded fake MMIO.
Linux/WSL only, ASan/UBSan. Never touches phone, physical MMIO, SCM or firmware.
Also runs the complete lifecycle through this provider (not a callback stub).
"""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AUDIO = ROOT / 'devices/fajita/drivers/audio'
HEADER = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef int kern_return_t;
typedef struct { bool held; } lck_mtx_t;
#define LCK_GRP_DECLARE(n,s) int n
#define LCK_MTX_DECLARE(n,g) lck_mtx_t n
#define NSEC_PER_MSEC 1000000u
#define PAGE_SIZE 16384u
#define KMA_KOBJECT 1
#define KMA_ZERO 2
#define KMA_DATA 4
#define VM_KERN_MEMORY_IOKIT 1
#define KERN_SUCCESS 0
#define KERN_ABORTED 14
#define VM_WIMG_WCOMB 1
#define VM_WIMG_IO 2
static void *kernel_map;
static struct { struct { uintptr_t v_baseAddr; } video; } PE_state;
static uint64_t midr;
static uint64_t mock_midr(void) { return midr; }
#define __builtin_arm_rsr64(s) mock_midr()
static bool PE_parse_boot_argn(const char *,void *,size_t);
static bool lck_mtx_try_lock(lck_mtx_t *);
static void lck_mtx_unlock(lck_mtx_t *);
static void delay_for_interval(uint32_t,uint32_t);
static int kmem_alloc_contig(void*,vm_offset_t*,size_t,size_t,uint64_t,uint64_t,unsigned,unsigned);
static void kmem_free(void*,vm_offset_t,size_t);
static void fa_host_barrier(void);
static void fa_host_flush(vm_offset_t,size_t);
static uint32_t fa_host_read32(vm_offset_t,uint32_t);
static void fa_host_write32(vm_offset_t,uint32_t,uint32_t);
struct smc_regs;
static struct smc_regs fa_host_smc(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t);
'''
TEST = r'''
#define FA_PROVIDER_HOST 1
#include "hakios.adsp_sdm845.c"
static unsigned tests, writes, maps, unmaps, allocs, frees, flushes, smcs, elapsed;
static bool isolated, rsc_ack, qmp_ack, remote_boot, no_ack, fatal, wdog, cancel_run, irq_unclaimed;
static bool ddr_present, detach_latch;
static uint32_t ddr_value, control_observed;
static unsigned ignore_control;
static bool fail_alloc, bad_contig, map_fail, secure_fail, transport_fail, irq_attach_fail, irq_detach_fail;
static const char *conflict;
static unsigned busy_smc, interrupted_smc, lock_owner, incoming;
static uint8_t *sm, *mutexmem, *apcs, *qbox, *cmd, *rsc, *gic, *dsp, *meta;
static void *dsp_guard;
static void (*irq_handler)(void *, uint32_t);
static void *irq_context;
static const uint32_t part_base=0x1000, part_size=0x10000;
unsigned long gPhysBase;
lck_mtx_t hakios_aop_mailbox_lock, hakios_smem_alloc_lock, hakios_rsc_lock;
#define T(x) do { ++tests; if(!(x)){fprintf(stderr,"provider line %d: %s\n",__LINE__,#x);abort();} } while(0)
static uint32_t get(const uint8_t*p,unsigned off){return hakios_adsp_le32(p+off);}
static void set(uint8_t*p,unsigned off,uint32_t n){for(unsigned i=0;i<4;i++)p[off+i]=(uint8_t)(n>>(8*i));}
kern_return_t gic_v3_spi_attach_bounded(uint32_t id,bool edge,void(*fn)(void*,uint32_t),void*ctx,uint32_t us){
    assert(id==WDOG_ID&&edge&&fn&&!irq_handler&&us==100000&&ctx==&hw);if(irq_unclaimed)return 6;irq_handler=fn;irq_context=ctx;
    if(irq_attach_fail)return KERN_ABORTED;
    set(gic,0x100+4*(id/32),1u<<(id%32));return 0;
}
kern_return_t gic_v3_spi_detach_bounded(uint32_t id,void*ctx,uint32_t us){assert(id==WDOG_ID&&irq_handler&&ctx==irq_context&&us==100000);if(irq_detach_fail)return 1;if(detach_latch)irq_handler(irq_context,id);irq_handler=NULL;irq_context=NULL;set(gic,0x100+4*(id/32),0);set(gic,0x200+4*(id/32),0);return 0;}
static void fa_host_barrier(void) {}
static void fa_host_flush(vm_offset_t p,size_t n){assert(p==(uintptr_t)meta&&n==FA_META_SIZE);++flushes;}
static bool lck_mtx_try_lock(lck_mtx_t*l){if(l->held)return false;l->held=true;return true;}
static void lck_mtx_unlock(lck_mtx_t*l){assert(l->held);l->held=false;}
static bool PE_parse_boot_argn(const char*n,void*out,size_t size){
    assert(size==4);uint32_t v=0;
    if(!strcmp(n,"audio_adsp_isolated"))v=isolated;
    else if(!strcmp(n,"ddr")){if(!ddr_present)return false;v=ddr_value;}
    else if(conflict&&!strcmp(n,conflict))v=1;
    else return false;
    memcpy(out,&v,4);return true;
}
static unsigned add_item(unsigned item,const uint8_t*buf,unsigned n){
    unsigned at=get(sm,part_base+12),padded=(n+7)&~7u,h=part_base+at;
    assert(at+16+padded<part_size);set(sm,h,0xa5a5|(item<<16));set(sm,h+4,padded);
    set(sm,h+8,padded-n);set(sm,h+12,0);memcpy(sm+h+16,buf,n);set(sm,part_base+12,at+16+padded);return h+16;
}
static void remote_update(void){
    if(!remote_boot)return;
    uint32_t state=elapsed>=2?FA_READY|FA_HANDOVER:0;
    if(hw.out&&(get(sm,hw.out+36)&1)&&!no_ack)state|=FA_STOP_ACK;
    if(fatal&&elapsed>=4)state|=FA_FATAL;
    if(cancel_run&&elapsed>=4)hakios_adsp_sdm845_cancel();
    if(wdog&&elapsed>=4){assert(irq_handler);irq_handler(irq_context,WDOG_ID);set(gic,0x200+4*(WDOG_ID/32),0);}
    if(incoming)set(sm,incoming+36,state);
}
static void delay_for_interval(uint32_t n,uint32_t scale){assert(scale==NSEC_PER_MSEC);elapsed+=n;assert(elapsed<30000);remote_update();}
static uint32_t fa_host_read32(vm_offset_t base,uint32_t off){
    if(base==(uintptr_t)mutexmem&&off==0x3000)return lock_owner;
    uint32_t value=get((const uint8_t*)base,off);
    if(base==(uintptr_t)rsc&&off==TCS(1)+0x14)control_observed=value;
    return value;
}
static void fa_host_write32(vm_offset_t base,uint32_t off,uint32_t v){
    ++writes;
    if(base==(uintptr_t)mutexmem){
        assert(off==0x3000&&hakios_smem_alloc_lock.held);
        if(v==1){if(!lock_owner)lock_owner=1;}
        else {assert(!v&&lock_owner==1);lock_owner=0;}
        return;
    }
    if(base==(uintptr_t)rsc){
        assert(hakios_rsc_lock.held&&off<RSC_BYTES);
        if(off==0xd08){set(rsc,0xd04,get(rsc,0xd04)&~v);return;}
        if(off==TCS(1)+0x14){
            uint32_t old=get(rsc,off);
            if((old&(1u<<24))&&!(v&(1u<<24))){assert((v&(1u<<16))==(old&(1u<<16)));if(ignore_control==1)return;}
            if((old&(1u<<16))&&!(v&(1u<<16))){assert(!(old&(1u<<24))&&control_observed==old);if(ignore_control==2)return;}
            if(!(old&(1u<<16))&&(v&(1u<<16))&&ignore_control==3)return;
        }
        set(rsc,off,v);
        if(off==TCS(1)+0x14&&(v&(1u<<24))&&rsc_ack)set(rsc,0xd04,get(rsc,0xd04)|2);
        return;
    }
    if(base==(uintptr_t)qbox)assert(hakios_aop_mailbox_lock.held&&off<FA_QMP_SIZE);
    if(base==(uintptr_t)sm)assert(off<SMEM_BYTES);
    if(base==(uintptr_t)apcs){
        assert(off==FA_APCS_OFFSET);
        if(v==FA_APCS_QMP){
            assert(hakios_aop_mailbox_lock.held);
            if(qmp_ack){set(qbox,0x28,0xffff);set(qbox,0x14,0xffff);set(qbox,0x30,0xffff);set(qbox,0x100,0);}
        }else{assert(v==FA_APCS_SMP);remote_update();}
    }
    set((uint8_t*)base,off,v);
}
vm_offset_t ml_io_map_unmappable(vm_offset_t pa,vm_size_t n,unsigned flags){
    ++maps;if(map_fail)return 0;
    if(pa==SMEM_PA){assert(n==SMEM_BYTES&&flags==VM_WIMG_WCOMB);return(uintptr_t)sm;}
    if(pa==0x01f40000){assert(n==0x8000);return(uintptr_t)mutexmem;}
    if(pa==FA_APCS_BASE){assert(n==0x1000);return(uintptr_t)apcs;}
    if(pa==FA_QMP_BASE){assert(n==FA_QMP_SIZE);return(uintptr_t)qbox;}
    if(pa==CMD_PA){assert(n==CMD_BYTES);return(uintptr_t)cmd;}
    if(pa==RSC_PA){assert(n==RSC_BYTES);return(uintptr_t)rsc;}
    if(pa==GIC_PA){assert(n==GIC_BYTES);return(uintptr_t)gic;}
    if(pa==HAKIOS_ADSP_BASE){assert(n==HAKIOS_ADSP_SIZE&&flags==VM_WIMG_WCOMB);return(uintptr_t)dsp;}
    if(pa==0xa1000000){assert(n==FA_META_SIZE&&flags==VM_WIMG_WCOMB&&flushes);return(uintptr_t)meta;}
    abort();
}
void ml_io_unmap(vm_offset_t p,vm_size_t n){assert(p&&n);++unmaps;}
uint64_t kvtophys(vm_offset_t p){assert(p>=(uintptr_t)meta&&p<(uintptr_t)meta+FA_META_SIZE);return 0xa1000000+(p-(uintptr_t)meta)+(bad_contig&&p!=(uintptr_t)meta?4096:0);}
static int kmem_alloc_contig(void*map,vm_offset_t*out,size_t size,size_t mask,uint64_t a,uint64_t b,unsigned flags,unsigned tag){
    (void)map;assert(size==FA_META_SIZE&&mask==FA_META_SIZE-1&&!a&&!b&&flags==7&&tag==1);++allocs;
    if(fail_alloc)return 1;*out=(uintptr_t)meta;memset(meta,0,size);return 0;
}
static void kmem_free(void*map,vm_offset_t p,size_t size){(void)map;assert(p==(uintptr_t)meta&&size==FA_META_SIZE);++frees;}
static struct smc_regs fa_host_smc(uint64_t fn,uint64_t info,uint64_t id,uint64_t addr,uint64_t size,uint64_t continuation){
    ++smcs;assert(fa_scm_lock.held&&id==1);
    if(interrupted_smc){interrupted_smc--;if(fn==1)assert(continuation==0x55);return(struct smc_regs){1,0,0x55};}
    if(busy_smc){busy_smc--;return(struct smc_regs){(uint64_t)-12,0,0};}
    if(transport_fail)return(struct smc_regs){(uint64_t)-4,0,0};
    if(secure_fail)return(struct smc_regs){0,9,0};
    if(fn==1){assert(continuation==0x55);return(struct smc_regs){0,0,0};}
    if(fn==0x42000201){assert(info==0x82&&addr==0xa1000000&&!size);}
    else if(fn==0x42000202){assert(info==3&&addr==HAKIOS_ADSP_BASE&&size<=HAKIOS_ADSP_SIZE);}
    else if(fn==0x42000205){
        assert(info==1&&!addr&&!size);uint8_t b[FA_SMP_SIZE]={0};
        set(b,0,0x504d5324);set(b,4,0x101);set(b,8,2);set(b,12,16|(1u<<16));memcpy(b+20,"slave-kernel",13);
        incoming=add_item(443,b,sizeof(b));remote_boot=true;remote_update();
    } else {assert(fn==0x42000206&&info==1&&!addr&&!size);remote_boot=false;}
    return(struct smc_regs){0,0,0};
}
static void reset(void){
    hw=(struct native_adsp){0};native_once=cancel_requested=0;
    hakios_aop_mailbox_lock=hakios_smem_alloc_lock=hakios_rsc_lock=fa_scm_lock=(lck_mtx_t){0};
    writes=maps=unmaps=allocs=frees=flushes=smcs=elapsed=0;incoming=0;irq_handler=NULL;irq_context=NULL;
    isolated=rsc_ack=qmp_ack=ddr_present=true;remote_boot=no_ack=fatal=wdog=cancel_run=irq_unclaimed=detach_latch=false;
    ddr_value=control_observed=ignore_control=0;
    fail_alloc=bad_contig=map_fail=secure_fail=transport_fail=irq_attach_fail=irq_detach_fail=false;
    conflict=NULL;busy_smc=interrupted_smc=lock_owner=0;
    gPhysBase=0xa0000000;midr=0x517f803c;PE_state.video.v_baseAddr=0x9d400000;
    memset(sm,0,SMEM_BYTES);memset(mutexmem,0,0x8000);memset(apcs,0,0x1000);memset(qbox,0,FA_QMP_SIZE);
    memset(cmd,0,CMD_BYTES);memset(rsc,0,RSC_BYTES);memset(gic,0,GIC_BYTES);memset(dsp,0xcc,HAKIOS_ADSP_SIZE);memset(meta,0xdd,FA_META_SIZE);
    set(sm,SMEM_TOC,0x434f5424);set(sm,SMEM_TOC+4,1);set(sm,SMEM_TOC+8,1);
    set(sm,SMEM_TOC+32,part_base);set(sm,SMEM_TOC+36,part_size);set(sm,SMEM_TOC+44,2u<<16);set(sm,SMEM_TOC+48,64);
    set(sm,part_base,0x54525024);set(sm,part_base+4,2u<<16);set(sm,part_base+8,part_size);set(sm,part_base+12,32);set(sm,part_base+16,part_size);
    set(qbox,0,0x4d41494c);set(qbox,4,1);set(qbox,0x0c,0xffff);set(qbox,0x34,68);set(qbox,0x38,0x100);
    set(cmd,0,1);set(cmd,4,0x0c0330db);set(cmd,8,3);set(cmd,12,1u<<16);memcpy(cmd+144,"xo.lvl",7);set(cmd,160,0x30000);
    set(rsc,0,0x20700);set(rsc,0x0c,(16u<<27)|(9u<<12));set(rsc,TCS(1)+0x18,1);
}
static void claim_ok(void){T(!native_claim(&hw));T(hw.claimed);T(!writes);}
static void make_out(void){uint8_t b[FA_SMP_SIZE]={0};set(b,0,0x504d5324);set(b,4,0x101);set(b,8,2u<<16);set(b,12,16|(1u<<16));memcpy(b+20,"master-kernel",14);T(!native_create(&hw,2,429,b,sizeof(b)));}
static uint8_t fw[1024];
static void fixture(void){
    memset(fw,0,sizeof(fw));memcpy(fw,"\177ELF\1\1\1",7);fw[16]=2;fw[18]=164;fw[20]=1;set(fw,28,52);fw[40]=52;fw[42]=32;fw[44]=3;
    set(fw,52+16,148);set(fw,84+4,256);set(fw,84+12,0xdead0000);set(fw,84+16,32);set(fw,84+24,0x02000000);
    set(fw,116,1);set(fw,116+4,512);set(fw,116+12,HAKIOS_ADSP_BASE);set(fw,116+16,9);set(fw,116+20,17);memset(fw+256,0xa1,32);memset(fw+512,0xb2,9);
}
static void tests_claim(void){
    reset();isolated=false;T(native_claim(&hw)==FA_COLD);T(!maps&&!writes);
    reset();ddr_present=false;T(native_claim(&hw)==FA_COLD);T(!maps&&!writes&&!smcs);
    const uint32_t bad_ddr[]={1,2,UINT32_MAX};for(unsigned i=0;i<3;i++){reset();ddr_value=bad_ddr[i];T(native_claim(&hw)==FA_COLD);T(!maps&&!writes&&!smcs);}
    const char*bad[]={"mi8rp_step","mi8rp_hold","wifi_station","wifi_wcn","modem","modem_step","wcn3990","adsp","adsp_step","gpu","cpufreq","touchscreen","camera","cam","cam_power","cam_raw","cam_baseline","cam_isolated","audio_probe","ufs","suspend"};
    for(unsigned i=0;i<sizeof(bad)/sizeof(bad[0]);i++){reset();conflict=bad[i];T(native_claim(&hw)==FA_COLD);T(!maps&&!writes);}
    reset();gPhysBase=0x80000000;T(native_claim(&hw)==FA_COLD);T(!maps);
    reset();midr=0x410fd410;T(native_claim(&hw)==FA_COLD);T(!maps);
    reset();map_fail=true;T(native_claim(&hw)==FA_IO);T(!writes&&!hw.claimed);
    reset();set(sm,SMEM_TOC+8,UINT32_MAX);T(native_claim(&hw)==FA_PROTOCOL);T(!writes&&unmaps==7);
    reset();set(sm,part_base+12,part_size+8);T(native_claim(&hw)==FA_PROTOCOL);T(!writes);
    reset();set(sm,SMEM_TOC+32,UINT32_MAX-7);T(native_claim(&hw)==FA_PROTOCOL);T(!writes);
    reset();set(gic,0x100+4*(WDOG_ID/32),1u<<(WDOG_ID%32));T(native_claim(&hw)==FA_COLD);T(!writes);
    reset();set(gic,0x200+4*(WDOG_ID/32),1u<<(WDOG_ID%32));T(native_claim(&hw)==FA_COLD);T(!writes);
    const unsigned stale[]={429,443,478,479};uint8_t z[8]={0};
    for(unsigned i=0;i<4;i++){reset();add_item(stale[i],z,sizeof(z));T(native_claim(&hw)==FA_COLD);T(!writes);}
    reset();claim_ok();native_release(&hw);T(native_claim(&hw)==FA_BUSY);T(!writes);
}
static void tests_smem(void){
    reset();claim_ok();make_out();T(get(sm,hw.out+4)==0x101);T(get(sm,part_base+12)==32+16+344);T(get(sm,part_base+32+8)==4);T(!lock_owner&&!hakios_smem_alloc_lock.held);
    uint8_t b[FA_SMP_SIZE];size_t n=0;T(!native_read(&hw,2,429,b,sizeof(b),&n));T(n==340&&!strcmp((char*)b+20,"master-kernel"));
    T(native_create(&hw,2,429,b,sizeof(b))==FA_COLD);T(!lock_owner);
    T(!native_write(&hw,2,429,36,1));T(get(sm,hw.out+36)==1);T(native_write(&hw,2,443,36,1)==FA_INVALID);
    reset();claim_ok();lock_owner=2;memset(b,0,sizeof(b));T(native_create(&hw,2,429,b,sizeof(b))==FA_BUSY);T(lock_owner==2&&!hakios_smem_alloc_lock.held);T(get(sm,part_base+12)==32);T(elapsed==100);
    reset();claim_ok();hakios_smem_alloc_lock.held=true;T(native_create(&hw,2,429,b,sizeof(b))==FA_BUSY);T(!writes&&elapsed==100);hakios_smem_alloc_lock.held=false;
    reset();claim_ok();set(sm,part_base+32,0xa5a5|(500u<<16));set(sm,part_base+36,UINT32_MAX);set(sm,part_base+12,56);T(native_read(&hw,2,429,b,sizeof(b),&n)==FA_PROTOCOL);T(!writes);
    /* Valid cached item walking backwards, and malformed padding rejection. */
    reset();claim_ok();unsigned h=part_base+part_size-64;set(sm,h,0xa5a5|(423u<<16));set(sm,h+4,64);set(sm,h+8,60);memcpy(sm+h-64,"why",4);set(sm,part_base+16,part_size-128);
    T(!native_read(&hw,2,423,b,sizeof(b),&n));T(n==4&&!strcmp((char*)b,"why"));set(sm,h+8,65);T(native_read(&hw,2,423,b,sizeof(b),&n)==FA_PROTOCOL);
}
static void tests_xo(void){
    reset();claim_ok();set(rsc,0,0x10100);set(rsc,0xc,0x80008104);T(!native_xo(&hw,true));T(!native_xo(&hw,false)&&hw.kernel_ao&&!hw.adsp_ticket);
    reset();claim_ok();set(rsc,0,0);T(native_xo(&hw,true)==FA_PROTOCOL&&!writes);
    reset();claim_ok();T(!native_xo(&hw,true));T(hw.adsp_ticket&&hw.kernel_ao&&!hw.kernel_ao_uncertain);T(hw.sleep_tcs==2&&hw.wake_tcs==5);
    T(get(rsc,TCS(2)+0x38)==3&&get(rsc,TCS(5)+0x38)==3);T(!get(rsc,TCS(1)+0x1c)&&!get(rsc,0xd00));
    T(!native_xo(&hw,false));T(!hw.adsp_ticket&&hw.kernel_ao);T(get(rsc,TCS(2)+0x38)==0&&get(rsc,TCS(5)+0x38)==3);T(hakios_adsp_sdm845_resources()==17);
    reset();claim_ok();set(rsc,TCS(2)+0x1c,1);set(rsc,TCS(2)+0x34,0x12340);set(rsc,TCS(2)+0x38,0x777);T(!native_xo(&hw,true));T(hw.sleep_tcs==3);T(get(rsc,TCS(2)+0x38)==0x777);
    reset();claim_ok();for(unsigned t=2;t<5;t++){set(rsc,TCS(t)+0x1c,1);set(rsc,TCS(t)+0x34,0x12340);}T(native_xo(&hw,true)==FA_BUSY);T(!writes);
    reset();claim_ok();set(rsc,TCS(5)+0x1c,1);set(rsc,TCS(5)+0x34,0x30000);T(native_xo(&hw,true)==FA_BUSY);T(!writes);
    reset();claim_ok();set(rsc,TCS(1)+0x1c,1);T(native_xo(&hw,true)==FA_BUSY);T(!writes);
    reset();claim_ok();set(cmd,160,0x40000);T(native_xo(&hw,true)==FA_PROTOCOL);T(!writes);
    reset();claim_ok();set(cmd,8,0xffff0003);T(native_xo(&hw,true)==FA_ABSENT||!hw.xo_tables);T(!writes);
    reset();claim_ok();rsc_ack=false;T(native_xo(&hw,true)==FA_TIMEOUT);T(hw.rsc_inflight&&hw.adsp_ticket&&hw.kernel_ao_uncertain);T(get(rsc,TCS(1)+0x1c)==1);
    T(native_xo(&hw,false)==FA_TIMEOUT);T(hw.adsp_ticket&&hw.rsc_inflight);set(rsc,0xd04,2);rsc_ack=true;T(!native_xo(&hw,false));T(!hw.adsp_ticket&&!hw.rsc_inflight&&hw.kernel_ao);
    for(unsigned ignore=1;ignore<=3;ignore++){
        reset();claim_ok();ignore_control=ignore;T(native_xo(&hw,true)==FA_TIMEOUT);
        T(hw.rsc_inflight&&hw.adsp_ticket&&hw.kernel_ao_uncertain);
        T(get(rsc,TCS(1)+0x1c)==1&&(get(rsc,0xd00)&2));
        if(ignore==1)T((get(rsc,TCS(1)+0x14)&((1u<<24)|(1u<<16)))==((1u<<24)|(1u<<16))&&(get(rsc,0xd04)&2));
        if(ignore==2)T(get(rsc,TCS(1)+0x14)==(1u<<16)&&(get(rsc,0xd04)&2));
        if(ignore==3)T(!get(rsc,TCS(1)+0x14)&&!(get(rsc,0xd04)&2));
    }
}
static void expect_refusal(const char *why,uint64_t detail){
    uint64_t actual=UINT64_MAX;const char *reason=hakios_adsp_sdm845_refusal(&actual);
    T(reason&&!strcmp(reason,why)&&actual==detail);
}
static void tests_xo_refusals(void){
    reset();claim_ok();hakios_rsc_lock.held=true;
    T(native_xo(&hw,true)==FA_BUSY&&!writes&&elapsed==100);
    expect_refusal("RSC mutex acquisition",0);hakios_rsc_lock.held=false;
    for(unsigned t=0;t<8;t++)for(unsigned c=0;c<16;c++){
        reset();claim_ok();unsigned off=TCS(t)+0x34+20*c;
        set(rsc,TCS(t)+0x1c,1u<<c);set(rsc,off,0x30000);
        T(native_xo(&hw,true)==FA_BUSY&&!writes&&!hw.xo_tables&&!hw.adsp_ticket);
        expect_refusal("RSC preexisting XO command",(uint64_t)off<<32|0x30000);
        T(!native_xo(&hw,false)&&!writes);
        expect_refusal("RSC preexisting XO command",(uint64_t)off<<32|0x30000);
    }
    const unsigned off[]={TCS(1)+0x1c,TCS(1)+0x14,TCS(1)+0x18,0xd00};
    const unsigned val[]={1,1u<<16,0,2};
    for(unsigned i=0;i<4;i++){
        reset();claim_ok();set(rsc,off[i],val[i]);
        T(native_xo(&hw,true)==FA_BUSY&&!writes&&!hw.xo_tables);
        expect_refusal(i==3?"RSC active TCS IRQ owned":"RSC active TCS not idle",(uint64_t)off[i]<<32|val[i]);
    }
    reset();claim_ok();unsigned irq_off=0x100+4*(RSC_IRQ_ID/32),irq_mask=1u<<(RSC_IRQ_ID%32);
    set(gic,irq_off,irq_mask);T(native_xo(&hw,true)==FA_BUSY&&!writes);
    expect_refusal("RSC GIC IRQ enabled",(uint64_t)irq_off<<32|irq_mask);
    for(unsigned wake=0;wake<2;wake++){
        reset();claim_ok();for(unsigned t=wake?5:2;t<(wake?8:5);t++)set(rsc,TCS(t)+0x14,1u<<16);
        T(native_xo(&hw,true)==FA_BUSY&&!writes);
        expect_refusal("RSC no empty sleep/wake TCS (indices)",wake?((uint64_t)2<<32|UINT32_MAX):((uint64_t)UINT32_MAX<<32|5));
    }
    reset();claim_ok();set(rsc,0xc,(1u<<27)|(9u<<12));set(rsc,TCS(3)+0x1c,2);
    T(native_xo(&hw,true)==FA_PROTOCOL&&!writes);
    expect_refusal("RSC TCS enable exceeds command count",(uint64_t)(TCS(3)+0x1c)<<32|2);
    reset();fixture();set(rsc,TCS(5)+0x1c,1);set(rsc,TCS(5)+0x34,0x30000);
    struct fa_session s={0};T(fa_adsp_run(&s,hakios_adsp_sdm845_provider(),fw,sizeof(fw),2,8)==FA_BUSY);
    T(s.report.phase==FA_DONE&&s.report.events==0xf400&&!smcs&&!hakios_adsp_sdm845_resources());
    expect_refusal("RSC preexisting XO command",(uint64_t)(TCS(5)+0x34)<<32|0x30000);
}
static void tests_memory_scm(void){
    reset();claim_ok();struct fa_memory m={0};T(!native_memory(&hw,&m));T(flushes==1&&m.metadata_pa==0xa1000000);T(!native_sync(&hw,&m));
    struct fa_pas_result r=native_pas(&hw,FA_INIT,1,m.metadata_pa,7452);T(!r.transport&&!r.secure);T(smcs==1);
    busy_smc=2;r=native_pas(&hw,FA_MEM,1,HAKIOS_ADSP_BASE,HAKIOS_ADSP_SIZE);T(!r.transport&&elapsed==60&&smcs==4);
    interrupted_smc=2;r=native_pas(&hw,FA_SHUTDOWN,1,0,0);T(!r.transport&&smcs==7);
    secure_fail=true;r=native_pas(&hw,FA_AUTH,1,0,0);T(!r.transport&&r.secure==9);secure_fail=false;
    interrupted_smc=101;r=native_pas(&hw,FA_SHUTDOWN,1,0,0);T(r.transport==1&&!fa_scm_lock.held);
    T(!native_free(&hw,&m));T(frees==1&&!hw.cached_meta&&!hw.dsp);
    reset();claim_ok();irq_unclaimed=true;T(native_memory(&hw,&m)==FA_IO);T(!hw.irq_uncertain&&!irq_handler&&!smcs&&frees==1);T(!native_release(&hw));
    reset();claim_ok();irq_attach_fail=true;T(native_memory(&hw,&m)==FA_IO);T(!smcs&&frees==1&&!hw.irq_uncertain&&!irq_handler);T(!native_release(&hw));
    reset();claim_ok();irq_attach_fail=irq_detach_fail=true;T(native_memory(&hw,&m)==FA_IO);T(!smcs&&frees==1&&hw.irq_uncertain&&irq_handler);T(native_release(&hw)==FA_UNCLEAN&&hw.claimed);
    reset();claim_ok();T(!native_memory(&hw,&m));irq_detach_fail=true;T(native_free(&hw,&m)==FA_UNCLEAN);T(!frees&&hw.cached_meta&&hw.irq_uncertain);T(native_release(&hw)==FA_UNCLEAN);
    reset();claim_ok();bad_contig=true;T(native_memory(&hw,&m)==FA_IO);T(frees==1&&!flushes);
    reset();claim_ok();fail_alloc=true;T(native_memory(&hw,&m)==FA_IO);T(!frees&&!flushes);
}
static void tests_complete(void){
    fixture();
    for(unsigned scenario=0;scenario<11;scenario++){
        reset();struct fa_session s={0};if(scenario==1)no_ack=true;if(scenario==2)fatal=true;if(scenario==3)wdog=true;if(scenario==4)qmp_ack=false;if(scenario==5)rsc_ack=false;if(scenario==6)secure_fail=true;
        if(scenario==7)irq_detach_fail=true;
        if(scenario==8)irq_attach_fail=irq_detach_fail=true;
        if(scenario==9)cancel_run=true;
        if(scenario==10)detach_latch=true;
        int e=fa_adsp_run(&s,hakios_adsp_sdm845_provider(),fw,sizeof(fw),2,8);
        if(!scenario){T(!e);T(s.report.events&FA_E_CLEAN);T((s.report.events&(FA_E_INIT|FA_E_AUTH|FA_E_READY|FA_E_HANDOVER|FA_E_STOP_ACK|FA_E_SHUTDOWN))==(FA_E_INIT|FA_E_AUTH|FA_E_READY|FA_E_HANDOVER|FA_E_STOP_ACK|FA_E_SHUTDOWN));T(hakios_adsp_sdm845_resources()==1);T(!remote_boot&&frees==1);}
        else {T(e);T(!(s.report.events&FA_E_CLEAN));if(scenario==2||scenario==3)T(s.report.events&FA_E_FATAL);if(scenario>=4&&scenario<=8)T(s.report.phase==FA_QUARANTINED);}
        if(scenario<4)T(dsp[0]==0xb2&&dsp[8]==0xb2&&dsp[9]==0&&dsp[16]==0&&dsp[17]==0xcc);
        if(scenario==6)T(hw.claimed&&hw.cached_meta&&!frees); /* uncertain PAS shutdown retains metadata */
        if(scenario==7)T(hw.claimed&&hw.cached_meta&&!frees&&s.report.memory_error&&hw.irq_uncertain);
        if(scenario==8)T(hw.claimed&&!hw.cached_meta&&frees==1&&!smcs&&s.report.lease_error&&hw.irq_uncertain);
        if(scenario==9)T(s.report.phase==FA_DONE&&(s.report.events&FA_E_STOP_ACK)&&!(s.report.events&FA_E_FATAL)&&!hw.claimed&&frees==1);
        if(scenario==10){T(e==FA_CRASHED&&s.report.memory_error==FA_CRASHED&&s.report.phase==FA_QUARANTINED);T((s.report.events&FA_E_FATAL)&&(s.report.events&FA_E_SHUTDOWN)&&(s.report.events&FA_E_STOP_ACK)&&!(s.report.events&FA_E_CLEAN));T(hw.watchdog_latched&&!hw.watchdog_attached&&!hw.irq_uncertain&&hw.cached_meta&&hw.dsp&&hw.claimed&&!frees);T(native_release(&hw)==FA_UNCLEAN);}
    }
}
int main(void){
    sm=calloc(1,SMEM_BYTES);mutexmem=calloc(1,0x8000);apcs=calloc(1,0x1000);qbox=calloc(1,FA_QMP_SIZE);cmd=calloc(1,CMD_BYTES);rsc=calloc(1,RSC_BYTES);gic=calloc(1,GIC_BYTES);meta=calloc(1,FA_META_SIZE);
    dsp_guard=mmap(NULL,HAKIOS_ADSP_SIZE+8192,PROT_NONE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);assert(dsp_guard!=MAP_FAILED);dsp=(uint8_t*)dsp_guard+4096;assert(!mprotect(dsp,HAKIOS_ADSP_SIZE,PROT_READ|PROT_WRITE));
    tests_claim();tests_smem();tests_xo();tests_xo_refusals();tests_memory_scm();tests_complete();
    printf("Native SDM845 provider: %u assertions passed; actual C SMEM/QMP/XO/SCM dispatch + full lifecycle, FAKE hardware only\n",tests);
    free(sm);free(mutexmem);free(apcs);free(qbox);free(cmd);free(rsc);free(gic);free(meta);assert(!munmap(dsp_guard,HAKIOS_ADSP_SIZE+8192));
}
'''


ARCH_HEADER = r'''
#ifndef AUDIO_ARCH_CONTRACT_H
#define AUDIO_ARCH_CONTRACT_H
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef int kern_return_t;
typedef struct { unsigned opaque; } lck_mtx_t;
#define LCK_GRP_DECLARE(n,s) int n
#define LCK_MTX_DECLARE(n,g) lck_mtx_t n
#define NSEC_PER_MSEC 1000000u
#define PAGE_SIZE 16384u
#define KMA_KOBJECT 1
#define KMA_ZERO 2
#define KMA_DATA 4
#define VM_KERN_MEMORY_IOKIT 1
#define KERN_SUCCESS 0
#define KERN_ABORTED 14
#define VM_WIMG_WCOMB 1
#define VM_WIMG_IO 2
extern void *kernel_map;
extern struct { struct { uintptr_t v_baseAddr; } video; } PE_state;
extern bool PE_parse_boot_argn(const char *,void *,size_t);
extern bool lck_mtx_try_lock(lck_mtx_t *);
extern void lck_mtx_unlock(lck_mtx_t *);
extern void delay_for_interval(uint32_t,uint32_t);
extern int kmem_alloc_contig(void*,vm_offset_t*,size_t,size_t,uint64_t,uint64_t,unsigned,unsigned);
extern void kmem_free(void*,vm_offset_t,size_t);
extern int memcmp(const void*,const void*,size_t);
#endif
'''


def main():
    with tempfile.TemporaryDirectory(prefix='audio-provider-host-') as temp:
        tmp = Path(temp)
        (tmp / 'sys').mkdir()
        (tmp / 'sys/hakios.adsp_image.h').write_text((ROOT / 'xnu/files/bsd/sys/hakios.adsp_image.h').read_text(), encoding='utf-8')
        (tmp / 'audio-provider-host.h').write_text(HEADER, encoding='utf-8')
        src, exe = tmp / 'test.c', tmp / 'test'
        src.write_text(TEST, encoding='utf-8')
        subprocess.run([os.environ.get('CC', 'clang'), '-std=gnu11', '-Wall', '-Wextra', '-Werror',
                        '-Wno-unused-variable', '-O1', '-g', '-fsanitize=address,undefined',
                        '-fno-sanitize-recover=all', '-fno-omit-frame-pointer', '-I', str(tmp), '-I', str(AUDIO),
                        str(src), str(AUDIO / 'hakios.adsp_lifecycle.c'), '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True, env=dict(os.environ,
                       ASAN_OPTIONS='detect_leaks=1:halt_on_error=1', UBSAN_OPTIONS='halt_on_error=1:print_stacktrace=1'))
        # Compile the actual non-HOST branches, including SMC, DSB/DMB, cache
        # maintenance and MIDR. Kernel declarations are a minimal contract,
        # NOT a claim of full XNU link/SDK validation. No shared kernel build.
        (tmp / 'kernel-contract.h').write_text(ARCH_HEADER, encoding='utf-8')
        for name in ('kern/clock.h', 'kern/locks.h', 'libkern/libkern.h', 'mach/mach_types.h',
                     'mach/vm_param.h', 'machine/machine_routines.h', 'pexpert/pexpert.h',
                     'vm/vm_kern.h', 'vm/pmap.h'):
            p = tmp / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('#include "kernel-contract.h"\n', encoding='utf-8')
        for source in ('hakios.adsp_sdm845.c', 'hakios.adsp_lifecycle.c'):
            subprocess.run([os.environ.get('CC', 'clang'), '-target', 'aarch64-none-elf',
                            '-ffreestanding', '-std=gnu11', '-O1', '-Wall', '-Wextra', '-Werror',
                            '-Wno-unused-variable', '-I', str(tmp), '-I', str(AUDIO), '-c',
                            str(AUDIO / source), '-o', str(tmp / (source + '.o'))], check=True)
        print('AArch64 non-host provider/core object compile passed (minimal kernel declarations; NOT full XNU build)')


if __name__ == '__main__':
    main()
