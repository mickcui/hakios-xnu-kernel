#!/usr/bin/env python3
"""Build actual fajita Bluetooth C with ASan/UBSan and mocked XNU/MMIO/byte I/O.
Run on Linux/WSL: python3 tools/bt-fajita-test.py. No device, downloads or kernel build.
"""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BT = ROOT / "devices/fajita/drivers/bluetooth"

PLATFORM = r'''
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include <sys/mman.h>
#include <stdlib.h>
#define __startup_func
#define __unused __attribute__((unused))
#define __printflike(a,b) __attribute__((format(__printf__,a,b)))
#define STARTUP(a,b,c)
#define NSEC_PER_SEC 1000000000u
typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef void *thread_call_t;
typedef void *thread_call_param_t;
static struct { struct { uintptr_t v_baseAddr; } video; } PE_state;
static uint64_t midr;
static unsigned midr_reads;
static uint64_t mock_midr(void) { ++midr_reads; return midr; }
#define __builtin_arm_rsr64(s) mock_midr()
static uint32_t mode, again;
static bool has_mode, has_again;
static unsigned maps, unmaps, allocations, schedules;
#define VM_WIMG_IO 7u
static bool fail_map, fail_alloc, mapped_unmappable;
static char logs[8192];
static size_t loglen;
static void *region;
static bool PE_parse_boot_argn(const char *name, void *out, size_t n) {
    assert(n == 4);
    if (!strcmp(name, "bt")) { if (!has_mode) return false; *(uint32_t *)out=mode; return true; }
    if (!strcmp(name, "bt_again")) { if (!has_again) return false; *(uint32_t *)out=again; return true; }
    assert(!"unexpected boot arg"); return false;
}
void loader_log_putc(char c) { assert(loglen+1 < sizeof(logs)); logs[loglen++]=c; logs[loglen]=0; }
vm_offset_t ml_io_map(vm_offset_t addr, vm_size_t n) {
    ++maps; assert(n == 0x100000);
    assert(addr == 0x3500000 || addr == 0xf100000);
    return fail_map ? 0 : (vm_offset_t)region;
}
vm_offset_t ml_io_map_unmappable(vm_offset_t addr, vm_size_t n, unsigned int flags) {
    assert(flags == VM_WIMG_IO);
    vm_offset_t value = ml_io_map(addr, n);
    mapped_unmappable = value != 0;
    return value;
}
void ml_io_unmap(vm_offset_t addr, vm_size_t n) {
    assert(mapped_unmappable); /* XNU cannot remove a permanent io_submap allocation. */
    assert(addr==(vm_offset_t)region && n==0x100000 && maps==1 && !unmaps && !fail_map);
    ++unmaps; assert(mprotect(region,0x100000,PROT_NONE)==0);
}
static thread_call_t thread_call_allocate(void (*f)(void *,void *), void *p) {
    (void)f; (void)p; ++allocations; return fail_alloc ? NULL : (void *)1;
}
static void clock_interval_to_deadline(unsigned n, unsigned scale, uint64_t *out) {
    assert(n <= 3600 && scale == NSEC_PER_SEC); *out=n;
}
static void thread_call_enter_delayed(thread_call_t call, uint64_t d) {
    assert(call && d <= 3600); ++schedules;
}
static int quiet_printf(const char *fmt, ...) { (void)fmt; return 0; }
#define printf quiet_printf
static void reset(void) {
    assert(mprotect(region,0x100000,PROT_READ|PROT_WRITE)==0);
    memset(region,0,0x100000);
    assert(mprotect(region,0x100000,PROT_READ)==0);
    mode=1; again=0; has_mode=true; has_again=false;
    maps=unmaps=allocations=schedules=midr_reads=0; fail_map=fail_alloc=mapped_unmappable=false; loglen=0; logs[0]=0;
    midr=0x517f803c; PE_state.video.v_baseAddr=0x9d400000;
}
static unsigned cases;
#define CHECK(x) do { assert(x); ++cases; } while(0)
'''

