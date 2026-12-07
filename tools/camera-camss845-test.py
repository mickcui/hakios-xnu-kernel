#!/usr/bin/env python3
"""Compile actual SDM845 CAMSS/SMMU components with ASan/UBSan, host MMIO only.
No phone operations and no shared kernel build. Run python3 -I under Linux/WSL.
"""
from pathlib import Path
import os
import subprocess
import tempfile
ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / 'devices/fajita/drivers/camera'
TEST = r'''
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "hakios.camera_camss845.h"
static uint32_t mmio[4][0x80000/4], initial[0x80000/4];
static unsigned calls,fail_at,writes,timeout,ones,corrupt,delays;
static uint32_t sync_status;
static unsigned sticky_fsr;
static unsigned failed_op;
static uint32_t failed_off,failed_value,failed_mask,last_write_off,last_write_value;
static unsigned last_write_call;
static uint64_t usec;
static struct fajita_camss cam;
static struct fajita_smmu sm;
static unsigned cases;
static int read32(void *ctx,unsigned b,uint32_t off,uint32_t *v) {
    assert(ctx==mmio && b<4 && off<fajita_cam_span[b] && !(off&3));
    if (++calls==fail_at) {
        failed_op=FC_SMMU_DIAG_READ;failed_off=off;failed_value=0;failed_mask=0;
        if(last_write_call && last_write_call==calls-1 && last_write_off==off) {
            failed_value=last_write_value;failed_mask=UINT32_MAX;
            if(sm.diag_binding && off==sm.cb_base+0x10) failed_mask=~0x60u;
            if(sm.diag_restoring && off==sm.cb_base+0x58) { failed_mask=0xc00001feu; failed_value=0; }
        } else if(off==0x407f4)failed_mask=1;
        else if((sm.diag_restoring || (sm.diag_binding && sm.context_attempted)) &&
                off>=0x800 && off<0x1000) {
            for(unsigned k=0;k<sm.matches;++k) {
                if(off==0x800+4*sm.smr_index[k]) {
                    failed_mask=UINT32_MAX;failed_value=sm.smr_old[k];
                }
                if(off==0xc00+4*sm.smr_index[k]) {
                    failed_mask=UINT32_MAX;failed_value=sm.s2cr_old[k];
                }
            }
        }
        *v=0xdeadbeef; /* A failed callback's output is NOT an observation. */
        return -1;
    }
    *v=ones ? 0xffffffff : mmio[b][off/4]; return 0;
}
static int write32(void *ctx,unsigned b,uint32_t off,uint32_t v) {
    assert(ctx==mmio && b<4 && off<fajita_cam_span[b] && !(off&3));
    if (++calls==fail_at) {
        failed_op=FC_SMMU_DIAG_WRITE;failed_off=off;failed_value=v;failed_mask=UINT32_MAX;return -1;
    }
    last_write_call=calls;last_write_off=off;last_write_value=v;
    ++writes;
    if (b==FC_APPS_SMMU) {
        /* No global config/reset, global fault ACK or global TLB operations. */
        assert(off>=0x800);
        if (off==0x40058) { if(!sticky_fsr)mmio[b][off/4]&=~v; }
        else mmio[b][off/4]=corrupt ? v^1u : v;
        if (off==0x407f0) mmio[b][0x407f4/4]=timeout ? sync_status : 0;
    } else {
        mmio[b][off/4]=v;
        if (b==FC_CSID0 && off==0x10 && !timeout) mmio[b][0x70/4]=1;
        if (b==FC_VFE0 && off==0x18 && !timeout) {
            assert(v==0x3f9f); mmio[b][0x6c/4]=0x80000000;
        }
        if (b==FC_VFE0 && off==0x64) mmio[b][0x6c/4]&=~v;
        if (b==FC_CSID0 && off==0x78) mmio[b][0x70/4]&=~v;
    }
    return 0;
}
static void delay(void *ctx,uint32_t us) {
    assert(ctx==mmio && (us==10 || us==5000)); ++delays;usec+=us;
}
static const struct fajita_cam_io io={mmio,read32,write32,delay};
static struct fajita_raw_format fmt={4656,3456,5824,5824u*3456u,FC_RAW10_CSI2,FC_BAYER_BGGR};
static void reset(void) {
    memset(mmio,0,sizeof(mmio));memset(&cam,0,sizeof(cam));memset(&sm,0,sizeof(sm));
    calls=fail_at=writes=timeout=ones=corrupt=delays=sticky_fsr=0;usec=0;sync_status=1;
    failed_op=failed_off=failed_value=failed_mask=last_write_call=last_write_off=last_write_value=0;
    mmio[FC_APPS_SMMU][0x20/4]=(1u<<30)|(1u<<27)|16u;
    mmio[FC_APPS_SMMU][0x24/4]=(5u<<28)|8u;
    mmio[FC_APPS_SMMU][0x28/4]=(1u<<12)|0x222u;
    /* Existing display stream and context must survive unchanged. */
    mmio[FC_APPS_SMMU][0x800/4]=0x80000300;
    mmio[FC_APPS_SMMU][0xc00/4]=7;
    mmio[FC_APPS_SMMU][0x47000/4]=1;
    memcpy(initial,mmio[FC_APPS_SMMU],sizeof(initial));
}
static void compare_restored(void) {
    const unsigned regs[]={0,0x10,0x20,0x24,0x28,0x2c,0x30,0x34,0x38,0x3c,0x58};
    for(unsigned i=0;i<16;i++) {
        assert(mmio[FC_APPS_SMMU][(0x800+4*i)/4]==initial[(0x800+4*i)/4]);
        assert(mmio[FC_APPS_SMMU][(0xc00+4*i)/4]==initial[(0xc00+4*i)/4]);
    }
    for(unsigned c=0;c<8;c++) {
        assert(mmio[FC_APPS_SMMU][(0x1000+4*c)/4]==initial[(0x1000+4*c)/4]);
        assert(mmio[FC_APPS_SMMU][(0x1800+4*c)/4]==initial[(0x1800+4*c)/4]);
        for(unsigned i=0;i<sizeof(regs)/sizeof(regs[0]);i++)
            assert(mmio[FC_APPS_SMMU][(0x40000+c*4096+regs[i])/4]==initial[(0x40000+c*4096+regs[i])/4]);
    }
}
static void failure(const struct fajita_smmu_failure *f,unsigned op,int code,
                    uint32_t off,uint32_t mask,uint32_t expected,uint32_t observed,unsigned valid) {
    assert(f->op==op && f->code==code && f->offset==off && f->mask==mask);
    assert(f->expected==expected && f->observed==observed && f->observed_valid==valid);
}
static void no_failure(const struct fajita_smmu_failure *f) {
    failure(f,FC_SMMU_DIAG_NONE,0,0,0,0,0,0);
}
static void same_failure(const struct fajita_smmu_failure *a,const struct fajita_smmu_failure *b) {
    failure(a,b->op,b->code,b->offset,b->mask,b->expected,b->observed,b->observed_valid);
}
static void callback_failure(const struct fajita_smmu_failure *f) {
    assert(failed_op==FC_SMMU_DIAG_READ || failed_op==FC_SMMU_DIAG_WRITE);
    assert(f->op==failed_op && f->code==FC_IO && f->offset==failed_off);
    assert(f->mask==failed_mask && f->expected==failed_value && !f->observed_valid && !f->observed);
}
static uint64_t walk(uint64_t *t,uint64_t tpa,uint64_t addr) {
    unsigned shifts[]={30,21,12}; uint64_t *level=t;
    for(unsigned n=0;n<3;n++) {
        uint64_t entry=level[(addr>>shifts[n])&511];
        if (!(entry&1)) return 0;
        assert((entry&3)==3);
        if (n==2) return entry;
        uint64_t pa=entry&0x000000fffffff000ULL;
        assert(pa>=tpa && pa<tpa+FC_SMMU_TABLE_BYTES);
        level=t+(pa-tpa)/8;
    }
    abort();
}
int main(void) {
    reset();assert(fajita_camss_stop(&cam)==FC_CLEANUP&&!writes);++cases;
    uint64_t *t=aligned_alloc(4096,FC_SMMU_TABLE_BYTES);assert(t);
    const uint64_t tpa=0xa0000000,bpa=0xb0000000;
    const size_t sizes[]={1,4096,4097,fmt.bytes,FAJITA_RAW_MAX_BYTES};
    for(unsigned k=0;k<sizeof(sizes)/sizeof(sizes[0]);k++) {
        size_t size=sizes[k],pages=(size+4095)/4096;
        assert(!fajita_smmu_build_tables(t,FC_SMMU_TABLE_BYTES,tpa,bpa,size));
        for(size_t p=0;p<pages;p++) {
            uint64_t e=walk(t,tpa,0x20000000+p*4096);
            assert((e&0x000000fffffff000ULL)==bpa+p*4096);
            assert((e&0x60000000000fffULL)==0x60000000000e03ULL);
        }
        assert(!walk(t,tpa,0x1ffff000));
        assert(!walk(t,tpa,0x20000000+pages*4096));
        assert(!walk(t,tpa,bpa));assert(!walk(t,tpa,tpa));++cases;
    }
    assert(fajita_smmu_build_tables(t,FC_SMMU_TABLE_BYTES-1,tpa,bpa,1)==FC_INVALID);
    assert(fajita_smmu_build_tables(t,FC_SMMU_TABLE_BYTES,tpa,tpa,1)==FC_INVALID);
    assert(fajita_smmu_build_tables(t,FC_SMMU_TABLE_BYTES,tpa,bpa,SIZE_MAX)==FC_INVALID);
    assert(fajita_smmu_build_tables(t,FC_SMMU_TABLE_BYTES,tpa,1ULL<<40,4096)==FC_INVALID);
    assert(fajita_smmu_build_tables(t,FC_SMMU_TABLE_BYTES,tpa,bpa+1,4096)==FC_INVALID);++cases;
    reset();assert(!fajita_smmu_bind(&sm,&io,tpa));assert(sm.active && sm.context==0 && sm.matches==6);
    const unsigned sid[]={0x808,0x810,0x818,0xc08,0xc10,0xc18};
    for(unsigned i=0;i<6;i++) {
        unsigned idx=sm.smr_index[i];
        assert(mmio[FC_APPS_SMMU][(0x800+idx*4)/4]==(0x80000000|sid[i]));
        assert(mmio[FC_APPS_SMMU][(0xc00+idx*4)/4]==0x03000000);
    }
    assert(!fajita_smmu_faulted(&sm));
    unsigned bind_calls=calls;
    assert(sm.context_selected && sm.cb_base==0x40000 && !sm.restore_attempted);
    no_failure(&sm.bind_failure);no_failure(&sm.restore_failure);
    assert(!fajita_smmu_restore(&sm,1) && !sm.dirty);compare_restored();
    unsigned restore_calls=calls-bind_calls;
    assert(sm.restore_attempted && !sm.diag_restoring);
    no_failure(&sm.bind_failure);no_failure(&sm.restore_failure);++cases;
    reset();assert(!fajita_smmu_bind(&sm,&io,tpa));unsigned quiet_calls=calls;
    assert(fajita_smmu_restore(&sm,0)==FC_CLEANUP && sm.dirty && sm.active && calls==quiet_calls);
    assert(sm.restore_attempted && !sm.diag_restoring);
    assert(sm.restore_failure.op==FC_SMMU_DIAG_QUIESCENCE && sm.restore_failure.code==FC_CLEANUP);
    assert(!sm.restore_failure.observed_valid);no_failure(&sm.bind_failure);
    struct fajita_smmu_failure quiet_failure=sm.restore_failure;
    assert(!fajita_smmu_restore(&sm,1) && !sm.dirty);compare_restored();
    same_failure(&sm.restore_failure,&quiet_failure);++cases;
    for(unsigned k=0;k<6;k++) {
        reset();mmio[FC_APPS_SMMU][0x804/4]=0x80000000|sid[k];
        assert(fajita_smmu_bind(&sm,&io,tpa)==FC_BUSY && !writes);++cases;
    }
    reset();mmio[FC_APPS_SMMU][0x804/4]=0x80080c10;
    assert(fajita_smmu_bind(&sm,&io,tpa)==FC_BUSY && !writes);++cases;
    reset();mmio[FC_APPS_SMMU][0]=1;
    assert(fajita_smmu_bind(&sm,&io,tpa)==FC_UNAVAILABLE && !writes);++cases;
    reset();mmio[FC_APPS_SMMU][0]=8;
    assert(fajita_smmu_bind(&sm,&io,tpa)==FC_UNAVAILABLE && !writes);++cases;
    reset();mmio[FC_APPS_SMMU][0x24/4]=0x40000008;
    assert(fajita_smmu_bind(&sm,&io,tpa)==FC_UNAVAILABLE && !writes);++cases;
    reset();for(unsigned i=0;i<8;i++)mmio[FC_APPS_SMMU][(0x40000+i*4096)/4]=1;
    assert(fajita_smmu_bind(&sm,&io,tpa)==FC_BUSY && !writes);++cases;
    reset();ones=1;assert(fajita_smmu_bind(&sm,&io,tpa)==FC_IO && !writes);
    failure(&sm.bind_failure,FC_SMMU_DIAG_READ,FC_IO,0,0,0,UINT32_MAX,1);
    assert(!sm.context_selected && !sm.restore_attempted);no_failure(&sm.restore_failure);++cases;
    reset();corrupt=1;assert(fajita_smmu_bind(&sm,&io,tpa)==FC_IO && sm.dirty);corrupt=0;
    failure(&sm.bind_failure,FC_SMMU_DIAG_READBACK,FC_IO,0x40000,UINT32_MAX,0,1,1);
    struct fajita_smmu_failure bind_failure=sm.bind_failure;
    assert(!fajita_smmu_restore(&sm,1));compare_restored();
    same_failure(&sm.bind_failure,&bind_failure);no_failure(&sm.restore_failure);++cases;
    /* A separate restore failure must not replace the original bind error. */
    reset();corrupt=1;assert(fajita_smmu_bind(&sm,&io,tpa)==FC_IO);corrupt=0;
    bind_failure=sm.bind_failure;fail_at=calls+1;
    assert(fajita_smmu_restore(&sm,1)==FC_CLEANUP && sm.restore_failed);
    callback_failure(&sm.restore_failure);same_failure(&sm.bind_failure,&bind_failure);
    struct fajita_smmu_failure restore_failure=sm.restore_failure;
    unsigned quarantined_calls=calls;fail_at=0;
    assert(fajita_smmu_restore(&sm,0)==FC_CLEANUP && calls==quarantined_calls);
    assert(fajita_smmu_restore(&sm,1)==FC_CLEANUP && calls==quarantined_calls);
    same_failure(&sm.restore_failure,&restore_failure);same_failure(&sm.bind_failure,&bind_failure);++cases;
    reset();timeout=1;sync_status=0x80000005;
    assert(fajita_smmu_bind(&sm,&io,tpa)==FC_TIMEOUT && sm.dirty && usec==100000);
    failure(&sm.bind_failure,FC_SMMU_DIAG_SYNC,FC_TIMEOUT,0x407f4,1,0,sync_status,1);
    bind_failure=sm.bind_failure;
    assert(fajita_smmu_restore(&sm,1)==FC_CLEANUP && sm.dirty && sm.restore_failed);timeout=0;
    failure(&sm.restore_failure,FC_SMMU_DIAG_SYNC,FC_TIMEOUT,0x407f4,1,0,sync_status,1);
    same_failure(&sm.bind_failure,&bind_failure);restore_failure=sm.restore_failure;
    quarantined_calls=calls;
    assert(fajita_smmu_restore(&sm,1)==FC_CLEANUP && calls==quarantined_calls);
    same_failure(&sm.restore_failure,&restore_failure);++cases;
    for(unsigned i=1;i<=bind_calls;i++) {
        reset();fail_at=i;int ret=fajita_smmu_bind(&sm,&io,tpa);
        /* bind_calls includes both fault-status reads after the successful bind. */
        int bind_ret=ret;
        if(!ret) ret=fajita_smmu_faulted(&sm);
        assert(ret!=0 && calls==i && sm.bind_result==bind_ret && !sm.diag_binding);
        if(bind_ret)callback_failure(&sm.bind_failure);
        else no_failure(&sm.bind_failure); /* Later monitoring is NOT a bind failure. */
        no_failure(&sm.restore_failure);bind_failure=sm.bind_failure;
        fail_at=0;assert(!fajita_smmu_restore(&sm,1));compare_restored();
        same_failure(&sm.bind_failure,&bind_failure);no_failure(&sm.restore_failure);++cases;
    }
    /* Every callback in restore, including writes and their readbacks. No retry
     * may touch MMIO after the first partial-retirement failure. */
    for(unsigned i=1;i<=restore_calls;i++) {
        reset();assert(!fajita_smmu_bind(&sm,&io,tpa));fail_at=calls+i;
        assert(fajita_smmu_restore(&sm,1)==FC_CLEANUP && sm.restore_failed && sm.dirty);
        assert(calls==fail_at && sm.restore_attempted && !sm.diag_restoring);
        no_failure(&sm.bind_failure);callback_failure(&sm.restore_failure);
        restore_failure=sm.restore_failure;quarantined_calls=calls;fail_at=0;
        assert(fajita_smmu_restore(&sm,1)==FC_CLEANUP && calls==quarantined_calls);
        same_failure(&sm.restore_failure,&restore_failure);++cases;
    }
    reset();assert(!fajita_smmu_bind(&sm,&io,tpa));corrupt=1;
    assert(fajita_smmu_restore(&sm,1)==FC_CLEANUP);
    failure(&sm.restore_failure,FC_SMMU_DIAG_READBACK,FC_IO,0x804,UINT32_MAX,0,1,1);
    no_failure(&sm.bind_failure);++cases;
    reset();assert(!fajita_smmu_bind(&sm,&io,tpa));ones=1;
    assert(fajita_smmu_restore(&sm,1)==FC_CLEANUP);
    failure(&sm.restore_failure,FC_SMMU_DIAG_READ,FC_IO,0,0,0,UINT32_MAX,1);
    no_failure(&sm.bind_failure);++cases;
    reset();assert(!fajita_smmu_bind(&sm,&io,tpa));ones=1;
    assert(fajita_smmu_faulted(&sm)==FC_IO);ones=0;
    no_failure(&sm.bind_failure);no_failure(&sm.restore_failure);
    assert(!fajita_smmu_restore(&sm,1));compare_restored();++cases;
    reset();assert(!fajita_smmu_bind(&sm,&io,tpa));
    mmio[FC_APPS_SMMU][0x40058/4]=2;assert(fajita_smmu_faulted(&sm)==FC_IO);
    no_failure(&sm.bind_failure);
    assert(!fajita_smmu_restore(&sm,1));compare_restored();no_failure(&sm.restore_failure);++cases;
    reset();assert(!fajita_smmu_bind(&sm,&io,tpa));sticky_fsr=1;
    mmio[FC_APPS_SMMU][0x40058/4]=2;
    assert(fajita_smmu_restore(&sm,1)==FC_CLEANUP && sm.restore_failed && sm.dirty);
    failure(&sm.restore_failure,FC_SMMU_DIAG_READBACK,FC_IO,0x40058,0xc00001feu,0,2,1);
    no_failure(&sm.bind_failure);restore_failure=sm.restore_failure;quarantined_calls=calls;
    assert(fajita_smmu_restore(&sm,1)==FC_CLEANUP && calls==quarantined_calls);
    same_failure(&sm.restore_failure,&restore_failure);++cases;
    reset();assert(!fajita_smmu_bind(&sm,&io,tpa));
    mmio[FC_APPS_SMMU][0x40058/4]=0x400;assert(!fajita_smmu_faulted(&sm));
    mmio[FC_APPS_SMMU][0x40058/4]=0x402;assert(fajita_smmu_faulted(&sm)==FC_IO);
    assert(!fajita_smmu_restore(&sm,1));assert(mmio[FC_APPS_SMMU][0x40058/4]==0x400);
    no_failure(&sm.restore_failure);++cases;
    reset();assert(!fajita_camss_arm(&cam,&io,&fmt,0x20000000,fmt.bytes));
    assert(cam.armed && mmio[0][0x814/4]==0xd5 && mmio[0][0x708/4]==15);
    assert(mmio[1][0x100/4]==0x232103 && mmio[1][0x300/4]==0x802bf007);
    assert(!mmio[1][0x600/4] && mmio[2][0x2214/4]==0x20000000);
    assert(mmio[2][0x2258/4]==fmt.bytes && mmio[2][0x2228/4]==0xff01);
    unsigned arm_calls=calls;
    assert(fajita_camss_wait_wm(&cam,0)==FC_INVALID);
    assert(fajita_camss_wait_wm(&cam,500001)==FC_INVALID);
    assert(fajita_camss_wait_wm(&cam,100)==FC_TIMEOUT);
    mmio[2][0x6c/4]|=1u<<9;mmio[2][0x2060/4]=1;mmio[1][0x40/4]=0x1200;
    assert(!fajita_camss_wait_wm(&cam,100) && cam.completed);
    assert(!fajita_camss_stop(&cam) && !cam.touched);
    assert(!mmio[0][0x814/4] && !mmio[0][0x818/4] && !mmio[2][0x2208/4]);++cases;
    reset();mmio[2][0x2208/4]=1;assert(fajita_camss_arm(&cam,&io,&fmt,0x20000000,fmt.bytes)==FC_BUSY && !writes);
    assert(cam.foreign_live && !cam.touched && fajita_camss_stop(&cam)==FC_CLEANUP && !writes);++cases;
    reset();mmio[1][0x300/4]=0x80000000;assert(fajita_camss_check_idle(&cam,&io)==FC_BUSY && !writes);
    assert(cam.foreign_live && fajita_camss_stop(&cam)==FC_CLEANUP && !writes);++cases;
    reset();assert(fajita_camss_arm(&cam,&io,&fmt,0xfffff000,fmt.bytes)==FC_INVALID && !writes);++cases;
    reset();timeout=1;assert(fajita_camss_arm(&cam,&io,&fmt,0x20000000,fmt.bytes)==FC_TIMEOUT && usec==100000);
    assert(fajita_camss_stop(&cam)==FC_CLEANUP && cam.touched);++cases;
    for(unsigned i=1;i<=arm_calls;i++) {
        reset();fail_at=i;assert(fajita_camss_arm(&cam,&io,&fmt,0x20000000,fmt.bytes)!=0);
        fail_at=0;
        if(cam.foreign_live)assert(fajita_camss_stop(&cam)==FC_CLEANUP);
        else assert(!fajita_camss_stop(&cam));
        ++cases;
    }
    for(unsigned kind=0;kind<5;kind++) {
        reset();assert(!fajita_camss_arm(&cam,&io,&fmt,0x20000000,fmt.bytes));
        mmio[2][0x6c/4]|=1u<<9;mmio[2][0x2060/4]=1;mmio[1][0x40/4]=0x1200;
        if(kind==0)mmio[1][0x20/4]=1u<<19;
        if(kind==1)mmio[2][0x70/4]=1u<<7;
        if(kind==2)mmio[2][0x205c/4]=1u<<13;
        if(kind==3)mmio[2][0x2064/4]=1u<<6;
        if(kind==4)mmio[1][0x40/4]|=1u<<2;
        assert(fajita_camss_wait_wm(&cam,100)==FC_IO && !cam.completed);
        assert(!fajita_camss_stop(&cam));++cases;
    }
    /* r7 hardware model: RX bit22 (UNMAPPED_VC_DT) + RDI bits5..8 (INFO_FRAME_DROP_*)
     * are non-fatal on Sony IMX371 and must allow WM0 completion. */
    reset();assert(!fajita_camss_arm(&cam,&io,&fmt,0x20000000,fmt.bytes));
    mmio[1][0x20/4]=0x004000ffu;mmio[1][0x40/4]=0x1330u;
    mmio[2][0x6c/4]|=1u<<9;mmio[2][0x2060/4]=1;
    assert(!fajita_camss_wait_wm(&cam,100) && cam.completed);
    /* Continuous rearm clears completed and programs WM0 + RDI0 reg_update. */
    assert(!fajita_camss_rearm_wm(&cam,0x20000000,fmt.bytes) && !cam.completed);
    assert(mmio[2][0x2214/4]==0x20000000 && mmio[2][0x2258/4]==fmt.bytes && mmio[2][0x4ac/4]==2);
    assert(fajita_camss_rearm_wm(&cam,0x20000001,fmt.bytes)==FC_INVALID);
    assert(!fajita_camss_stop(&cam));++cases;
    free(t);printf("CAMSS845: %u host cases passed; private page-table walk, SID conflict/restore, real register sequencing; NO real frame validation\n",cases);
}
'''

def main():
    with tempfile.TemporaryDirectory(prefix='hakios-camss845-host-') as td:
        tmp=Path(td)
        (tmp/'test.c').write_text(TEST)
        exe=tmp/'test'
        subprocess.run([os.environ.get('CC','clang'),'-std=c11','-O1','-g','-Wall','-Wextra','-Werror',
                        '-fsanitize=address,undefined','-fno-omit-frame-pointer','-I',str(DIR),
                        str(DIR/'hakios.camera_camss845.c'),str(tmp/'test.c'),'-o',str(exe)],check=True,cwd=tmp)
        subprocess.run([str(exe)],check=True,cwd=tmp)

if __name__=='__main__':main()
