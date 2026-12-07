#!/usr/bin/env python3
"""Host-only tests of the actual fajita CCI/IMX371 C and XNU authorization entry.
Run under Linux/WSL with python3 -I. No phone or shared kernel build.
Optional --reference PATH checks sensor register facts against pinned imx371.c;
reference text is parsed as DATA only, never imported or executed.
A mocked DMA provider tests orchestration, NOT real frame production.
"""
import argparse
from pathlib import Path
import os
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "devices/fajita/drivers/camera"

STUB = r'''
#ifndef HOST_PEXPERT_H
#define HOST_PEXPERT_H
#include <stdint.h>
#include <stddef.h>
struct host_pe_state { struct { uintptr_t v_baseAddr; } video; };
extern struct host_pe_state PE_state;
int PE_parse_boot_argn(const char *, void *, int);
uint64_t host_midr(void);
#define __builtin_arm_rsr64(x) host_midr()
#endif
'''

TEST = r'''
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "pexpert/pexpert.h"
#include "hakios.camera_imx371.h"
struct host_pe_state PE_state;
static uint64_t midr = 0x517f803c;
static unsigned args[4] = {2,1,1,0}, present = 15;
uint64_t host_midr(void) { return midr; }
int PE_parse_boot_argn(const char *name, void *out, int len) {
    const char *names[] = {"cam", "cam_power", "cam_raw", "cam_fake"};
    assert(len == 4);
    for (unsigned i=0;i<4;i++) if (!strcmp(names[i],name)) {
        if (!(present & (1u<<i))) return 0;
        *(uint32_t *)out=args[i]; return 1;
    }
    return 0;
}
struct sim {
    uint32_t irq, clear, q[2][4], count[2], exec[2], sensor[65536];
    unsigned calls, fail_at, writes, stream_on, stream_off, reset_seen;
    unsigned claimed, prepared, armed, waited, held, quiesced, restored, released;
    unsigned bad_id, nack, timeout, fifo_bad, inherited, allones, wrong_count;
    unsigned fail_stage, bad_format, missing_io, restore_quiet, force_restore_error;
    uint64_t elapsed;
};
static struct sim s;
static unsigned char *buffer;
static struct fajita_raw_frame frame;
static unsigned cases;
static void reset(void) {
    memset(&s,0,sizeof(s)); memset(&frame,0,sizeof(frame));
    PE_state.video.v_baseAddr=0x9d400000;
    midr=0x517f803c; present=15; args[0]=2; args[1]=args[2]=1; args[3]=0;
}
static int fail(void) { ++s.calls; return s.fail_at && s.calls == s.fail_at; }
static int rd(void *ctx,uint32_t off,uint32_t *v) {
    assert(ctx==&s && off<0x4000 && !(off&3));
    if (fail()) return -1;
    if (s.allones) { *v=0xffffffff; return 0; }
    *v=0;
    if (off==0xc0c) *v=s.irq;
    else if (off==0x304 || off==0x404) {
        *v=s.count[(off-0x304)/0x100];
        if (s.inherited) *v=1;
        if (s.wrong_count && *v) ++*v;
    } else if (off==0x11c) *v=s.irq & 1 ? 1 : s.waited; /* overridden below */
    else if (off==0x118) *v=s.bad_id ? 0x00990310 : 0x00710310;
    return 0;
}
static unsigned fifo_level;
static int read32(void *ctx,uint32_t off,uint32_t *v) {
    int ret=rd(ctx,off,v);
    if (ret || s.allones) return ret;
    if (off==0x11c) *v=fifo_level + (s.fifo_bad && fifo_level ? 1 : 0);
    if (off==0x118) fifo_level=0;
    return 0;
}
static int write32(void *ctx,uint32_t off,uint32_t v) {
    assert(ctx==&s && off<0x4000 && !(off&3));
    if (fail()) return -1;
    ++s.writes;
    if (off==0xc08) s.clear=v;
    else if (off==0xc00) s.irq &= ~s.clear;
    else if (off==0x004) {
        assert(v==0x0f73f3f7 || v==0x3f1);
        s.irq=1u<<24; s.count[0]=s.count[1]=0; fifo_level=0;
    } else if (off==0x034) { assert(v==1); s.irq=1u<<25; }
    else if (off==0x310 || off==0x410) {
        unsigned q=(off-0x310)/0x100;
        assert(s.count[q]<4); s.q[q][s.count[q]++]=v;
    } else if (off==0x300 || off==0x400) {
        s.exec[(off-0x300)/0x100]=v;
    } else if (off==8) {
        assert(v==1 || v==2);
        unsigned q=v==2;
        assert(s.count[q]==s.exec[q] && s.q[q][0]==0x101);
        if (q) {
            assert(s.q[q][1]==0x2a && s.count[q]==2);
            fifo_level=1;
            s.irq=1;
        } else {
            assert(s.count[q]>=3 && s.q[q][s.count[q]-1]==0x108);
            unsigned cmd=s.q[q][1], len=(cmd>>4)&15;
            unsigned reg=((cmd>>8)&255)*256+((cmd>>16)&255);
            assert((cmd&15)==9 && len>=2 && len<=4);
            if (len==2) { assert(reg==0x16); }
            else {
                assert(!s.bad_id);
                unsigned value=cmd>>24;
                s.sensor[reg]=value;
                if (len==4) s.sensor[reg+1]=s.q[q][2]&255;
                if (reg==0x103) { assert(value==1); s.reset_seen=1; }
                if (reg==0x100 && value==1) { assert(s.armed); ++s.stream_on; }
                if (reg==0x100 && !value) ++s.stream_off;
                assert(reg!=0xa00 && reg!=0xa02); /* no OTP control */
            }
            s.irq=1u<<4;
        }
        s.count[q]=0;
        if (s.nack) s.irq |= 1u<<27; /* completion AND error */
        if (s.timeout) s.irq=0;
    }
    return 0;
}
static void delay(void *ctx,uint32_t us) {
    assert(ctx==&s && (us==10 || us==12000)); s.elapsed+=us;
}
static int claim(void *ctx) { assert(ctx==&s); ++s.claimed; return s.fail_stage==1 ? FC_BUSY : 0; }
static int prepare(void *ctx,struct fajita_cci_io *io) {
    assert(ctx==&s); ++s.prepared;
    *io=(struct fajita_cci_io){&s,read32,write32,delay};
    if (s.missing_io) io->read32=NULL;
    return s.fail_stage==2 ? FC_IO : 0;
}
static unsigned value16(unsigned reg) { return s.sensor[reg]*256+s.sensor[reg+1]; }
static int allocate(void *ctx,struct fajita_raw_format *f,void **p,size_t *cap,uint64_t *iova) {
    assert(ctx==&s && s.reset_seen && !s.stream_on && !s.armed);
    assert(f->width==4656 && f->height==3456 && f->bayer==FC_BAYER_BGGR);
    assert(value16(0x034c)==4656 && value16(0x034e)==3456);
    assert(value16(0x040a)==20 && value16(0x040e)==3456);
    assert(value16(0x0342)==6032 && value16(0x0340)==3552);
    assert(s.sensor[0x0112]==10 && s.sensor[0x0113]==10 && s.sensor[0x0114]==3);
    assert(value16(0x0600)==0 && s.sensor[0x0101]==3 && s.sensor[0x0220]==0);
    assert(value16(0x0202)==1600 && value16(0x020e)==1024);
    assert(value16(0x0820)==5232 && value16(0x0136)==0x1800);
    f->encoding=FC_RAW10_CSI2; f->stride=5824; f->bytes=f->stride*f->height;
    *p=buffer; *cap=f->bytes; *iova=0x20000000;
    switch(s.bad_format) {
    case 1:f->height=3496;break;
    case 2:f->stride=5816;break;
    case 3:f->stride=FAJITA_RAW_MAX_STRIDE+16;break;
    case 4:f->bytes--;break;
    case 5:f->encoding=99;break;
    case 6:*cap=f->bytes-1;break;
    case 7:*iova=0xffffffff;break;
    case 8:*iova=0x100000000ULL;break;
    case 9:*iova=0;break;
    case 10:*p=NULL;break;
    case 11:*cap=SIZE_MAX;break;
    case 12:*iova=0xfffff000;break;
    case 13:*p=buffer+1;break;
    case 14:f->width=1;break;
    case 15:f->encoding=FC_RAW10_LE16;break; /* packed stride too small */
    case 16:f->encoding=FC_RAW10_LE16;f->stride=9312;f->bytes=f->stride*f->height;*cap=f->bytes;break;
    case 17:f->bayer=99;break;
    }
    return s.fail_stage==9 ? FC_IO : 0;
}
static int arm(void *ctx,const struct fajita_raw_format *f,void *p,size_t cap,uint64_t iova) {
    assert(ctx==&s && p==buffer && cap==f->bytes && iova==0x20000000);
    assert(f->bayer==FC_BAYER_BGGR && !s.stream_on); ++s.armed;
    return s.fail_stage==3 ? FC_IO : 0;
}
static int wait_frame(void *ctx,uint32_t timeout,size_t *received) {
    assert(ctx==&s && timeout==500000 && s.stream_on && s.armed); ++s.waited;
    *received=s.bad_format==16 ? 9312u*3456u : 5824u*3456u;
    if (s.fail_stage==4) return FC_TIMEOUT;
    if (s.fail_stage==5) --*received;
    return 0;
}
static int hold_reset(void *ctx) { assert(ctx==&s); ++s.held; return s.fail_stage==6 ? FC_IO : 0; }
static int quiesce(void *ctx,uint32_t timeout) {
    assert(ctx==&s && timeout==500000 && s.held); ++s.quiesced;
    return s.fail_stage==7 ? FC_TIMEOUT : 0;
}
static int restore(void *ctx,int quiet) {
    assert(ctx==&s && s.held && s.quiesced); ++s.restored; s.restore_quiet=quiet;
    return s.fail_stage==8 || s.force_restore_error ? FC_IO : 0;
}
static void release(void *ctx) { assert(ctx==&s && s.restored && s.restore_quiet); ++s.released; }
static const struct fajita_camera_ops ops={&s,claim,prepare,allocate,arm,wait_frame,hold_reset,quiesce,restore,release};
static int run(void) { fifo_level=0; return hakios_camera_imx371_capture(&ops,&frame); }
static void refused(void) {
    assert(run()==FC_DENIED && !s.calls && !s.claimed && !frame.valid); ++cases;
}
static void verify_reference(void);
int main(void) {
    buffer=aligned_alloc(4096,(FAJITA_RAW_MAX_BYTES+4095u)&~4095u); assert(buffer);
    memset(buffer,0xa5,FAJITA_RAW_MAX_BYTES); /* fixture ONLY, never camera output */
    reset(); assert(run()==0 && frame.valid && s.stream_on==1 && s.stream_off==1);
    assert(s.held && s.quiesced && s.restored && s.released && s.elapsed==12000);
    verify_reference();
    unsigned calls=s.calls; ++cases;
    unsigned char dest[16]={0};
    assert(!fajita_camera_frame_read(&frame,frame.format.bytes-16,dest,16));
    for(unsigned i=0;i<16;i++) assert(dest[i]==0xa5);
    assert(fajita_camera_frame_read(&frame,frame.format.bytes,dest,1)==FC_INVALID);
    assert(fajita_camera_frame_read(&frame,SIZE_MAX,dest,16)==FC_INVALID);
    assert(fajita_camera_frame_read(&frame,0,dest,SIZE_MAX)==FC_INVALID);
    assert(!fajita_camera_frame_read(&frame,frame.format.bytes,NULL,0));
    frame.valid=0; assert(fajita_camera_frame_read(&frame,0,dest,16)==FC_INVALID); ++cases;
    for(unsigned i=0;i<3;i++) { reset();present&=~(1u<<i);refused(); }
    for(unsigned i=0;i<4;i++) { reset();args[i]=0xffffffff;refused(); }
    for(unsigned i=0;i<3;i++) { reset();args[0]=i==2?3:i;refused(); }
    reset();midr=0x410fd034;refused();
    reset();midr=0x517f804c;refused();
    reset();PE_state.video.v_baseAddr=0xe1000000;refused();
    reset();assert(hakios_camera_imx371_capture(NULL,&frame)==FC_UNAVAILABLE && !s.calls);++cases;
    reset();assert(hakios_camera_imx371_capture(&ops,NULL)==FC_INVALID && !s.calls);++cases;
    reset();s.fail_stage=2;s.force_restore_error=1;
    assert(run()==FC_CLEANUP&&!frame.valid&&frame.report.phase==FC_PHASE_PREPARE&&frame.report.primary==FC_IO&&frame.report.restore==FC_IO&&!s.released);++cases;
    reset();s.fail_stage=4;s.force_restore_error=1;
    assert(run()==FC_CLEANUP&&!frame.valid&&frame.report.phase==FC_PHASE_WAIT&&frame.report.primary==FC_TIMEOUT&&frame.report.restore==FC_IO&&!s.released);++cases;
    for(unsigned stage=1;stage<=9;stage++) {
        reset();s.fail_stage=stage;assert(run()!=0 && !frame.valid);
        if(stage==1) assert(!s.prepared && !s.restored && !s.released);
        else assert(s.held && s.quiesced && s.restored);
        if(stage>=6 && stage<=8) assert(!s.released);
        if(stage==7) assert(!s.restore_quiet);
        ++cases;
    }
    for(unsigned format=1;format<=15;format++) {
        reset();s.bad_format=format;assert(run()==FC_FRAME && !frame.valid && !s.stream_on);
        assert(s.restored && s.released);++cases;
    }
    reset();s.bad_format=16;assert(run()==0 && frame.valid);++cases;
    reset();s.bad_id=1;assert(run()==FC_ID && !s.reset_seen && !s.stream_on && !frame.valid);++cases;
    reset();s.inherited=1;assert(run()==FC_BUSY && !s.writes && !frame.valid);++cases;
    reset();s.allones=1;assert(run()==FC_IO && !s.writes && !frame.valid);++cases;
    reset();s.missing_io=1;assert(run()==FC_INVALID && !s.calls && !frame.valid);++cases;
    reset();s.fifo_bad=1;assert(run()==FC_IO && !s.reset_seen && !frame.valid);++cases;
    reset();s.wrong_count=1;assert(run()==FC_IO && !s.reset_seen && !frame.valid);++cases;
    reset();s.nack=1;assert(run()==FC_IO && !s.reset_seen && !frame.valid);++cases;
    reset();s.timeout=1;assert(run()==FC_TIMEOUT && s.elapsed==100000 && !frame.valid);++cases;
    /* Every read/write in the successful sequence, including shutdown. */
    for(unsigned fault=1;fault<=calls;fault++) {
        reset();s.fail_at=fault;
        int ret=run();
        if(!ret) { fprintf(stderr,"unhandled I/O failure %u/%u\n",fault,calls); abort(); }
        assert(!frame.valid && s.held && s.quiesced && s.restored);
        assert(s.calls<50000 && s.elapsed<=212000); ++cases;
    }
    free(buffer);
    printf("IMX371: %u host cases passed; %u per-I/O fault positions; no real DMA or phone validation\n",cases,calls);
    return 0;
}
'''

