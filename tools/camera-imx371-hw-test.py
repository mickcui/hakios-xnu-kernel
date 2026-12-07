#!/usr/bin/env python3
"""Compile real physical provider + protocol components against host-only hardware model.
No phone, firmware execution, shared kernel build, or synthetic production frames.
Run with python3 -I on Linux/WSL. ASan/UBSan; temporary isolated build is removed.
"""
from pathlib import Path
import os
import subprocess
import struct
import tempfile
ROOT=Path(__file__).resolve().parents[1]
DIR=ROOT/'devices/fajita/drivers/camera'
STUB=r'''
#ifndef FC_HOST_STUB
#define FC_HOST_STUB
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#define __printflike(a,b) __attribute__((format(printf,a,b)))
#define NSEC_PER_USEC 1000u
#define PAGE_SIZE 16384u
#define PAGE_MASK (PAGE_SIZE-1)
#define round_page(n) (((n)+PAGE_MASK)&~(size_t)PAGE_MASK)
#define KMA_KOBJECT 1
#define KMA_ZERO 2
#define KMA_DATA 4
#define VM_KERN_MEMORY_IOKIT 0
#define KERN_SUCCESS 0
typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef int lck_mtx_t;
typedef int thread_t;
typedef int wait_result_t;
typedef int kern_return_t;
int kernel_thread_start(void (*)(void *,wait_result_t),void *,thread_t *);
void thread_deallocate(thread_t);
thread_t current_thread(void);
extern int kernel_map;
extern struct fc_pe_state {struct {uintptr_t v_baseAddr;}video;} PE_state;
int PE_parse_boot_argn(const char *,void *,int);
uint64_t host_midr(void);
#define __builtin_arm_rsr64(x) host_midr()
void delay_for_interval(uint32_t,uint32_t);
uint64_t mach_absolute_time(void);
void absolutetime_to_nanoseconds(uint64_t,uint64_t *);
void lck_mtx_lock(lck_mtx_t *);
int lck_mtx_try_lock(lck_mtx_t *);
void lck_mtx_unlock(lck_mtx_t *);
int kmem_alloc_contig(int,vm_offset_t *,vm_size_t,uintptr_t,int,int,int,int);
void kmem_free(int,vm_offset_t,vm_size_t);
#endif
'''
TEST=r'''
#include <assert.h>
#include <stdlib.h>
#include <pthread.h>
#include "host.h"
#include "hakios.camera_imx371_hw.c"
int kernel_map;
uint64_t loader_recording[3];
lck_mtx_t hakios_rsc_lock,hakios_smmu_lock;
struct fc_pe_state PE_state;
static const char *argnames[]={"cam","cam_power","cam_raw","cam_fake","cam_baseline","cam_isolated","gpu","touchscreen","wifi","modem","adsp","sound","haptic","ddr","adreno","display_probe","wcn3990","wifi_wcn","mi8rp_step","modem_step","adsp_step","cam_after","audio_adsp","cpufreq"};
static uint32_t args[HN(argnames)],present;
static unsigned arg_index(const char *name) {
    for(unsigned i=0;i<HN(argnames);++i)if(!strcmp(argnames[i],name))return i;
    abort();
}
static uint64_t midr;
static uint32_t *memory[H_BLOCKS];
static unsigned maps,reads,writes,calls,fail_at,fail_map,fail_alloc,alloc_calls;
static unsigned lock_rsc,lock_smmu,rsc_votes,streamed,quieted,completed,freed,case_count;
static unsigned fault_kind,bad_db,pll_timeout,rsc_timeout,stop_timeout,cancel_at,lock_busy,stream_call;
static unsigned inherited_kind,bind_trans,smmu_writes,thread_fail,thread_starts,deallocated;
static unsigned smmu_failure_mode,smmu_failure_hits,smmu_bypass_writes;
static unsigned health_checks,health_fail_at;
static uint64_t elapsed;
uint64_t mach_absolute_time(void){return UINT64_C(1000000000)+elapsed*1000;}
void absolutetime_to_nanoseconds(uint64_t t,uint64_t *out){*out=t;}
static void health_seed(void){
    uint64_t n=hakios_health_now_ns();
    hakios_health_battery_publish(n,80,30000,0);
    hakios_health_thermal_publish(n,HAKIOS_HEALTH_SOURCE_TSENS_SDM845,
        HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,40000);
}
static uint32_t sensor[65536],queue_words[2][4],queue_count[2],exec[2],read_level;
static uint32_t cci_clear,irq_old[5],orig_smr[16],orig_s2cr[16];
static char logs[8192];static size_t loglen;
static struct {void *ptr;size_t size;uint64_t pa;} allocations[3];
static struct fajita_raw_frame frame;
static unsigned provider_faults[2048],fault_count;
static pthread_mutex_t event_lock=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t event_cv=PTHREAD_COND_INITIALIZER;
static pthread_t controller,operation_thread,kernel_worker;
static unsigned pause_target,pause_seen,pause_released,auto_release,stop_waited,op_joinable,kernel_joinable;
static unsigned operation;
static int operation_rc;
static void (*kernel_fn)(void *,wait_result_t);
static void *kernel_arg;
static void join_kernel(void){if(kernel_joinable){assert(!pthread_join(kernel_worker,NULL));kernel_joinable=0;}}
static void release_join(void){
    assert(!pthread_mutex_lock(&event_lock));pause_released=1;assert(!pthread_cond_broadcast(&event_cv));
    assert(!pthread_mutex_unlock(&event_lock));
    if(op_joinable){assert(!pthread_join(operation_thread,NULL));op_joinable=0;}
    join_kernel();
}
void fc_test_event(unsigned event){
    if(event==H_TEST_HEALTH_CHECK && ++health_checks==health_fail_at)
        hakios_health_thermal_invalidate();
    assert(!pthread_mutex_lock(&event_lock));
    if(pause_target==event&&!pause_seen){pause_seen=1;assert(!pthread_cond_broadcast(&event_cv));
        while(!pause_released)assert(!pthread_cond_wait(&event_cv,&event_lock));}
    assert(!pthread_mutex_unlock(&event_lock));
}
static void *kernel_runner(void *p){(void)p;kernel_fn(kernel_arg,0);return NULL;}
int kernel_thread_start(void (*fn)(void *,wait_result_t),void *arg,thread_t *out){
    ++thread_starts;if(thread_fail)return 1;
    kernel_fn=fn;kernel_arg=arg;*out=1;
    assert(!pthread_create(&kernel_worker,NULL,kernel_runner,NULL));kernel_joinable=1;return 0;
}
void thread_deallocate(thread_t t){assert(t==1);++deallocated;}
thread_t current_thread(void){return 1;}
kern_return_t thread_terminate(thread_t t){assert(t==1);return 0;}
static void *operation_runner(void *p){
    (void)p;
    if(operation==0)operation_rc=hakios_camera_imx371_capture_hw(&frame);
    else if(operation==1)operation_rc=hakios_camera_imx371_frame_dispose(&frame);
    else {hakios_camera_imx371_init();operation_rc=0;}
    return NULL;
}
static void start_paused(unsigned op,unsigned event){
    operation=op;pause_target=event;pause_seen=pause_released=stop_waited=0;op_joinable=1;
    assert(!pthread_create(&operation_thread,NULL,operation_runner,NULL));
    assert(!pthread_mutex_lock(&event_lock));while(!pause_seen)assert(!pthread_cond_wait(&event_cv,&event_lock));
    assert(!pthread_mutex_unlock(&event_lock));
}
uint64_t host_midr(void){return midr;}
int PE_parse_boot_argn(const char *name,void *v,int len){
    assert(len==4);
    for(unsigned i=0;i<HN(argnames);i++)if(!strcmp(name,argnames[i])){
        if(!(present&(1u<<i)))return 0;*(uint32_t *)v=args[i];return 1;
    }
    return 0;
}
void loader_log_putc(char c){if(loglen+1<sizeof(logs)){logs[loglen++]=c;logs[loglen]=0;}}
void delay_for_interval(uint32_t us,uint32_t scale){
    assert(scale==NSEC_PER_USEC && us<=500000);elapsed+=us;
    if(auto_release&&us==10000&&pthread_equal(pthread_self(),controller)){
        ++stop_waited;auto_release=0;release_join();
    }
}
void lck_mtx_lock(lck_mtx_t *l){
    assert(!lock_rsc&&!lock_smmu);
    if(l==&hakios_rsc_lock)lock_rsc=1;else{assert(l==&hakios_smmu_lock);lock_smmu=1;}
}
int lck_mtx_try_lock(lck_mtx_t *l){
    if((lock_busy==1&&l==&hakios_rsc_lock)||(lock_busy==2&&l==&hakios_smmu_lock))return 0;
    lck_mtx_lock(l);return 1;
}
void lck_mtx_unlock(lck_mtx_t *l){
    if(l==&hakios_rsc_lock){assert(lock_rsc);lock_rsc=0;}else{assert(l==&hakios_smmu_lock&&lock_smmu);lock_smmu=0;}
}
vm_offset_t ml_io_map(vm_offset_t pa,vm_size_t length){
    if(++maps==fail_map)return 0;
    for(unsigned b=0;b<H_BLOCKS;b++)if(pa==(b<FC_CAM_BLOCKS?fajita_cam_phys[b]:extra_pa[b-FC_CAM_BLOCKS])){
        assert(length==span(b));return (uintptr_t)memory[b];
    }
    assert(!"unknown MMIO mapping");return 0;
}
int kmem_alloc_contig(int map,vm_offset_t *p,vm_size_t size,uintptr_t mask,int a,int b,int flags,int tag){
    (void)map;(void)a;(void)b;(void)flags;(void)tag;assert(mask==PAGE_MASK&&!lock_rsc&&!lock_smmu);
    if(++alloc_calls==fail_alloc)return 1;
    unsigned i=0;while(i<HN(allocations)&&allocations[i].ptr)++i;assert(i<HN(allocations));
    fc_test_event(200u+i);
    void *v=aligned_alloc(PAGE_SIZE,size);assert(v);memset(v,0,size);
    allocations[i].ptr=v;allocations[i].size=size;allocations[i].pa=i==0?0xb0000000:i==1?0xa0000000:0xc0000000;
    *p=(uintptr_t)v;return 0;
}
void kmem_free(int map,vm_offset_t p,vm_size_t size){
    (void)map;assert(!hw.smmu.dirty&&!hw.camss.armed);
    for(unsigned i=0;i<HN(allocations);i++)if(allocations[i].ptr==(void *)p){
        assert(size==allocations[i].size);fc_test_event(100u+i);
        free(allocations[i].ptr);allocations[i].ptr=NULL;++freed;return;
    }
    assert(!"freeing unknown allocation");
}
uint64_t kvtophys(vm_offset_t va){
    for(unsigned i=0;i<HN(allocations);i++)if(allocations[i].ptr && va>=(uintptr_t)allocations[i].ptr && va-(uintptr_t)allocations[i].ptr<allocations[i].size)
        return allocations[i].pa+(va-(uintptr_t)allocations[i].ptr);
    assert(!"unknown DMA page");return 0;
}
static int fault(unsigned b){
    ++calls;
    if(cancel_at==calls){unsigned w=writes,r=reads;uint64_t oldtime=elapsed;
        (void)hakios_camera_imx371_panic();assert(writes==w&&reads==r&&elapsed==oldtime);}
    if(!fail_at && b!=H_CCI && b!=FC_APPS_SMMU && fault_count<HN(provider_faults))provider_faults[fault_count++]=calls;
    return fail_at && calls==fail_at;
}
uint32_t fc_test_read(unsigned b,uint32_t off){
    assert(b<H_BLOCKS && off<span(b) && !(off&3));++reads;
    if(fault(b))return UINT32_MAX;
    if(b==H_RSC)assert(lock_rsc);
    if(b==H_CCI){
        if(off==0x304||off==0x404)return queue_count[(off-0x304)/256];
        if(off==0x11c)return read_level;
        if(off==0x118){read_level=0;return 0x00710310;}
    }
    return memory[b][off/4];
}
static int listed(const uint32_t *list,size_t n,uint32_t off){for(size_t i=0;i<n;i++)if(list[i]==off)return 1;return 0;}
static void dma_model(void){
    assert(hw.buffer && hw.smmu.active && hw.camss.armed && rsc_votes==16);
    assert((memory[H_CAMCC][0x403c/4]&1) && (memory[H_EAST][(9*4096+4)/4]&2));
    assert(memory[FC_VFE0][0x2214/4]==BUFFER_IOVA);
    for(unsigned i=0;i<6;i++){
        unsigned n=hw.smmu.smr_index[i];
        assert(memory[FC_APPS_SMMU][(0x800+4*n)/4]&0x80000000);
        assert(memory[FC_APPS_SMMU][(0xc00+4*n)/4]==(0x03000000|hw.smmu.context));
    }
    uint64_t *t=(uint64_t *)hw.tables;
    assert((t[0]&~3ULL)==kvtophys(hw.tables)+4096);
    assert((t[512+256]&~3ULL)==kvtophys(hw.tables)+8192);
    assert((t[1024]&0x000000fffffff000ULL)==kvtophys(hw.buffer));
    if(fault_kind==1)return; /* timeout, no frame */
    unsigned rows=fault_kind==2?3455:3456;
    for(unsigned y=0;y<rows;y++)memset((void *)(hw.buffer+y*5824),y%128,fault_kind==10?8:5820); /* model only */
    if(fault_kind==3)*(unsigned char *)hw.allocation=0;
    memory[FC_VFE0][0x6c/4]|=(1u<<9)|(1u<<27);
    memory[FC_VFE0][0x2060/4]=1;
    memory[FC_CSID0][0x40/4]=0x1200;
    memory[FC_CSID0][0x20/4]=0x3ff; /* informational lane/packet events are NOT errors */
    memory[FC_CSID0][0x378/4]=0x12345678; /* diagnostics, never interpreted as length */
    if(fault_kind==4)memory[FC_CSID0][0x40/4]|=1u<<14;
    if(fault_kind==5)memory[FC_CSID0][0x20/4]|=1u<<19;
    if(fault_kind==6)memory[FC_APPS_SMMU][(hw.smmu.cb_base+0x58)/4]=2;
    if(fault_kind==7)memory[FC_CSID0][0x40/4]&=~(1u<<9); /* SOF alone */
    if(fault_kind==8)memory[FC_VFE0][0x205c/4]=1u<<13;
    if(fault_kind==9)memory[FC_VFE0][0x2060/4]=0; /* CSI EOF alone */
    ++completed;
}
int fc_test_write(unsigned b,uint32_t off,uint32_t v){
    assert(b<H_BLOCKS && off<span(b) && !(off&3));++writes;
    if(fault(b))return FC_IO;
    if(b==H_RSC){
        assert(lock_rsc);
        if(off==0xd08){memory[b][0xd04/4]&=~v;return 0;}
        if(off==0xd14 && (v&(1u<<24))){
            if(!rsc_timeout){
                uint32_t mask=memory[b][0xd1c/4];
                for(unsigned c=0;c<3;c++)if(mask&(1u<<c)){
                    uint32_t addr=memory[b][(0xd34+20*c)/4],data=memory[b][(0xd38+20*c)/4];
                    unsigned resource=rsc_votes/3;
                    if(rsc_votes==15)resource=5;
                    unsigned within=rsc_votes%3;
                    assert(addr==hw.resource[resource]+(resource==5?4:within==0?0:within==1?8:4));
                    assert(data==(resource==5?1:within==0?millivolts[resource]:within==1?modes[resource]:1));
                    assert(memory[b][(0xd30+20*c)/4]==0x10108);
                    memory[b][(0xd3c+20*c)/4]=0x10100;++rsc_votes;
                }
                memory[b][0xd04/4]=1;
            }
        }
    }
    if(b==H_GIC){
        if(off>=0x100 && off<0x180){memory[b][off/4]|=v;return 0;}
        if(off>=0x180 && off<0x200){memory[b][(off-0x80)/4]&=~v;return 0;}
        if(off>=0x280 && off<0x300){memory[b][(off-0x80)/4]&=~v;return 0;}
    }
    if(b==H_CAMCC){
        if(listed(branches,HN(branches),off)||listed(other_camera_gates,HN(other_camera_gates),off))v=(v&~(1u<<31))|((v&1)?0:1u<<31);
        for(unsigned i=0;i<3;i++){
            if(off==pll_base[i])v=(v&~(1u<<31))|((memory[b][(off+0x2c)/4] && !pll_timeout)?1u<<31:0);
            if(off==pll_base[i]+0x2c){
                if(v && !pll_timeout)memory[b][pll_base[i]/4]|=1u<<31;
                else memory[b][pll_base[i]/4]&=~(1u<<31);
            }
        }
        for(unsigned i=0;i<HN(roots);i++)if(off==roots[i].reg)v&=~1u;
        for(unsigned i=0;i<2;i++)if(off==gdsc_reg[i])
            memory[b][(off+4)/4]=(v&1) || !(memory[H_GCC][0xb02c/4]&1) ? 1u<<15 : 1u<<16;
    }
    if(b==H_GCC && (off==0xb008||off==0xb020||off==0xb02c))v=(v&~(1u<<31))|((v&1)?0:1u<<31);
    if(b==FC_APPS_SMMU){
        ++smmu_writes;
        assert(lock_smmu && off>=0x800);
        /* Mode 1 ignores FAULT without QCOM's BYPASS conversion; mode 3
         * models both behaviors. Neither model attests the phone firmware. */
        if((smmu_failure_mode==1 || smmu_failure_mode==3) && off>=0xc00 && off<0xc40 && ((v>>16)&3u)==2u) {
            ++smmu_failure_hits;return 0;
        }
        if(off>=0xc00 && off<0xc40 && ((v>>16)&3u)==1u) {
            assert(hw.dma_quiet);
            for(unsigned k=0;k<hw.smmu.matches;++k)
                assert(!(memory[b][(0x800+4*hw.smmu.smr_index[k])/4]&0x80000000u));
            ++smmu_bypass_writes;
            if(smmu_failure_mode==3) {assert(v==0x100ff);v=0x200ff;}
        }
        if(smmu_failure_mode==2 && off==hw.smmu.cb_base+0x7f0) {
            ++smmu_failure_hits;memory[b][off/4]=v;
            memory[b][(hw.smmu.cb_base+0x7f4)/4]=1;return 0;
        }
        if(off>=0xc00&&off<0xc40&&(v&0xffff0000u)==0x03000000u) {
            if(++bind_trans==6) {
                if(inherited_kind==3)memory[FC_VFE0][0x2208/4]=1;
                if(inherited_kind==4)memory[FC_CSID0][0x300/4]=0x80000000;
            }
        }
        if(off==hw.smmu.cb_base+0x58){memory[b][off/4]&=~v;return 0;}
    }
    if(b==FC_CSID0){
        if(off==0x10)memory[b][0x70/4]=1;
        if(off==0x78){memory[b][0x70/4]&=~v;return 0;}
        if(off==0x28){memory[b][0x20/4]&=~v;return 0;}
        if(off==0x48){memory[b][0x40/4]&=~v;return 0;}
    }
    if(b==FC_VFE0){
        if(off==0x18){
            if(!(stop_timeout&&streamed))memory[b][0x6c/4]=0x80000000;
            if(streamed)++quieted;
        }
        if(off==0x64){memory[b][0x6c/4]&=~v;return 0;}
    }
    if(b==H_CCI){
        if(off==0xc08)cci_clear=v;
        if(off==0xc00){memory[b][0xc0c/4]&=~cci_clear;return 0;}
        if(off==4){memory[b][0xc0c/4]=1u<<24;queue_count[0]=queue_count[1]=read_level=0;}
        if(off==0x34)memory[b][0xc0c/4]=1u<<25;
        if(off==0x310||off==0x410){unsigned q=(off-0x310)/256;assert(queue_count[q]<4);queue_words[q][queue_count[q]++]=v;}
        if(off==0x300||off==0x400)exec[(off-0x300)/256]=v;
        if(off==8){
            unsigned q=v==2;assert(v==1||v==2);assert(exec[q]==queue_count[q]&&queue_words[q][0]==0x101);
            if(q){assert(queue_words[q][1]==0x2a);read_level=1;memory[b][0xc0c/4]=1;}
            else{
                uint32_t cmd=queue_words[q][1];unsigned len=(cmd>>4)&15,reg=((cmd>>8)&255)*256+((cmd>>16)&255),value=cmd>>24;
                if(len>2){sensor[reg]=value;if(len==4)sensor[reg+1]=queue_words[q][2]&255;
                    if(reg==0x100&&value==1){++streamed;stream_call=calls;dma_model();}}
                memory[b][0xc0c/4]=1u<<4;
            }
            queue_count[q]=0;
        }
    }
    memory[b][off/4]=v;return 0;
}
static void fixture_free(void){for(unsigned i=0;i<HN(allocations);i++)if(allocations[i].ptr){free(allocations[i].ptr);allocations[i].ptr=NULL;}}
static void reset(void){
    assert(!op_joinable);join_kernel();
    pause_target=pause_seen=pause_released=auto_release=stop_waited=0;
    inherited_kind=bind_trans=smmu_writes=thread_fail=thread_starts=deallocated=0;
    smmu_failure_mode=smmu_failure_hits=smmu_bypass_writes=0;
    memset(loader_recording,0,sizeof(loader_recording));
    fixture_free();memset(&hw,0,sizeof(hw));memset(&frame,0,sizeof(frame));memset(sensor,0,sizeof(sensor));
    memset(queue_count,0,sizeof(queue_count));read_level=0;
    maps=reads=writes=calls=fail_at=fail_map=fail_alloc=alloc_calls=0;
    lock_rsc=lock_smmu=rsc_votes=streamed=quieted=completed=freed=0;
    fault_kind=bad_db=pll_timeout=rsc_timeout=stop_timeout=cancel_at=lock_busy=stream_call=0;elapsed=0;fault_count=0;loglen=0;logs[0]=0;
    health_checks=health_fail_at=0;health_seed();
    memset(args,0,sizeof(args));args[0]=2;args[1]=args[2]=args[4]=args[5]=1;present=(1u<<HN(argnames))-1;
    midr=0x517f803c;PE_state.video.v_baseAddr=0x9d400000;
    for(unsigned b=0;b<H_BLOCKS;b++){if(!memory[b])memory[b]=calloc(1,span(b));assert(memory[b]);memset(memory[b],0,span(b));}
    for(unsigned i=0;i<HN(branches);i++)memory[H_CAMCC][branches[i]/4]=1u<<31;
    for(unsigned i=0;i<HN(other_camera_gates);i++)memory[H_CAMCC][other_camera_gates[i]/4]=1u<<31;
    for(unsigned i=0;i<3;i++)memory[H_CAMCC][pll_base[i]/4]=0x800004;
    for(unsigned i=0;i<HN(roots);i++){memory[H_CAMCC][roots[i].reg/4]=1u<<31;memory[H_CAMCC][(roots[i].reg+4)/4]=1;}
    for(unsigned i=0;i<2;i++){memory[H_CAMCC][gdsc_reg[i]/4]=0x282001;memory[H_CAMCC][(gdsc_reg[i]+4)/4]=1u<<15;}
    memory[H_GCC][0xb008/4]=memory[H_GCC][0xb020/4]=memory[H_GCC][0xb02c/4]=1u<<31;
    memory[H_RSC][0]=2u<<16;memory[H_RSC][0xc/4]=(16u<<27)|(9u<<12);memory[H_RSC][0xd18/4]=1;
    uint8_t *db=(uint8_t *)memory[H_DB];memory[H_DB][1]=0x0c0330db;db[8]=4;db[14]=6;
    for(unsigned i=0;i<6;i++){memcpy(db+144+i*24,resource_names[i],8);uint32_t addr=0x40000+i*256;memcpy(db+144+i*24+16,&addr,4);}
    for(unsigned i=0;i<HN(irqs);i++){uint32_t bit=1u<<(irqs[i]%32);memory[H_GIC][(0x100+4*(irqs[i]/32))/4]|=bit;irq_old[i]=bit;}
    memory[FC_APPS_SMMU][0x20/4]=(1u<<30)|(1u<<27)|16;
    memory[FC_APPS_SMMU][0x24/4]=(5u<<28)|8;memory[FC_APPS_SMMU][0x28/4]=(1u<<12)|0x222;
    memory[FC_APPS_SMMU][0x800/4]=0x80000300;memory[FC_APPS_SMMU][0xc00/4]=7;memory[FC_APPS_SMMU][0x47000/4]=1;
    for(unsigned i=0;i<16;i++){orig_smr[i]=memory[FC_APPS_SMMU][(0x800+4*i)/4];orig_s2cr[i]=memory[FC_APPS_SMMU][(0xc00+4*i)/4];}
}
static int run(void){return hakios_camera_imx371_capture_hw(&frame);}
static void restored(void){
    assert(!lock_rsc&&!lock_smmu);
    for(unsigned i=0;i<16;i++){assert(memory[FC_APPS_SMMU][(0x800+4*i)/4]==orig_smr[i]);assert(memory[FC_APPS_SMMU][(0xc00+4*i)/4]==orig_s2cr[i]);}
    for(unsigned i=0;i<HN(branches);i++)assert(!(memory[H_CAMCC][branches[i]/4]&1));
    for(unsigned i=0;i<3;i++)assert(!(memory[H_CAMCC][pll_base[i]/4]&1) && !memory[H_CAMCC][(pll_base[i]+0x2c)/4]);
    for(unsigned i=0;i<2;i++)assert(memory[H_CAMCC][gdsc_reg[i]/4]&1);
    for(unsigned i=0;i<HN(gcc_regs);++i)assert(!(memory[H_GCC][gcc_regs[i]/4]&1) && (memory[H_GCC][gcc_regs[i]/4]&(1u<<31)));
    for(unsigned i=0;i<HN(irqs);i++)assert((memory[H_GIC][(0x100+4*(irqs[i]/32))/4]&(1u<<(irqs[i]%32)))==irq_old[i]);
    for(unsigned i=0;i<HN(gpio_desc);i++)assert(!(memory[gpio_desc[i].block][gpio_desc[i].pin*4096/4]&0x3ff));
}
static void smmu_diagnostic(const struct fajita_smmu_failure *f,unsigned mode,const char *which){
    unsigned op=mode==1?FC_SMMU_DIAG_READBACK:FC_SMMU_DIAG_SYNC;
    int code=mode==1?FC_IO:FC_TIMEOUT;
    uint32_t off=mode==1?0xc04:0x407f4,mask=mode==1?UINT32_MAX:1;
    uint32_t expected=mode==1?0x200ff:0,observed=mode==1?0x100ff:1;
    assert(f->op==op && f->code==code && f->offset==off && f->mask==mask);
    assert(f->expected==expected && f->observed==observed && f->observed_valid==1);
    char prefix[64],name[32];snprintf(prefix,sizeof(prefix),"camera-imx371: smmu %s op=",which);
    const char *line=strstr(logs,prefix);assert(line);
    int logged_code;unsigned logged_off,logged_mask,logged_expected,logged_observed,valid;
    assert(sscanf(line+strlen(prefix),"%31s code=%d off=%x mask=%x expected=%x observed=%x observed_valid=%u",
                  name,&logged_code,&logged_off,&logged_mask,&logged_expected,&logged_observed,&valid)==7);
    assert(!strcmp(name,mode==1?"readback":"sync") && logged_code==code);
    assert(logged_off==off && logged_mask==mask && logged_expected==expected && logged_observed==observed && valid==1);
    const char *phase=strstr(logs,"camera-imx371: phase=");assert(phase && phase<line);
}
int main(void){
    controller=pthread_self();
    reset();int ret=run();if(ret){fprintf(stderr,"first run=%d\n%s",ret,logs);abort();}
    assert(frame.valid&&frame.format.stride==5824&&frame.format.bayer==FC_BAYER_BGGR&&hw.validated);
    assert(rsc_votes==16&&hw.baseline_ack==6&&hw.lease==2&&quieted&&streamed==1);restored();
    assert(hw.smmu.bind_failure.op==FC_SMMU_DIAG_NONE && hw.smmu.restore_failure.op==FC_SMMU_DIAG_NONE);
    assert(!hw.smmu.bind_result && !hw.smmu.restore_result && hw.smmu.context_selected && hw.smmu.restore_attempted);
    assert(!strstr(logs,"camera-imx371: smmu "));
    assert(strstr(logs,"not voltage measurement")&&strstr(logs,"no old-vote restoration"));
    unsigned saved_count=fault_count,saved_faults[2048],first_stream_call=stream_call;memcpy(saved_faults,provider_faults,sizeof(saved_faults));
    unsigned char row[16];assert(!fajita_camera_frame_read(&frame,5824,row,16));for(unsigned i=0;i<16;i++)assert(row[i]==1);
    unsigned before_maps=maps,success_maps=maps;struct fajita_raw_frame next;assert(hakios_camera_imx371_capture_hw(&next)==FC_BUSY&&maps==before_maps);
    assert(!hakios_camera_imx371_frame_dispose(&frame)&&freed==2);++case_count;
    for(unsigned i=0;i<6;i++)if(i!=3){reset();present&=~(1u<<i);assert(run()==FC_DENIED&&!maps&&!writes);++case_count;}
    for(unsigned i=0;i<HN(argnames);i++)if(strcmp(argnames[i],"cam_after")){reset();args[i]=i==3?1:99;assert(run()==FC_DENIED&&!maps&&!writes);++case_count;}
    reset();present&=~(1u<<13);assert(run()==FC_DENIED&&!maps&&!writes);++case_count;
    reset();midr=0x410fd034;assert(run()==FC_DENIED&&!maps);++case_count;
    reset();PE_state.video.v_baseAddr=0;assert(run()==FC_DENIED&&!maps);++case_count;
    reset();assert(hakios_camera_imx371_capture_hw(NULL)==FC_INVALID&&!maps);++case_count;
    for(unsigned i=1;i<=success_maps;i++){reset();fail_map=i;ret=run();assert(ret!=0&&!frame.valid&&!streamed);++case_count;}
    for(unsigned i=1;i<=2;i++){reset();fail_alloc=i;assert(run()!=0&&!frame.valid&&!streamed);assert(freed==i-1);restored();++case_count;}
    for(unsigned k=1;k<=10;k++){reset();fault_kind=k;ret=run();assert(ret!=0&&!frame.valid);if(ret!=FC_CLEANUP){restored();assert(freed==2);}++case_count;}
    reset();pll_timeout=1;assert(run()==FC_TIMEOUT&&!frame.valid&&!streamed);restored();++case_count;
    reset();rsc_timeout=1;assert(run()==FC_CLEANUP&&!frame.valid&&!streamed&&hw.rsc_uncertain&&hw.lease==1);++case_count;
    reset();stop_timeout=1;assert(run()==FC_CLEANUP&&!frame.valid&&hw.smmu.dirty&&!freed&&hw.lease==1);++case_count;
    reset();memory[H_DB][1]=0;assert(run()==FC_UNAVAILABLE&&!rsc_votes&&!streamed);++case_count;
    reset();((uint8_t *)memory[H_DB])[14]=255;((uint8_t *)memory[H_DB])[15]=255;assert(run()==FC_INVALID&&!rsc_votes);++case_count;
    reset();((uint8_t *)memory[H_DB])[8]=5;assert(run()==FC_INVALID&&!rsc_votes);++case_count;
    reset();memory[H_CAMCC][0x401c/4]|=1;assert(run()==FC_BUSY&&!rsc_votes);++case_count;
    reset();memory[H_NORTH][104*4096/4]=0x200;memory[H_NORTH][(104*4096+4)/4]=2;assert(run()==FC_BUSY&&!rsc_votes);++case_count;
    /* Every non-CCI/non-SMMU physical access in one complete successful run.
     * Those components have their own exhaustive fault suites. */
    for(unsigned n=0;n<saved_count;n++){
        reset();fail_at=saved_faults[n];ret=run();
        if(!ret){fprintf(stderr,"ignored physical failure call %u\n",fail_at);abort();}
        assert(!frame.valid&&!lock_rsc&&!lock_smmu);
        if(ret==FC_CLEANUP)assert(hw.lease!=2);
        assert(elapsed<3000000);++case_count;
    }
    reset();assert(!hakios_camera_imx371_stop());assert(run()==FC_DENIED&&!maps&&!writes);++case_count;
    reset();assert(!hakios_camera_imx371_panic());assert(run()==FC_DENIED&&!maps&&!writes);++case_count;
    reset();assert(!run());const void *saved_frame=frame.data;unsigned before=calls;
    assert(!hakios_camera_imx371_stop()&&frame.valid&&frame.data==saved_frame&&calls==before&&!freed);
    assert(hakios_camera_imx371_panic()==FC_PANIC_ALLOWED&&calls==before);
    assert(hakios_camera_imx371_frame_dispose(&frame)==FC_DENIED&&!freed);++case_count;
    reset();hw.admission=H_ADM_BUSY|H_ADM_USED;hw.lease=1;assert(hakios_camera_imx371_stop()==FC_TIMEOUT&&elapsed==10000000&&!maps&&!writes);++case_count;
    for(unsigned k=1;k<=2;k++){reset();lock_busy=k;assert(run()==FC_BUSY&&!frame.valid&&!streamed);restored();++case_count;}
    for(unsigned site=1;site<first_stream_call;site+=37){
        reset();cancel_at=site;assert(run()!=0&&!frame.valid&&!streamed&&!lock_rsc&&!lock_smmu);
        assert(!hakios_camera_imx371_stop());++case_count;
    }
    /* Unknown inherited engines must never expose a private buffer before
     * precheck, nor retire an already exposed mapping after the second check. */
    for(unsigned k=1;k<=4;k++){
        reset();inherited_kind=k;
        if(k==1)memory[FC_VFE0][0x2208/4]=1;
        if(k==2)memory[FC_CSID0][0x300/4]=0x80000000;
        assert(run()==FC_CLEANUP&&!frame.valid&&!streamed&&!freed);
        assert(hw.camss.foreign_live&&!hw.camss.touched&&!hw.dma_quiet&&hw.lease==1);
        assert(!memory[FC_VFE0][0x18/4]); /* no reset of an unowned writer */
        if(k<=2){assert(!smmu_writes&&!hw.smmu.dirty);}
        else{assert(hw.smmu.dirty&&hw.smmu.active&&bind_trans==6);}
        assert(hakios_camera_imx371_stop()==FC_CLEANUP);
        assert(hakios_camera_imx371_panic()&FC_PANIC_CONTEXT);++case_count;
    }
    /* Deterministic real-thread interleavings. The controller calls stop while
     * an operation is paused at an exact point; stop's FIRST wait resumes and
     * joins it. An incorrect early success therefore fails stop_waited tests. */
    reset();start_paused(0,H_TEST_CAPTURE_BEFORE);
    assert(!hakios_camera_imx371_stop()&&!maps&&!writes);release_join();
    assert(operation_rc==FC_DENIED&&!maps&&!writes);++case_count;
    reset();start_paused(0,H_TEST_CAPTURE_ADMITTED);auto_release=1;
    assert(!hakios_camera_imx371_stop()&&stop_waited==1&&operation_rc==FC_DENIED&&!maps&&!writes);++case_count;
    reset();assert(!run());start_paused(1,H_TEST_DISPOSE_BEFORE);
    assert(!hakios_camera_imx371_stop()&&!freed);release_join();
    assert(operation_rc==FC_DENIED&&frame.valid&&!freed);++case_count;
    const unsigned disposal_windows[]={H_TEST_DISPOSE_ADMITTED,100,101};
    for(unsigned i=0;i<HN(disposal_windows);i++){
        reset();assert(!run());start_paused(1,disposal_windows[i]);auto_release=1;
        assert(!hakios_camera_imx371_stop()&&stop_waited==1&&operation_rc==0&&freed==2);
        assert(!(hw.admission&H_ADM_WORK));++case_count;
    }
    for(unsigned event=200;event<=201;++event){
        reset();start_paused(0,event);auto_release=1;
        assert(!hakios_camera_imx371_stop()&&stop_waited==1&&operation_rc!=0&&!frame.valid&&!streamed&&freed==2);++case_count;
    }
    reset();start_paused(0,H_TEST_CAPTURE_FINISH);auto_release=1;
    assert(!hakios_camera_imx371_stop()&&stop_waited==1&&operation_rc==0&&frame.valid&&!freed);++case_count;
    reset();hakios_camera_imx371_init();join_kernel();
    assert(thread_starts==1&&deallocated==1&&hw.export_published&&!freed);
    assert(loader_recording[0]==kvtophys(hw.export_allocation));
    assert(loader_recording[1]==4096u+RAW_BYTES&&loader_recording[2]==hw.export_allocation);
    const unsigned char *packet=(const unsigned char *)hw.export_allocation;
    assert(!memcmp(packet,"RWCAM001",8)&&!memcmp(packet+40,"IMX371",6));
    const uint32_t expected_header[]={4656,3456,5824,1,3,1,RAW_BYTES,1};
    for(unsigned i=0;i<8;i++){uint32_t v;memcpy(&v,packet+8+4*i,4);assert(v==expected_header[i]);}
    for(unsigned i=56;i<4096;i++)assert(!packet[i]);
    for(unsigned y=0;y<3456;y++){
        assert(packet[4096+y*5824u]==y%128&&packet[4096+y*5824u+5819]==y%128);
        for(unsigned x=5820;x<5824;x++)assert(!packet[4096+y*5824u+x]);
    }
    FILE *fixture=fopen("packet-fixture.raw","wb");assert(fixture);
    assert(fwrite(packet,1,loader_recording[1],fixture)==loader_recording[1]);assert(!fclose(fixture));
    assert(!hakios_camera_imx371_stop()&&hakios_camera_imx371_panic()==FC_PANIC_ALLOWED);restored();++case_count;
    reset();thread_fail=1;hakios_camera_imx371_init();assert(thread_starts==1&&!maps&&!deallocated);
    assert(!(hw.admission&H_ADM_WORK)&&!hakios_camera_imx371_stop());++case_count;
    reset();args[arg_index("cam_after")]=121;hakios_camera_imx371_init();assert(!thread_starts&&!maps);++case_count;
    reset();loader_recording[0]=123;hakios_camera_imx371_init();assert(loader_recording[0]==123&&!thread_starts&&!maps);++case_count;
    reset();assert(!hakios_camera_imx371_stop());hakios_camera_imx371_init();assert(!thread_starts&&!maps);++case_count;
    reset();start_paused(2,H_TEST_INIT_ADMITTED);auto_release=1;
    assert(!hakios_camera_imx371_stop()&&stop_waited==1&&!thread_starts&&!maps);++case_count;
    reset();start_paused(2,H_TEST_THREAD_CREATE);auto_release=1;
    assert(!hakios_camera_imx371_stop()&&stop_waited==1&&thread_starts==1&&deallocated==1&&!maps&&!loader_recording[0]);++case_count;
    reset();args[arg_index("cam_after")]=120;start_paused(2,H_TEST_WORKER_DELAY);auto_release=1;
    assert(!hakios_camera_imx371_stop()&&stop_waited==1&&thread_starts==1&&!maps&&!loader_recording[0]);++case_count;
    reset();start_paused(2,H_TEST_CREATOR_DONE);join_kernel();
    assert((hw.admission&H_ADM_WORK)==H_ADM_CREATOR&&hw.export_published);auto_release=1;
    assert(!hakios_camera_imx371_stop()&&stop_waited==1&&hakios_camera_imx371_panic()==FC_PANIC_ALLOWED);++case_count;
    const unsigned export_windows[]={202,H_TEST_EXPORT_ALLOCATED,H_TEST_EXPORT_COPY,H_TEST_EXPORT_PUBLISH};
    for(unsigned i=0;i<HN(export_windows);i++){
        reset();start_paused(2,export_windows[i]);auto_release=1;
        assert(!hakios_camera_imx371_stop()&&stop_waited==1&&freed==3);
        assert(!loader_recording[0]&&!loader_recording[1]&&!loader_recording[2]&&!hw.export_allocation);
        assert(!(hw.admission&H_ADM_WORK)&&!(hakios_camera_imx371_panic()&~FC_PANIC_ALLOWED));++case_count;
    }
    reset();fail_alloc=3;hakios_camera_imx371_init();join_kernel();
    assert(!loader_recording[0]&&!hw.export_published&&freed==2&&!hw.allocation);++case_count;
    reset();smmu_failure_mode=3;
    for(unsigned i=0;i<9;++i) {
        memory[FC_APPS_SMMU][(0x800+4*i)/4]=0x80000300u+i;
        memory[FC_APPS_SMMU][(0xc00+4*i)/4]=i%7;
    }
    for(unsigned i=0;i<8;++i)memory[FC_APPS_SMMU][(0x40000+4096*i)/4]=i<7;
    for(unsigned i=9;i<16;++i)memory[FC_APPS_SMMU][(0xc00+4*i)/4]=0x200ff;
    for(unsigned i=0;i<16;++i) {
        orig_smr[i]=memory[FC_APPS_SMMU][(0x800+4*i)/4];
        orig_s2cr[i]=memory[FC_APPS_SMMU][(0xc00+4*i)/4];
    }
    hakios_camera_imx371_init();join_kernel();
    assert(hw.smmu.context==7 && hw.smmu.smr_index[0]==9);
    assert(streamed && completed && hw.validated && hw.export_published && hw.lease==2);
    assert(smmu_failure_hits==6 && smmu_bypass_writes==6 && bind_trans==6);
    assert(!hw.smmu.dirty && !hw.smmu.restore_failed && !hw.smmu.bind_failure.op && !hw.smmu.restore_failure.op);
    assert(loader_recording[0] && loader_recording[1]==4096+20127744);
    assert(!memcmp((const void *)hw.export_allocation,"RWCAM001",8));
    restored();assert(!hakios_camera_imx371_stop() && !freed && loader_recording[0]);
    assert(hakios_camera_imx371_panic()==FC_PANIC_ALLOWED);++case_count;
    for(unsigned mode=1;mode<=2;++mode){
        reset();smmu_failure_mode=mode;
        if(mode==1)for(unsigned i=1;i<16;++i){
            memory[FC_APPS_SMMU][(0xc00+4*i)/4]=0x200ff;orig_s2cr[i]=0x200ff;
        }
        ret=run();
        if(mode==1) {
            assert(ret==FC_CLEANUP && frame.report.phase==FC_PHASE_WAIT);
            assert(!frame.report.primary && frame.report.restore==FC_CLEANUP);
            assert(!frame.report.stream_stop && !frame.report.reset && !frame.report.quiesce && !frame.report.cci_close);
            assert(!frame.valid && !frame.data && streamed && completed && !freed && !hw.export_published);
            assert(!loader_recording[0] && !loader_recording[1] && !loader_recording[2]);
            assert(hw.smmu.dirty && hw.smmu.restore_failed && hw.lease==1 && hw.dma_quiet);
            assert(hw.smmu.s2cr_attempted==63 && hw.smmu.smr_attempted==63 && hw.smmu.context_attempted);
            assert(!hw.smmu.bind_result && hw.smmu.restore_attempted && hw.smmu.restore_result==FC_CLEANUP);
            assert(smmu_failure_hits==1 && smmu_bypass_writes==1 && bind_trans==6);
            smmu_diagnostic(&hw.smmu.restore_failure,mode,"restore");
            assert(hw.smmu.bind_failure.op==FC_SMMU_DIAG_NONE);
            unsigned old_calls=calls;
            assert(hakios_camera_imx371_stop()==FC_CLEANUP && hakios_camera_imx371_panic()==0x59);
            assert(fajita_smmu_restore(&hw.smmu,1)==FC_CLEANUP && calls==old_calls);
            ++case_count;continue;
        }
        assert(ret==FC_CLEANUP && frame.report.phase==FC_PHASE_ARM);
        assert(frame.report.primary==FC_TIMEOUT && frame.report.restore==FC_CLEANUP);
        assert(!frame.report.stream_stop && !frame.report.reset && !frame.report.quiesce && !frame.report.cci_close);
        assert(!frame.valid && !frame.data && !streamed && !completed && !freed && !hw.export_published);
        assert(!loader_recording[0] && !loader_recording[1] && !loader_recording[2] && !hw.export_allocation);
        assert(hw.smmu.dirty && hw.smmu.restore_failed && hw.lease==1 && hw.dma_quiet);
        assert(hw.smmu.context_selected && hw.smmu.context==0 && hw.smmu.cb_base==0x40000);
        assert(hw.smmu.matches==6 && hw.smmu.restore_attempted && !hw.smmu.diag_binding && !hw.smmu.diag_restoring);
        assert(hw.smmu.bind_result==frame.report.primary && hw.smmu.restore_result==FC_CLEANUP);
        assert(smmu_failure_hits==2 && !lock_rsc && !lock_smmu);
        smmu_diagnostic(&hw.smmu.bind_failure,mode,"bind");
        smmu_diagnostic(&hw.smmu.restore_failure,mode,"restore");
        char layout[256];snprintf(layout,sizeof(layout),
            "camera-imx371: smmu layout base=15000000 context_selected=1 context=0 cb=40000 gr1=1000 slots=6 bind_result=%d restore_attempted=1 restore_result=-9 dirty=1 restore_failed=1",
            mode==1?FC_IO:FC_TIMEOUT);
        const char *layout_line=strstr(logs,layout);assert(layout_line);
        assert(strstr(logs,"camera-imx371: phase=")<layout_line);
        for(unsigned i=0;i<6;++i){
            char slot[96];snprintf(slot,sizeof(slot),"camera-imx371: smmu slot[%u]=%u saved_smr=0 saved_s2cr=%x",i,i+1,mode==1?0x200ff:0);
            assert(strstr(logs,slot));
        }
        struct fajita_smmu_failure bind=hw.smmu.bind_failure,restore=hw.smmu.restore_failure;
        unsigned old_calls=calls,old_reads=reads,old_writes=writes;uint64_t old_elapsed=elapsed;
        assert(hakios_camera_imx371_stop()==FC_CLEANUP);
        assert(hakios_camera_imx371_panic()==0x59);
        assert(fajita_smmu_restore(&hw.smmu,1)==FC_CLEANUP);
        assert(calls==old_calls && reads==old_reads && writes==old_writes && elapsed==old_elapsed);
        assert(!memcmp(&bind,&hw.smmu.bind_failure,sizeof(bind)) && !memcmp(&restore,&hw.smmu.restore_failure,sizeof(restore)));
        assert(!freed && !streamed && !hw.export_published);++case_count;
    }
    for(unsigned condition=0;condition<8;condition++) {
        reset();uint64_t now=hakios_health_now_ns();
        if(condition==0)hakios_health_battery_invalidate();
        if(condition==1)hakios_health_thermal_invalidate();
        if(condition==2)hakios_health_battery_publish(now,20,30000,0);
        if(condition==3)hakios_health_battery_publish(now,80,60000,0);
        if(condition==4)hakios_health_thermal_publish(now,HAKIOS_HEALTH_SOURCE_TSENS_SDM845,HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,95000);
        if(condition==5)elapsed=4000000;
        if(condition==6)hakios_health_thermal_publish(now,HAKIOS_HEALTH_SOURCE_TSENS_REFERENCE,HAKIOS_HEALTH_SDM845_MASK,HAKIOS_HEALTH_SDM845_MASK,40000);
        if(condition==7)hakios_health_battery_publish(now,80,30000,HAKIOS_HEALTH_BATTERY_OVERTEMP);
        assert(run()==FC_DENIED && !maps && !reads && !writes && !alloc_calls && !streamed && !frame.valid);
        health_seed();assert(run()==FC_BUSY && !maps && !writes);++case_count;
    }
    for(unsigned checkpoint=1;checkpoint<=4;checkpoint++) {
        reset();health_fail_at=checkpoint;assert(run()==FC_DENIED && !frame.valid && !hw.export_published);
        if(checkpoint<=2)assert(!maps && !reads && !writes && !alloc_calls);
        if(checkpoint==3)assert(!smmu_writes && !streamed);
        if(checkpoint>=3)restored();
        assert(!lock_rsc && !lock_smmu);++case_count;
    }
    reset();hakios_health_battery_invalidate();hakios_camera_imx371_init();join_kernel();
    assert(thread_starts==1 && !maps && !reads && !writes && !alloc_calls && !loader_recording[0]);++case_count;
    fixture_free();for(unsigned b=0;b<H_BLOCKS;b++)free(memory[b]);
    printf("Physical IMX371 provider: %u host cases, %u physical-access fault sites; hardware model ONLY, no phone validation\n",case_count,saved_count);
}
'''