PLATFORM_TEST = r'''
int main(void) {
    region=mmap(NULL,0x100000,PROT_READ,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    assert(region != MAP_FAILED);
    reset(); has_mode=false; bt_fajita_init(); bt_init(); CHECK(!maps && !midr_reads && !loglen);
    reset(); mode=0; bt_fajita_init(); bt_init(); CHECK(!maps && !midr_reads && !loglen);
    const uint32_t modes[]={2,3,4,5,6,UINT32_MAX};
    for (unsigned i=0;i<sizeof(modes)/sizeof(modes[0]);++i) {
        reset(); mode=modes[i]; bt_fajita_init(); bt_init();
        CHECK(!maps && !allocations && strstr(logs,"refused"));
    }
    reset(); has_again=true; again=1; bt_fajita_init(); CHECK(!maps && strstr(logs,"bt_again refused"));
    reset(); has_again=true; again=UINT32_MAX; bt_fajita_init(); CHECK(!maps);
    const uint64_t bad_cpu[]={0x410fd034,0x517f804c,0x417f803c};
    for (unsigned i=0;i<3;++i) {
        reset(); midr=bad_cpu[i]; bt_fajita_init(); CHECK(!maps && strstr(logs,"platform mismatch"));
    }
    reset(); PE_state.video.v_baseAddr=0xe1000000; bt_fajita_init(); CHECK(!maps);
    reset(); fail_map=true; bt_fajita_init(); CHECK(maps==1 && !unmaps && strstr(logs,"map failed"));
    reset(); bt_fajita_init(); CHECK(maps==1 && unmaps==1 && !allocations && strstr(logs,"NOT verified"));
    for (unsigned i=45;i<=48;++i) {
        char pin[20]; snprintf(pin,sizeof(pin),"gpio%u",i); CHECK(strstr(logs,pin));
    }
    reset(); midr=0x517f802c; bt_fajita_init(); CHECK(maps==1 && strstr(logs,"snapshot complete"));
    for (unsigned i=45;i<=48;++i) for (unsigned off=0;off<=4;off+=4) {
        reset(); assert(mprotect(region,0x100000,PROT_READ|PROT_WRITE)==0);
        *(uint32_t *)((uint8_t *)region+i*0x1000+off)=UINT32_MAX;
        assert(mprotect(region,0x100000,PROT_READ)==0);
        bt_fajita_init(); CHECK(unmaps==1 && strstr(logs,"all ones") && !strstr(logs,"snapshot complete"));
    }
    /* Guard is independent of whether BT_FAJITA is linked. */
    reset(); bt_init(); CHECK(!maps && !allocations);
    reset(); PE_state.video.v_baseAddr=0; bt_init(); CHECK(!maps);
    reset(); midr=0x410fd034; bt_init(); CHECK(!maps);
#ifdef HAKIOS_BT_FAJITA
    reset(); midr=0x410fd034; PE_state.video.v_baseAddr=0; bt_init(); CHECK(!maps);
#else
    reset(); midr=0x410fd034; PE_state.video.v_baseAddr=0; mode=2; bt_init(); CHECK(!maps);
    reset(); midr=0x410fd034; PE_state.video.v_baseAddr=0; fail_alloc=true;
    bt_init(); CHECK(maps==1 && allocations==1 && !schedules && strstr(logs,"allocation failed"));
    reset(); midr=0x410fd034; PE_state.video.v_baseAddr=0; has_again=true; again=0;
    bt_init(); CHECK(maps==1 && !allocations);
#endif
    assert(munmap(region,0x100000)==0);
    fprintf(stdout,"platform: %u assertions passed\n",cases);
    return 0;
}
'''

