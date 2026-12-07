#!/usr/bin/env python3
"""Compile the actual fajita slider C against host mocks. Linux/WSL + clang.
No phone access, no source downloads. ASan/UBSan. Only kernel includes and the
single volatile MMIO accessor are substituted; all lifecycle/debounce code runs.
"""
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "devices/fajita/drivers/input/hakios.slider_fajita.c"
STUB = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <setjmp.h>
#define __unused __attribute__((unused))
#define NSEC_PER_MSEC 1000000u
#define NSEC_PER_SEC 1000000000u
#define LCK_GRP_DECLARE(n,s) int n
#define LCK_MTX_DECLARE(n,g) int n
#define SYSCTL_HANDLER_ARGS (void *oidp, void *arg1, int arg2, void *req)
#define SYSCTL_DECL(n)
#define SYSCTL_PROC(...)
#define __builtin_arm_rsr64(x) mock_midr
#define HAKIOS_SLIDER_STATE 6
#define HAKIOS_SLIDER_SILENT 0
#define HAKIOS_SLIDER_VIBRATE 1
#define HAKIOS_SLIDER_RING 2
typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef void *thread_call_param_t;
struct call { void (*fn)(void *,void *); bool queued, freed; };
typedef struct call *thread_call_t;
static struct call mock_call;
static struct { struct { uintptr_t v_baseAddr; } video; } PE_state;
static uint64_t mock_midr, ticks, deadline;
static unsigned maps, unmaps, reads, allocs, frees, cancels, posts, entered;
static unsigned fail_map, fail_read, hook_read, arg, duration, locks, cases;
static bool arg_present, seconds_present, fail_alloc, config_present, parked;
static unsigned config_arg, writes, drop_write, corrupt_write, panic_write;
static bool panic_after_write;
static jmp_buf panic_env;
static unsigned values[3], cfgs[3], irq_cfgs[3], events[100];
static void (*read_hook)(void), (*map_hook)(void), (*cancel_hook)(void);
static bool PE_parse_boot_argn(const char *key, void *out, size_t n) {
    assert(n==4);
    if (!strcmp(key,"slider")) { *(unsigned*)out=arg; return arg_present; }
    if (!strcmp(key,"slider_configure")) { if(config_present) *(unsigned*)out=config_arg; return config_present; }
    assert(!strcmp(key,"slider_seconds"));
    if(seconds_present) *(unsigned*)out=duration;
    return seconds_present;
}
static void lck_mtx_lock(int *p) { (void)p; assert(!locks&&!parked); locks=1; }
static void lck_mtx_unlock(int *p) { (void)p; assert(locks); locks=0; }
static int sysctl_handle_int(void *o, int *v, int a, void *r) {
    (void)o; (void)a; *(int*)r=*v; return 0;
}
void loader_log_line(const char *s) { (void)s; }
static uint64_t mach_absolute_time(void) { return ticks; }
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *ns) { *ns=t; }
static void clock_interval_to_deadline(unsigned n, unsigned scale, uint64_t *out) {
    *out=ticks+(uint64_t)n*scale;
}
static thread_call_t thread_call_allocate(void (*fn)(void*,void*), void *arg0) {
    (void)arg0; ++allocs; if(fail_alloc)return NULL;
    mock_call.fn=fn; return &mock_call;
}
static void thread_call_enter_delayed(thread_call_t c, uint64_t at) {
    assert(c==&mock_call && !c->freed); c->queued=true; deadline=at; ++entered;
}
static void thread_call_cancel_wait(thread_call_t c) {
    assert(c==&mock_call && !c->freed); ++cancels;
    if(cancel_hook) { void(*f)(void)=cancel_hook; cancel_hook=NULL; f(); }
    c->queued=false;
}
static void thread_call_free(thread_call_t c) {
    assert(c==&mock_call && !c->queued && !c->freed); c->freed=true; ++frees;
}
#define VM_WIMG_IO 7u
#ifndef MOCK_PAGE_SIZE
#define MOCK_PAGE_SIZE 4096u
#endif
#define PAGE_SIZE MOCK_PAGE_SIZE
#define trunc_page(x) ((vm_offset_t)(x) & ~((vm_offset_t)PAGE_SIZE - 1))
#define round_page(x) trunc_page((vm_offset_t)(x) + PAGE_SIZE - 1)
static const uintptr_t mock_phys[]={0x0357e000,0x03934000,0x03d18000};
static struct { uintptr_t base, view; size_t size; bool live; } mapped[3];
vm_offset_t ml_io_map(vm_offset_t pa, vm_size_t size) {
    (void)pa; (void)size;
    assert(!"slider must not allocate permanent io_submap entries");
    return 0;
}
vm_offset_t ml_io_map_unmappable(vm_offset_t pa, vm_size_t size, unsigned int flags) {
    assert(flags == VM_WIMG_IO && maps<3);
    unsigned i=maps++;
    assert(pa==trunc_page(mock_phys[i]));
    assert(size==round_page(mock_phys[i]+0x1000)-pa);
    if(map_hook) { void(*f)(void)=map_hook; map_hook=NULL; f(); }
    if(maps==fail_map)return 0;
    mapped[i].base=0x10000000u+i*0x10000u;
    mapped[i].view=mapped[i].base+(mock_phys[i]-pa);
    mapped[i].size=size; mapped[i].live=true;
    return mapped[i].base;
}
void ml_io_unmap(vm_offset_t va, vm_size_t size) {
    assert(locks && va==trunc_page(va) && size==round_page(size));
    for(unsigned i=0;i<3;++i) if(va==mapped[i].base) {
        assert(mapped[i].live && size==mapped[i].size);
        mapped[i].live=false; ++unmaps; return;
    }
    assert(!"unmap must receive the exact allocation base and span");
}
static uint32_t mock_read(vm_offset_t addr) {
    assert(locks||parked); ++reads;
    if(read_hook && (!hook_read || reads==hook_read)) {
        void(*f)(void)=read_hook; read_hook=NULL; f();
    }
    if(reads==fail_read) return UINT32_MAX;
    for(unsigned i=0;i<3;++i) {
        if(addr==mapped[i].view) { assert(mapped[i].live); return cfgs[i]; }
        if(addr==mapped[i].view+4) { assert(mapped[i].live); return values[i]; }
        if(addr==mapped[i].view+8) { assert(mapped[i].live); return irq_cfgs[i]; }
    }
    assert(!"unexpected MMIO address"); return 0;
}
static void mock_write(vm_offset_t addr, uint32_t value) {
    assert((locks||parked)&&config_present&&config_arg==1&&arg_present&&arg==1);
    ++writes;
    if(panic_write==writes&&!panic_after_write)longjmp(panic_env,1);
    for(unsigned i=0;i<3;++i) if(addr==mapped[i].view) {
        assert(mapped[i].live);
        assert(((cfgs[i]^value)&~3u)==0); /* Never write mux/OE/drive/reserved bits. */
        if(writes!=drop_write)cfgs[i]=value;
        if(writes==corrupt_write)cfgs[i]^=0x40;
        if(panic_write==writes&&panic_after_write)longjmp(panic_env,1);
        return;
    }
    assert(!"write outside the three CTL words");
}
static int checked_printf(const char *format, ...) { assert(!parked); (void)format; return 0; }
#define printf checked_printf
static void hakios_touch_post(unsigned type, unsigned finger, unsigned x, unsigned y) {
    assert(type==6 && finger<=2 && x==0 && y==0 && posts<100);
    events[posts++]=finger;
}
'''
TEST = r'''
static void reset(void) {
    assert(!locks);
    memset(&mock_call,0,sizeof(mock_call));
    memset(pin_map,0,sizeof(pin_map)); memset(cfgs,0,sizeof(cfgs));
    memset(pin_allocation,0,sizeof(pin_allocation));
    memset(pin_allocation_size,0,sizeof(pin_allocation_size));
    memset(mapped,0,sizeof(mapped));
    slider_call=NULL; initialized=false; stopped=0; position=-1;
    candidate=published=-1; samples=polls_left=0;
    candidate_since=last_sample=expires=0;
    maps=unmaps=reads=allocs=frees=cancels=posts=entered=0;
    fail_map=fail_read=hook_read=0; arg=1; duration=60; ticks=0;
    arg_present=true; seconds_present=false; fail_alloc=false;
    read_hook=map_hook=cancel_hook=NULL;
    configure=config_arg=restore_pending=writes=drop_write=corrupt_write=panic_write=0;
    config_present=parked=panic_after_write=false;
    memset(irq_cfgs,0,sizeof(irq_cfgs));
    memset(original_cfg,0,sizeof(original_cfg)); memset(applied_cfg,0,sizeof(applied_cfg));
    mock_midr=0x51008020; PE_state.video.v_baseAddr=0x9d400000;
    for(unsigned i=0;i<3;++i)values[i]=1;
    ++cases;
}
static void levels(unsigned mask) { for(unsigned i=0;i<3;++i)values[i]=(mask>>i)&1; }
static int get_position(void) { int value=99; assert(slider_position(NULL,NULL,0,&value)==0); return value; }
static void tick(void) {
    assert(mock_call.queued && !mock_call.freed);
    ticks=deadline; mock_call.queued=false; mock_call.fn(NULL,NULL);
}
static void stable(unsigned mask) { levels(mask); tick(); tick(); tick(); }
static void callback_during_cancel(void) { mock_call.fn(NULL,NULL); }
static void switch_mid_scan(void) { values[0]=1; values[1]=0; }
static void authorize(void) {
    config_present=true; config_arg=1;
    cfgs[0]=1; cfgs[1]=0xc3; cfgs[2]=0x1042;
}
static void restored(void) { assert(cfgs[0]==1&&cfgs[1]==0xc3&&cfgs[2]==0x1042&&!restore_pending); }
static void late_restore(void) {
    parked=true; assert(hakios_slider_restore_after_stop()==0); parked=false;
}
int main(void) {
    reset(); arg_present=false; hakios_slider_init(); assert(!maps&&!reads&&!allocs);
    reset(); arg=0; hakios_slider_init(); assert(!maps&&!reads&&!allocs);
    reset(); arg=2; hakios_slider_init(); assert(!maps&&!reads&&!allocs);
    reset(); seconds_present=true; duration=0; hakios_slider_init(); assert(!maps&&!allocs);
    reset(); seconds_present=true; duration=301; hakios_slider_init(); assert(!maps&&!allocs);
    reset(); mock_midr=0x4100d030; hakios_slider_init(); assert(!maps&&!allocs);
    reset(); PE_state.video.v_baseAddr=0; hakios_slider_init(); assert(!maps&&!allocs);
    reset(); fail_alloc=true; hakios_slider_init(); assert(!maps&&stopped&&!reads);
    for(unsigned i=1;i<=3;++i) {
        reset(); fail_map=i; hakios_slider_init();
        assert(maps==i && unmaps==i-1 && frees==1 && !reads && stopped);
    }
    reset(); hakios_slider_init(); hakios_slider_init(); assert(maps==3&&allocs==1&&!reads);
    levels(6); tick(); assert(get_position()==-1&&!posts); tick(); assert(!posts);
    tick(); assert(get_position()==0&&posts==1&&events[0]==0);
    stable(6); assert(posts==1);
    stable(5); assert(get_position()==1&&posts==2&&events[1]==1);
    stable(3); assert(get_position()==2&&posts==3&&events[2]==2);
    hakios_slider_stop(); assert(unmaps==3&&frees==1&&cancels==1&&get_position()==-1);
    unsigned n=reads; poll_slider(NULL,NULL); hakios_slider_init(); hakios_slider_stop();
    assert(reads==n&&maps==3&&frees==1&&posts==3);
    for(unsigned mask=0;mask<8;++mask) {
        reset(); hakios_slider_init(); stable(mask);
        int expected=mask==6?0:mask==5?1:mask==3?2:-1;
        assert(get_position()==expected && posts==(expected>=0?1u:0u));
        hakios_slider_stop();
    }
    reset(); hakios_slider_init();
    levels(6); tick(); tick(); levels(5); tick(); levels(6); tick(); tick(); assert(!posts);
    tick(); assert(posts==1);
    levels(0); tick(); assert(get_position()==-1&&posts==1);
    stable(6); assert(get_position()==0&&posts==1); /* same known state, no repeat */
    levels(5); tick(); tick(); levels(7); tick(); stable(5); assert(posts==2);
    hakios_slider_stop();
    reset(); hakios_slider_init(); levels(6); tick(); tick();
    deadline+=200000000; tick(); assert(!posts); tick(); tick(); assert(posts==1);
    hakios_slider_stop();
    reset(); hakios_slider_init(); levels(6);
    /* The pure debounce helper rejects 3 immediate samples and a backwards clock. */
    observe(0,100); observe(0,100); observe(0,100); assert(!posts);
    observe(0,99); assert(samples==1&&!posts); hakios_slider_stop();
    for(unsigned i=1;i<=12;++i) {
        reset(); hakios_slider_init(); levels(6); fail_read=i; tick();
        assert(stopped&&unmaps==3&&!posts&&get_position()==-1&&!mock_call.queued);
        n=reads; poll_slider(NULL,NULL); assert(reads==n); hakios_slider_stop();
    }
    for(unsigned pin=0;pin<3;++pin)for(unsigned bad=0;bad<3;++bad) {
        reset(); hakios_slider_init(); cfgs[pin]=bad==0?4:bad==1?0x200:1;
        tick(); assert(stopped&&unmaps==3&&!posts); hakios_slider_stop();
    }
    reset(); hakios_slider_init(); levels(6); read_hook=switch_mid_scan; tick();
    /* hook before first CFG gives a consistent new state, still debounced */
    assert(!posts); tick(); tick(); assert(posts==1&&events[0]==1); hakios_slider_stop();
    reset(); hakios_slider_init(); levels(6); hook_read=7; read_hook=switch_mid_scan;
    tick(); assert(candidate==-1&&samples==0&&get_position()==-1&&!posts);
    tick(); tick(); assert(!posts); tick(); assert(posts==1&&events[0]==1); hakios_slider_stop();
    reset(); hakios_slider_init(); stable(3); cfgs[2]=0x200; tick();
    assert(stopped&&posts==1&&get_position()==-1&&unmaps==3); hakios_slider_stop();
    reset(); hakios_slider_init(); cfgs[0]=0x1c0; stable(6);
    assert(!stopped&&posts==1); hakios_slider_stop(); /* drive strength does not drive an input */
    reset(); arg=0; hakios_slider_init(); hakios_slider_stop(); hakios_slider_quiesce();
    assert(!maps&&!reads&&!allocs&&!unmaps&&!frees);
    reset(); hakios_slider_init(); read_hook=hakios_slider_quiesce; tick();
    assert(reads==1&&stopped&&!posts&&unmaps==3); hakios_slider_stop();
    reset(); map_hook=hakios_slider_quiesce; hakios_slider_init();
    assert(maps==1&&unmaps==1&&!reads&&frees==1&&!mock_call.queued);
    reset(); hakios_slider_quiesce(); hakios_slider_init(); assert(!maps&&!allocs);
    reset(); hakios_slider_init(); cancel_hook=callback_during_cancel;
    hakios_slider_stop(); assert(!reads&&unmaps==3&&frees==1&&!mock_call.queued);
    reset(); seconds_present=true; duration=1; hakios_slider_init(); levels(6);
    while(mock_call.queued)tick();
    assert(stopped&&unmaps==3&&reads<=(50*12)&&posts==1&&get_position()==-1);
    hakios_slider_stop();
    reset(); hakios_slider_init(); ticks=expires; mock_call.queued=false; poll_slider(NULL,NULL);
    assert(!reads&&stopped&&unmaps==3); hakios_slider_stop();
    reset(); hakios_slider_init(); polls_left=0; tick(); assert(!reads&&stopped); hakios_slider_stop();
    reset(); authorize(); arg_present=false; hakios_slider_init(); assert(!maps&&!writes);
    reset(); authorize(); arg=0; hakios_slider_init(); assert(!maps&&!writes);
    reset(); authorize(); config_arg=2; hakios_slider_init(); assert(!maps&&!writes);
    reset(); authorize(); config_arg=UINT32_MAX; hakios_slider_init(); assert(!maps&&!writes);
    reset(); authorize(); config_arg=0; hakios_slider_init(); tick(); assert(stopped&&!writes&&unmaps==3);
    reset(); authorize(); PE_state.video.v_baseAddr=0; hakios_slider_init(); assert(!maps&&!writes);
    reset(); authorize(); hakios_slider_init(); assert(writes==3&&restore_pending==7);
    stable(6); stable(5); stable(3); assert(posts==3);
    hakios_slider_stop(); restored(); assert(writes==6&&unmaps==3);
    n=reads; unsigned w=writes; late_restore(); assert(reads==n&&writes==w);
    for(unsigned pulls=0;pulls<64;++pulls) {
        reset(); config_present=true; config_arg=1; unsigned expected_writes=0, saved[3];
        for(unsigned i=0;i<3;++i) { cfgs[i]=saved[i]=0x1c0|((pulls>>(2*i))&3);expected_writes+=(cfgs[i]&3)!=0; }
        hakios_slider_init(); stable(6); assert(posts==1&&writes==expected_writes);
        hakios_slider_stop(); assert(!restore_pending&&unmaps==3&&writes==2*expected_writes);
        for(unsigned i=0;i<3;++i)assert(cfgs[i]==saved[i]);
    }
    for(unsigned i=0;i<3;++i)for(unsigned bad=0;bad<3;++bad) {
        reset(); authorize(); cfgs[i]=bad==0?4:bad==1?0x200:UINT32_MAX;
        hakios_slider_init(); assert(stopped&&!writes&&!restore_pending&&unmaps==3);
    }
    for(unsigned i=0;i<3;++i)for(unsigned bad=0;bad<2;++bad) {
        reset(); authorize(); irq_cfgs[i]=bad?UINT32_MAX:1;
        hakios_slider_init(); assert(stopped&&!writes&&!restore_pending&&unmaps==3);
    }
    for(unsigned i=1;i<=15;++i) {
        reset(); authorize(); fail_read=i; hakios_slider_init();
        assert(stopped&&!posts&&unmaps==3); restored();
    }
    for(unsigned i=1;i<=3;++i) {
        reset(); authorize(); drop_write=i; hakios_slider_init();
        assert(stopped&&!posts&&unmaps==3); restored();
        reset(); authorize(); corrupt_write=i; hakios_slider_init();
        assert(stopped&&!posts&&!unmaps&&restore_pending==(1u<<(i-1)));
        parked=true; assert(hakios_slider_restore_after_stop()==(1u<<(i-1))); parked=false;
        cfgs[i-1]=applied_cfg[i-1]; late_restore(); restored();
        hakios_slider_stop(); assert(unmaps==3);
        reset(); authorize(); hakios_slider_init(); drop_write=3+i;
        hakios_slider_stop(); assert(!unmaps&&restore_pending==(1u<<(i-1)));
        late_restore(); restored(); hakios_slider_stop(); assert(unmaps==3);
    }
    reset(); authorize(); hakios_slider_init(); cfgs[0]=applied_cfg[0]|4;
    tick(); assert(stopped&&!posts&&restore_pending==1&&!unmaps);
    w=writes; parked=true; assert(hakios_slider_restore_after_stop()==1); parked=false; assert(writes==w);
    cfgs[0]=original_cfg[0]; late_restore(); restored(); hakios_slider_stop(); assert(unmaps==3);
    reset(); authorize(); hakios_slider_init(); irq_cfgs[1]=1; tick();
    assert(stopped&&!posts&&restore_pending==2&&!unmaps);
    irq_cfgs[1]=0; late_restore(); restored(); hakios_slider_stop(); assert(unmaps==3);
    reset(); authorize(); hakios_slider_init(); ticks=expires; mock_call.queued=false; poll_slider(NULL,NULL);
    restored(); assert(stopped&&unmaps==3); hakios_slider_stop();
    reset(); authorize(); read_hook=hakios_slider_quiesce; hakios_slider_init();
    assert(stopped&&!writes&&unmaps==3);
    for(unsigned after=0;after<2;++after)for(unsigned i=1;i<=3;++i) {
        reset(); authorize(); panic_write=i; panic_after_write=after;
        if(!setjmp(panic_env)) { hakios_slider_init(); assert(!"simulated panic not reached"); }
        assert(locks==1&&restore_pending&&!unmaps);
        late_restore(); restored(); assert(!unmaps);
        locks=0; panic_write=0; hakios_slider_stop(); assert(unmaps==3);
    }
    reset(); authorize(); hakios_slider_init(); cfgs[2]=UINT32_MAX; hakios_slider_stop();
    assert(restore_pending==4&&!unmaps); cfgs[2]=original_cfg[2]; late_restore(); hakios_slider_stop();
    restored(); assert(unmaps==3);
    fprintf(stdout,"PASS: %u compiled slider scenarios, VM page size %u (ASan/UBSan)\n",cases,MOCK_PAGE_SIZE);
    return 0;
}
'''

def main():
    source = SOURCE.read_text()
    source = re.sub(r"^#include [<\"].*[>\"]\n", "", source, flags=re.M)
    accessor = "return *(volatile const uint32_t *)address;"
    assert source.count(accessor) == 1
    source = source.replace(accessor, "return mock_read(address);")
    writer = '*(volatile uint32_t *)pin_map[pin] = value;\n    __asm__ volatile("dsb sy" ::: "memory");'
    assert source.count(writer) == 1
    source = source.replace(writer, 'mock_write(pin_map[pin], value);')
    with tempfile.TemporaryDirectory(prefix="slider-fajita-host-") as tmp:
        c = Path(tmp) / "test.c"
        exe = Path(tmp) / "test"
        c.write_text(STUB + source + TEST)
        for page_size in (4096, 16384):
            subprocess.run(["clang", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                            "-Wno-unused-variable", "-g", "-fsanitize=address,undefined",
                            "-fno-omit-frame-pointer", f"-DMOCK_PAGE_SIZE={page_size}",
                            str(c), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

if __name__ == "__main__":
    main()