def main():
    with tempfile.TemporaryDirectory(prefix='hakios-imx371-physical-host-') as td:
        tmp=Path(td)
        (tmp/'host.h').write_text(STUB)
        for name in ['kern/clock.h','kern/locks.h','kern/thread.h','vm/vm_kern.h','vm/memory_types.h','libkern/libkern.h',
                     'mach/mach_types.h','machine/machine_routines.h','pexpert/pexpert.h','sys/systm.h','sys/sysctl.h']:
            path=tmp/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('#include "host.h"\n')
        (tmp/'sys/hakios.health.h').write_bytes((ROOT/'xnu/files/bsd/sys/hakios.health.h').read_bytes())
        (tmp/'test.c').write_text(TEST)
        exe=tmp/'physical-test'
        sources=['hakios.camera_imx371.c','hakios.camera_imx371_capture.c','hakios.camera_imx371_xnu.c','hakios.camera_camss845.c']
        subprocess.run([os.environ.get('CC','clang'),'-std=c11','-O1','-g','-Wall','-Wextra','-Werror',
                        '-DFAJITA_CAMERA_HOST_TEST','-DHAKIOS_HEALTH_HOST_TEST','-pthread','-fsanitize=address,undefined','-fno-omit-frame-pointer',
                        '-I',str(tmp),'-I',str(DIR),*[str(DIR/x) for x in sources],str(ROOT/'drivers/core/hakios.health.c'),str(tmp/'test.c'),'-o',str(exe)],check=True,cwd=tmp)
        subprocess.run([str(exe)],check=True,cwd=tmp,timeout=180)
        packet=(tmp/'packet-fixture.raw').read_bytes()
        assert struct.unpack_from('<8s8I',packet)==(b'RWCAM001',4656,3456,5824,1,3,1,20127744,1)
        assert len(packet)==4096+20127744 and packet[40:56].split(b'\0')[0]==b'IMX371'
        assert struct.unpack_from('<I',packet,56)==(0,) and not any(packet[60:4096])
        assert packet[4096+5824:4096+5824+5820]==bytes([1])*5820
        assert packet[-4:]==b'\0'*4
        print('RWCAM001 independent <8s8I parsing: payload at4096, packed10/BGGR, full declared length.')
        # Compile the production MMIO/cache/DSB branches for AArch64 too. XNU
        # interfaces remain declarations, so this is NOT a kernel link test.
        cross=tmp/'cross';cross.mkdir()
        minimal=STUB.replace('#include <stdio.h>','').replace('#include <string.h>','')
        minimal=minimal.replace('#define __builtin_arm_rsr64(x) host_midr()','')
        minimal=minimal.replace('#endif','void *memset(void *,int,size_t);\nint strcmp(const char *,const char *);\nint vsnprintf(char *,size_t,const char *,va_list);\n#endif')
        (cross/'host.h').write_text(minimal)
        for name in ['kern/clock.h','kern/locks.h','kern/thread.h','vm/vm_kern.h','vm/memory_types.h','libkern/libkern.h',
                     'mach/mach_types.h','machine/machine_routines.h','pexpert/pexpert.h','sys/systm.h','sys/sysctl.h']:
            path=cross/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('#include "host.h"\n')
        (cross/'sys/hakios.health.h').write_bytes((ROOT/'xnu/files/bsd/sys/hakios.health.h').read_bytes())
        for source in sources+['hakios.camera_imx371_hw.c']:
            subprocess.run([os.environ.get('CC','clang'),'--target=aarch64-none-elf','-ffreestanding',
                            '-std=c11','-O1','-Wall','-Wextra','-Werror','-I',str(cross),'-I',str(DIR),
                            '-c',str(DIR/source),'-o',str(tmp/(source+'.o'))],check=True,cwd=tmp)
        print('Production AArch64 MMIO/cache/barrier code compiled; XNU interfaces stubbed, not kernel-linked.')

if __name__=='__main__':main()