PROTOCOL_TEST = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "hakios.bt_fajita_protocol.h"
static unsigned cases;
#define CHECK(x) do { assert(x); ++cases; } while(0)
struct mock {
    uint8_t rx[600],tx[600];
    size_t rxn,rxpos,txn,fragment;
    unsigned reads,writes,pauses;
    int fault;
    uint64_t time,step;
    unsigned blocked;
};
static int receive(void *p,uint8_t *out,size_t n) {
    struct mock *m=p; ++m->reads; m->time+=m->step;
    if (m->fault==1) return -1;
    if (m->fault==2) return (int)n+1;
    if (m->blocked) { --m->blocked; return 0; }
    if (n>m->fragment) n=m->fragment;
    if (n>m->rxn-m->rxpos) n=m->rxn-m->rxpos;
    memcpy(out,m->rx+m->rxpos,n); m->rxpos+=n; return (int)n;
}
static int transmit(void *p,const uint8_t *in,size_t n) {
    struct mock *m=p; ++m->writes; m->time+=m->step;
    if (m->fault==1) return -1;
    if (m->fault==2) return (int)n+1;
    if (m->blocked) { --m->blocked; return 0; }
    if (n>m->fragment) n=m->fragment;
    assert(n<=sizeof(m->tx)-m->txn); memcpy(m->tx+m->txn,in,n); m->txn+=n; return (int)n;
}
static uint64_t now(void *p) { return ((struct mock *)p)->time; }
static void pause_for(void *p,uint32_t n) {
    struct mock *m=p; assert(n && n<=100); ++m->pauses;
    if (m->fault!=3) m->time+=n;
}
static struct mock m;
static struct fb_io io={&m,receive,transmit,now,pause_for};
static void reset(void) { memset(&m,0,sizeof(m)); m.fragment=600; }
static void put32(uint8_t *p,uint32_t n) {
    p[0]=(uint8_t)n; p[1]=(uint8_t)(n>>8); p[2]=(uint8_t)(n>>16); p[3]=(uint8_t)(n>>24);
}
static void tlvhead(uint8_t *p,unsigned type,size_t n) { put32(p,((uint32_t)(n-4)<<8)|type); }
int main(void) {
    uint8_t out[FB_COMMAND_MAX],payload[256]; size_t used;
    memset(payload,0xa5,sizeof(payload));
    for (size_t n=0;n<=255;++n) {
        CHECK(fb_encode_command(0xfc00,payload,n,out,sizeof(out),&used)==0);
        CHECK(used==n+4 && out[0]==1 && out[1]==0 && out[2]==0xfc && out[3]==n);
        CHECK(!memcmp(out+4,payload,n));
        CHECK(fb_encode_command(0xfc00,payload,n,out,n+3,&used)==FB_ARGUMENT && !used);
    }
    CHECK(fb_encode_command(0,NULL,1,out,sizeof(out),&used)==FB_ARGUMENT);
    CHECK(fb_encode_command(0,payload,256,out,sizeof(out),&used)==FB_ARGUMENT);
    CHECK(fb_encode_command(0,NULL,0,NULL,0,&used)==FB_ARGUMENT);
    CHECK(fb_encode_command(0,NULL,0,out,sizeof(out),NULL)==FB_ARGUMENT);
    struct fb_event event;
    for (unsigned len=0;len<=255;++len) for (unsigned frag=1;frag<=16;frag*=2) {
        reset(); m.fragment=frag; m.rx[0]=4; m.rx[1]=0xff; m.rx[2]=(uint8_t)len;
        memset(m.rx+3,0x4c,len); m.rxn=len+3;
        CHECK(fb_read_event(&io,&event,1000)==0 && event.code==0xff && event.length==len);
        for (unsigned i=0;i<len;++i) assert(event.data[i]==0x4c);
        CHECK(m.rxpos==m.rxn);
    }
    for (unsigned cut=0;cut<17;++cut) {
        reset(); m.rx[0]=4; m.rx[1]=0xff; m.rx[2]=14; m.rxn=cut;
        CHECK(fb_read_event(&io,&event,200)==FB_TIMEOUT && !event.code && !event.length);
    }
    const uint8_t rejected[]={0,1,2,3,5,0xfc,0xfd,0xfe,0xff};
    for (unsigned i=0;i<sizeof(rejected);++i) {
        reset(); m.rx[0]=rejected[i]; m.rxn=1;
        CHECK(fb_read_event(&io,&event,200)==FB_UNSUPPORTED && m.rxpos==1);
    }
    for (int fault=1;fault<=2;++fault) {
        reset(); m.fault=fault;
        CHECK(fb_read_event(&io,&event,100)==FB_IO);
        CHECK(fb_send_command(&io,0xfc00,payload,1,100)==FB_IO);
    }
    reset(); m.fault=3; CHECK(fb_read_event(&io,&event,100)==FB_TIMEOUT && m.reads==FB_POLL_MAX);
    reset(); m.fault=3; m.fragment=0;
    CHECK(fb_send_command(&io,0xfc00,payload,1,100)==FB_TIMEOUT && m.writes==FB_POLL_MAX);
    reset(); m.time=UINT64_MAX-10;
    CHECK(fb_read_event(&io,&event,100)==FB_ARGUMENT && !m.reads);
    reset(); CHECK(fb_read_event(&io,&event,0)==FB_ARGUMENT && !m.reads);
    CHECK(fb_read_event(&io,&event,FB_TIMEOUT_MAX_US+1)==FB_ARGUMENT && !m.reads);
    CHECK(fb_read_event(NULL,&event,100)==FB_ARGUMENT);
    CHECK(fb_read_event(&io,NULL,100)==FB_ARGUMENT);
    reset(); m.rx[0]=4; m.rx[1]=0xff; m.rxn=3; m.step=200;
    CHECK(fb_read_event(&io,&event,100)==FB_TIMEOUT); /* late completed byte */
    reset(); m.step=200;
    CHECK(fb_send_command(&io,0xfc00,payload,1,100)==FB_TIMEOUT);
    reset(); m.time=UINT64_MAX-200; m.step=300;
    CHECK(fb_send_command(&io,0xfc00,payload,1,100)==FB_TIMEOUT); /* backwards/wrapped clock */
    for (unsigned frag=1;frag<=32;++frag) {
        reset(); m.fragment=frag; m.blocked=2;
        CHECK(fb_send_command(&io,0xfc00,(uint8_t[]){0x19},1,1000)==0);
        CHECK(m.txn==5 && !memcmp(m.tx,(uint8_t[]){1,0,0xfc,1,0x19},5));
    }
    struct fb_version version;
    event=(struct fb_event){.code=0xff,.length=14,.data={0,2,1,0,0,0,3,0,1,2,0x10,0x32,0,0}};
    CHECK(fb_decode_version(&event,&version)==0 && version.product==1 && version.patch==3 &&
          version.rom==0x201 && version.soc==0x3210 && version.firmware_suffix==0x21);
    for (unsigned i=0;i<256;++i) if (i!=14) {
        event.length=(uint8_t)i; CHECK(fb_decode_version(&event,&version)==FB_PROTOCOL && !version.soc);
    }
    event.length=14; event.data[1]=0x19; CHECK(fb_decode_version(&event,&version)==FB_PROTOCOL);
    event.data[1]=2; event.data[8]=event.data[9]=0; CHECK(fb_decode_version(&event,&version)==FB_PROTOCOL);
    event=(struct fb_event){.code=0xff,.length=3,.data={0,4,0}};
    CHECK(fb_decode_tlv_response(&event)==0);
    for (unsigned i=1;i<=255;++i) { event.data[2]=(uint8_t)i; CHECK(fb_decode_tlv_response(&event)==FB_CONTROLLER); }
    event.length=2; CHECK(fb_decode_tlv_response(&event)==FB_PROTOCOL);
    uint8_t patch[40]={0},nvm[33]={0}; struct fb_tlv_info info;
    tlvhead(patch,1,sizeof(patch)); put32(patch+8,12); patch[14]=3; patch[16]=1; patch[18]=1; patch[19]=2;
    CHECK(fb_inspect_tlv(patch,sizeof(patch),&info)==0 && info.type==1 && info.download_mode==3 && info.rom==0x201);
    for (size_t n=0;n<sizeof(patch);++n) CHECK(fb_inspect_tlv(patch,n,&info)!=0 && !info.type);
    patch[14]=4; CHECK(fb_inspect_tlv(patch,sizeof(patch),&info)==FB_UNSUPPORTED); patch[14]=0;
    put32(patch+8,13); CHECK(fb_inspect_tlv(patch,sizeof(patch),&info)==FB_PROTOCOL);
    tlvhead(nvm,2,sizeof(nvm)); nvm[4]=17; nvm[6]=3; nvm[19]=27; nvm[21]=2;
    CHECK(fb_inspect_tlv(nvm,sizeof(nvm),&info)==0 && info.nvm_tags==2);
    uint8_t saved[33]; memcpy(saved,nvm,sizeof(nvm));
    CHECK(fb_inspect_tlv(nvm,sizeof(nvm),&info)==0 && !memcmp(saved,nvm,sizeof(nvm)));
    for (size_t n=4;n<sizeof(nvm);++n) {
        uint8_t short_nvm[33]; memcpy(short_nvm,nvm,sizeof(nvm)); tlvhead(short_nvm,2,n);
        int rc=fb_inspect_tlv(short_nvm,n,&info);
        CHECK(n==19 ? rc==0 : rc!=0); /* one complete tag is structurally valid */
    }
    nvm[6]=255; CHECK(fb_inspect_tlv(nvm,sizeof(nvm),&info)==FB_PROTOCOL); nvm[6]=3;
    nvm[19]=17; CHECK(fb_inspect_tlv(nvm,sizeof(nvm),&info)==FB_PROTOCOL);
    nvm[19]=27; nvm[21]=0; CHECK(fb_inspect_tlv(nvm,sizeof(nvm),&info)==FB_PROTOCOL);
    nvm[0]=3; CHECK(fb_inspect_tlv(nvm,sizeof(nvm),&info)==FB_UNSUPPORTED);
    CHECK(fb_inspect_tlv(nvm,FB_FIRMWARE_MAX+1,&info)==FB_ARGUMENT);
    for (size_t n=1;n<=243;++n) {
        CHECK(fb_encode_tlv_segment(payload,n,out,sizeof(out),&used)==0);
        CHECK(used==n+6 && out[0]==1 && out[2]==0xfc && out[3]==n+2 && out[4]==0x1e && out[5]==n);
        CHECK(!memcmp(out+6,payload,n));
    }
    CHECK(fb_encode_tlv_segment(payload,0,out,sizeof(out),&used)==FB_ARGUMENT);
    CHECK(fb_encode_tlv_segment(payload,244,out,sizeof(out),&used)==FB_ARGUMENT);
    CHECK(fb_encode_tlv_segment(payload,243,out,248,&used)==FB_ARGUMENT && !used);
    /* Deterministic malformed TLVs, all caller buffers remain bounded. */
    uint32_t state=1;
    for (unsigned k=0;k<5000;++k) {
        uint8_t bytes[256]; size_t n=k%sizeof(bytes);
        for (size_t j=0;j<n;++j) { state=state*1664525u+1013904223u; bytes[j]=(uint8_t)(state>>24); }
        if (n>=4 && (k&1)) tlvhead(bytes,1+k%3,n);
        int rc=fb_inspect_tlv(bytes,n,&info);
        CHECK(rc<=0);
    }
    printf("protocol: %u assertions passed\n",cases);
    return 0;
}
'''


def run():
    with tempfile.TemporaryDirectory(prefix="bt-fajita-test-") as tmp:
        path = Path(tmp)
        for header in ("kern/startup.h", "kern/clock.h", "kern/thread_call.h",
                       "libkern/libkern.h", "mach/mach_types.h", "pexpert/pexpert.h", "sys/systm.h", "vm/memory_types.h"):
            dest = path / header
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("/* Mock declarations are in the harness. */\n")
        platform = path / "platform.c"
        platform.write_text(PLATFORM + '\n#include "' + (BT / "hakios.bt_fajita.c").as_posix() + '"\n'
                            + '#include "' + (ROOT / "drivers/bluetooth/hakios.bt.c").as_posix() + '"\n'
                            + PLATFORM_TEST)
        protocol = path / "protocol.c"
        protocol.write_text(PROTOCOL_TEST)
        flags = [os.environ.get("CC", "clang"), "-std=c11", "-D_GNU_SOURCE", "-g", "-O1",
                 "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                 "-fno-omit-frame-pointer", "-I", str(path), "-I", str(BT)]
        builds = [("platform-common", [str(platform)]),
                  ("platform-exclusive", ["-DHAKIOS_BT_FAJITA", str(platform)]),
                  ("protocol", [str(protocol), str(BT / "hakios.bt_fajita_protocol.c")])]
        for name, sources in builds:
            binary = path / name
            subprocess.run(flags + sources + ["-o", str(binary)], check=True, timeout=60)
            subprocess.run([str(binary)], check=True, timeout=30,
                           env={**os.environ, "ASAN_OPTIONS": "detect_leaks=1:halt_on_error=1",
                                "UBSAN_OPTIONS": "halt_on_error=1"})
    print("Bluetooth host tests PASS; no UART provider, radio or Darwin functionality claimed.")


if __name__ == "__main__":
    run()