def reference_check(path):
    if path is None:
        return "static void verify_reference(void) {}\n"
    text = path.read_text(encoding="utf-8")
    entries = {}
    implementation = (DIR / "hakios.camera_imx371.c").read_text(encoding="utf-8")
    for name, ours in (("mode_common_regs", "tuning"), ("mode_4656x3496_regs", "mode_program")):
        match = re.search(r"\b" + name + r"\[\]\s*=\s*\{(.*?)\n\};", text, re.S)
        if not match:
            raise ValueError("reference lacks " + name)
        pairs = re.findall(r"CCI_REG8\((0x[0-9A-Fa-f]+)\),\s*(0x[0-9A-Fa-f]+)", match[1])
        if len(pairs) < 80:
            raise ValueError("reference table unexpectedly short")
        expected = [(int(a, 16), int(b, 16)) for a, b in pairs]
        authored = re.search(r"\b" + ours + r"\[\]\s*=\s*\{(.*?)\n\};", implementation, re.S)
        actual = [(int(a, 0), int(b, 0)) for a, b in re.findall(r"\{(0x[0-9a-f]+),\s*(0x[0-9a-f]+|[0-9]+)\}", authored[1])]
        if actual != expected:
            raise ValueError("register values/order mismatch: " + name)
        entries.update(expected)
    # Explicit reference control-handler defaults supersede the table defaults.
    entries.update({0x0202: 0x06, 0x0203: 0x40, 0x020e: 0x04, 0x020f: 0})
    checks = "\n".join(f"assert(s.sensor[0x{reg:04x}] == 0x{value:02x});" for reg, value in entries.items())
    return "static void verify_reference(void) {\n" + checks + "\n}\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="hakios-imx371-host-") as td:
        tmp = Path(td)
        (tmp / "pexpert").mkdir()
        (tmp / "pexpert/pexpert.h").write_text(STUB)
        (tmp / "test.c").write_text(TEST + reference_check(args.reference))
        exe = tmp / "imx371-test"
        command = [os.environ.get("CC", "clang"), "-std=c11", "-g", "-O1",
                   "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                   "-fno-omit-frame-pointer", "-I", str(tmp), "-I", str(DIR)]
        command += [str(DIR / name) for name in ("hakios.camera_imx371.c", "hakios.camera_imx371_capture.c", "hakios.camera_imx371_xnu.c")]
        subprocess.run(command + [str(tmp / "test.c"), "-o", str(exe)], check=True, cwd=tmp)
        subprocess.run([str(exe)], check=True, cwd=tmp)
    print("Compiled real C sources unchanged; isolated temporary host build removed.")

if __name__ == "__main__":
    main()
