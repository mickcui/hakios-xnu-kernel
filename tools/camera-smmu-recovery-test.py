#!/usr/bin/env python3
"""Actual SMMU C recovery/strict-readback tests; models are NOT firmware evidence.
Run with python3 -I on Linux/WSL. No phone commands or kernel/image writes.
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
#include <string.h>
#include "hakios.camera_camss845.c"
static uint32_t regs[0x80000/4], initial[0x80000/4];
static struct fajita_smmu s;
static unsigned writes, reads, cb_writes, smr_writes, s2cr_writes, bypass_writes, cases;
enum behavior { NORMAL, IGNORE_FAULT, NORMALIZE_FAULT, WRONG_TRANS_TYPE,
                WRONG_TRANS_CB, BYPASS_TO_FAULT, QCOM_FAULT, IGNORE_ALL };
static unsigned mode, fail_off, fail_write, fail_read, fail_after_effect, corrupt_restore;
static unsigned fail_value_enabled, read_after_write, race_after_fault;
static uint32_t fail_value, flip_off, flip_bits;
static unsigned off_log[512];
static uint32_t value_log[512];
static int is_s2cr(uint32_t off){return off>=0xc00 && off<0x1000;}
static int is_smr(uint32_t off){return off>=0x800 && off<0xc00;}
static uint32_t trans(void){return 0x03000000u|s.context;}
static void all_inactive(void) {
    for(unsigned k=0;k<s.matches;++k) {
        assert(!(s.smr_old[k]&0x80000000u));
        assert(regs[(0x800+4*s.smr_index[k])/4]==s.smr_old[k]);
    }
}
static int rd(void *ctx,unsigned b,uint32_t off,uint32_t *v) {
    assert(ctx==regs && b==FC_APPS_SMMU && off<sizeof(regs) && !(off&3));
    ++reads;
    if(fail_read && off==fail_off){fail_read=0;return -1;}
    *v=regs[off/4];return 0;
}
static int wr(void *ctx,unsigned b,uint32_t off,uint32_t v) {
    assert(ctx==regs && b==FC_APPS_SMMU && off>=0x800 && off<sizeof(regs) && !(off&3));
    assert(writes<512);off_log[writes]=off;value_log[writes++]=v;
    if(is_s2cr(off)) {
        ++s2cr_writes;
        if(((v>>16)&3)==1)++bypass_writes;
    } else if(is_smr(off))++smr_writes;
    else ++cb_writes;
    /* Real bind must configure the CB and ALL translations before publishing.
     * These assertions also make the pre-fix production source fail directly. */
    if(s.diag_binding && s.matches==6) {
        if(is_s2cr(off)) {
            assert(v==trans());
            assert(s.context_attempted && regs[s.cb_base/4]==0x127);
            all_inactive();
        }
        if(is_smr(off) && (v&0x80000000u)) {
            assert(s.context_attempted && regs[s.cb_base/4]==0x127);
            for(unsigned k=0;k<6;++k)
                assert(regs[(0xc00+4*s.smr_index[k])/4]==trans());
        }
    }
    /* No CB or S2CR teardown write is allowed while ANY selected SMR remains
     * published (including a different slot from the one being restored). */
    if(s.diag_restoring && !is_smr(off))all_inactive();
    unsigned selected=off==fail_off && (!fail_value_enabled || v==fail_value);
    unsigned failed=fail_write && selected;
    if(failed) {
        fail_write=0;
        if(!fail_after_effect)return -1;
    }
    if(read_after_write && selected){read_after_write=0;fail_read=1;}
    uint32_t applied=v;
    if(is_s2cr(off)) {
        unsigned type=(v>>16)&3;
        if(mode==IGNORE_ALL || ((mode==IGNORE_FAULT || mode==QCOM_FAULT) && type==2))
            applied=regs[off/4];
        if(mode==NORMALIZE_FAULT && type==2)applied=(v&~255u)|255u;
        if(mode==WRONG_TRANS_TYPE && type==0)applied=0x100ff;
        if(mode==WRONG_TRANS_CB && type==0)applied=v^1;
        if((mode==BYPASS_TO_FAULT || mode==QCOM_FAULT) && type==1)applied=0x200ff;
        if(corrupt_restore && s.diag_restoring)applied^=1;
        if(race_after_fault && s.diag_restoring && type==2) {
            if(race_after_fault==1)regs[(off-0x400)/4]=0x80000777;
            else regs[0]|=8;
            race_after_fault=0;
        }
    }
    if(off==flip_off)applied^=flip_bits;
    if(off==0x40058 || off==0x47058)regs[off/4]&=~applied;
    else regs[off/4]=applied;
    return failed?-1:0;
}
static void pause_us(void *ctx,uint32_t us){assert(ctx==regs && us==10);}
static const struct fajita_cam_io io={regs,rd,wr,pause_us};
static void reset(void) {
    memset(regs,0,sizeof(regs));memset(&s,0,sizeof(s));
    writes=reads=cb_writes=smr_writes=s2cr_writes=bypass_writes=mode=0;
    fail_off=fail_write=fail_read=fail_after_effect=corrupt_restore=flip_off=flip_bits=0;
    fail_value_enabled=fail_value=read_after_write=race_after_fault=0;
    regs[0x20/4]=(1u<<30)|(1u<<27)|16;
    regs[0x24/4]=(5u<<28)|8;regs[0x28/4]=(1u<<12)|0x222;
    memcpy(initial,regs,sizeof(regs));
}
static void r4(void) {
    reset();
    for(unsigned i=0;i<9;++i) {
        regs[(0x800+4*i)/4]=0x80000300u+i;
        regs[(0xc00+4*i)/4]=i%7;
    }
    for(unsigned i=0;i<7;++i)regs[(0x40000+i*4096)/4]=1;
    for(unsigned i=9;i<16;++i)regs[(0xc00+4*i)/4]=0x200ff;
    memcpy(initial,regs,sizeof(regs));
}
static void pass(const char *name){++cases;printf("PASS software: %s\n",name);}
static void same_first(struct fajita_smmu_failure first) {
    assert(!memcmp(&first,&s.bind_failure,sizeof(first)));
}
static void no_retry(void) {
    unsigned w=writes,r=reads;
    assert(s.dirty && s.restore_failed);
    assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && writes==w && reads==r);
}
static void restored(void) {
    assert(!s.dirty && !s.restore_failed && !s.active);
    assert(!memcmp(regs,initial,sizeof(regs)));
    unsigned w=writes,r=reads;
    assert(!fajita_smmu_restore(&s,1) && writes==w && reads==r);
}
static void bound_r4(unsigned behavior) {
    r4();mode=behavior;
    assert(!fajita_smmu_bind(&s,&io,0xa0000000));
    assert(s.context==7 && s.smr_index[0]==9 && s.matches==6);
    assert(s.s2cr_attempted==63 && s.smr_attempted==63 && s.context_attempted);
    assert(s.active && !bypass_writes && !s.bind_failure.op);
    assert(s2cr_writes==6 && smr_writes==6);
}
static void recovery_sequence(unsigned start,unsigned compensated) {
    for(unsigned k=0;k<6;++k) {
        unsigned n=0;
        for(unsigned j=start;j<writes;++j)if(off_log[j]==0xc00+4*s.smr_index[k]) {
            assert(value_log[j]==(n?0x100ffu:0x200ffu));
            ++n;
        }
        assert(n==1+compensated);
    }
}
int main(void) {
    setbuf(stdout,NULL);
    puts("REGRESSION: actual bind/restore with ignored FAULT and BYPASS-to-FAULT firmware model");
    bound_r4(QCOM_FAULT);
    unsigned before=writes;
    assert(!fajita_smmu_restore(&s,1));
    assert(bypass_writes==6 && !s.restore_failure.op);
    recovery_sequence(before,1);restored();
    pass("r4 model: actual TRANS mapping and exact FAULT-first/QCOM recovery");
    for(unsigned behavior=0;behavior<2;++behavior) {
        bound_r4(behavior?NORMALIZE_FAULT:NORMAL);before=writes;
        assert(!fajita_smmu_restore(&s,1) && !bypass_writes && !s.restore_failure.op);
        recovery_sequence(before,0);restored();
        pass(behavior?"FAULT normalization: no BYPASS write":"ordinary FAULT restore: no BYPASS write");
    }
    reset();s.io=io;s.diag_binding=1;
    assert(!put(&s,0xc00,0x20000));pass("generic put still requires exact FAULT readback");
    reset();s.io=io;s.diag_binding=1;mode=NORMALIZE_FAULT;
    assert(put(&s,0xc00,0x20000)==FC_IO);
    assert(s.bind_failure.observed==0x200ff);pass("generic put does not mask FAULT CBNDX");
    reset();s.io=io;s.diag_binding=1;
    assert(!put(&s,0xc00,0x10000));pass("BYPASS exact helper readback, not a production bypass mapping");
    reset();mode=BYPASS_TO_FAULT;s.io=io;s.diag_binding=1;
    assert(put(&s,0xc00,0x100ff)==FC_IO && s.bind_failure.observed==0x200ff);
    pass("generic put does not auto-enable a quirk");
    reset();assert(!fajita_smmu_bind(&s,&io,0xa0000000));
    for(unsigned i=0;i<6;++i)assert(regs[(0xc00+4*i)/4]==0x03000000);
    assert(!fajita_smmu_restore(&s,1));restored();pass("non-r4 original S2CR values restored exactly");
    for(unsigned behavior=0;behavior<3;++behavior) {
        r4();mode=behavior==0?IGNORE_ALL:behavior==1?WRONG_TRANS_CB:WRONG_TRANS_TYPE;
        assert(fajita_smmu_bind(&s,&io,0xa0000000)==FC_IO && !s.active);
        assert(s.context_attempted && s.s2cr_attempted==1 && !s.smr_attempted && !smr_writes);
        assert(s.bind_failure.expected==0x03000007 && s.bind_failure.observed_valid);
        assert(s.bind_failure.observed==(behavior==0?0x200ffu:behavior==1?0x03000006u:0x100ffu));
        struct fajita_smmu_failure first=s.bind_failure;
        mode=NORMAL;assert(!fajita_smmu_restore(&s,1));same_first(first);restored();
        pass(behavior==0?"ignored TRANS cannot publish":behavior==1?"wrong TRANS CB cannot publish":"wrong TRANS TYPE cannot publish");
    }
    bound_r4(IGNORE_FAULT);before=writes;
    assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && bypass_writes==1);
    assert(regs[0xc24/4]==0x100ff && s.restore_failure.expected==0x200ff);
    assert(s.restore_failure.observed==0x100ff && s.restore_failure.observed_valid);
    no_retry();pass("ignored FAULT without BYPASS conversion cannot claim restoration");
    bound_r4(NORMAL);mode=IGNORE_ALL;
    assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && bypass_writes==1);
    assert(regs[0xc24/4]==trans());no_retry();pass("all restore writes ignored cannot claim restoration");
    bound_r4(NORMAL);corrupt_restore=1;
    assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && !bypass_writes);
    assert(s.restore_failure.expected==0x200ff && s.restore_failure.observed==0x200fe);
    no_retry();pass("unexpected FAULT readback never enters compensation");
    bound_r4(QCOM_FAULT);regs[0xc24/4]=trans()^1;
    assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && !bypass_writes);
    no_retry();pass("foreign TRANS context never qualifies for compensation");
    r4();regs[0xc24/4]=0x20000;memcpy(initial,regs,sizeof(regs));mode=QCOM_FAULT;
    assert(!fajita_smmu_bind(&s,&io,0xa0000000));
    assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && !bypass_writes);
    no_retry();pass("non-200ff snapshot never qualifies for compensation");
    for(unsigned second=0;second<2;++second)for(unsigned access=0;access<2;++access) {
        bound_r4(QCOM_FAULT);fail_off=0xc24;fail_value_enabled=1;
        fail_value=second?0x100ff:0x200ff;
        if(access)read_after_write=1;else fail_write=1;
        assert(fajita_smmu_restore(&s,1)==FC_CLEANUP);
        assert(bypass_writes==second && !s.restore_failure.observed_valid);
        assert(s.restore_failure.op==(access?FC_SMMU_DIAG_READ:FC_SMMU_DIAG_WRITE));
        no_retry();pass("FAULT/compensation callback error terminates without another write");
    }
    bound_r4(QCOM_FAULT);race_after_fault=1;
    assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && !bypass_writes);
    assert(s.restore_failure.offset==0x824);no_retry();
    pass("SMR changes after ignored FAULT: recheck prevents compensation");
    bound_r4(QCOM_FAULT);race_after_fault=2;
    assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && !bypass_writes);
    assert(s.restore_failure.offset==0);no_retry();
    pass("EXID appears after ignored FAULT: recheck prevents compensation");
    for(unsigned unreadable=0;unreadable<2;++unreadable) {
        bound_r4(NORMAL);before=writes;
        if(unreadable){fail_off=0;fail_read=1;}else regs[0]|=8;
        assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && writes==before);
        assert(s.restore_failure.offset==0);no_retry();
        pass("cleanup EXID/CR0 read error blocks all retirement writes");
    }
    bound_r4(QCOM_FAULT);before=writes;unsigned read_before=reads;
    assert(fajita_smmu_restore(&s,0)==FC_CLEANUP && writes==before && reads==read_before && s.dirty);
    assert(s.restore_failure.op==FC_SMMU_DIAG_QUIESCENCE);
    assert(!fajita_smmu_restore(&s,1));
    assert(s.restore_failure.op==FC_SMMU_DIAG_QUIESCENCE);restored();
    pass("unknown quiescence performs no IO; later quiet does not erase diagnostic");
    bound_r4(NORMAL);regs[0x47058/4]=2;
    assert(fajita_smmu_faulted(&s)==FC_IO);
    assert(!fajita_smmu_restore(&s,1));restored();pass("later context fault retires through original CB cleanup");
    for(unsigned after=0;after<2;++after)for(unsigned k=0;k<6;++k) {
        r4();fail_off=0xc24+4*k;fail_write=1;fail_after_effect=after;
        assert(fajita_smmu_bind(&s,&io,0xa0000000)==FC_IO);
        assert(s.s2cr_attempted==((1u<<(k+1))-1) && !s.smr_attempted && s.context_attempted);
        assert(!smr_writes && regs[fail_off/4]==(after?trans():0x200ff));
        struct fajita_smmu_failure first=s.bind_failure;before=writes;
        assert(!fajita_smmu_restore(&s,1));same_first(first);restored();
        for(unsigned j=before;j<writes;++j)if(is_s2cr(off_log[j]))
            assert(off_log[j]<=0xc24+4*k);
        pass("partial TRANS callback failure journals only attempted slots, including applied write");
    }
    for(unsigned after=0;after<2;++after)for(unsigned k=0;k<6;++k) {
        r4();fail_off=0x824+4*k;fail_write=1;fail_after_effect=after;
        assert(fajita_smmu_bind(&s,&io,0xa0000000)==FC_IO);
        assert(s.s2cr_attempted==63 && s.smr_attempted==((1u<<(k+1))-1) && s.context_attempted);
        assert(regs[fail_off/4]==(after?(0x80000000u|cam_sids[k]):0));
        assert(!fajita_smmu_restore(&s,1));restored();
        pass("partial SMR publication retires all attempted matches before CB/S2CR writes");
    }
    for(unsigned bit=0;bit<2;++bit) {
        r4();flip_off=0x824;flip_bits=bit?1:0x80000000u;
        assert(fajita_smmu_bind(&s,&io,0xa0000000)==FC_IO);
        assert(s.smr_attempted==1 && s.context_attempted && s.s2cr_attempted==63);
        flip_bits=0;before=writes;
        assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && writes==before);
        assert(s.restore_failure.offset==0x824);no_retry();
        pass(bit?"SMR SID mismatch: unknown match not overwritten":"SMR VALID mismatch: unknown invalid entry not overwritten");
    }
    r4();fail_off=0x47010;fail_write=fail_after_effect=1;
    assert(fajita_smmu_bind(&s,&io,0xa0000000)==FC_IO && regs[fail_off/4]==0x38012);
    assert(s.context_attempted && !s.s2cr_attempted && !s.smr_attempted);
    assert(!fajita_smmu_restore(&s,1));restored();pass("CB callback applied before failure remains journaled");
    for(unsigned after=0;after<2;++after)for(unsigned k=0;k<6;++k) {
        bound_r4(NORMAL);fail_off=0x824+4*k;fail_write=1;fail_after_effect=after;
        unsigned cb_before=cb_writes,s2_before=s2cr_writes;
        assert(fajita_smmu_restore(&s,1)==FC_CLEANUP);
        assert(cb_writes==cb_before && s2cr_writes==s2_before && !bypass_writes);
        no_retry();pass("any SMR retirement callback failure blocks every CB/S2CR restore");
    }
    for(unsigned access=0;access<2;++access) {
        bound_r4(NORMAL);fail_off=0x82c;
        if(access)read_after_write=1;else {flip_off=fail_off;flip_bits=0x80000000u;}
        unsigned cb_before=cb_writes,s2_before=s2cr_writes;
        assert(fajita_smmu_restore(&s,1)==FC_CLEANUP);
        assert(cb_writes==cb_before && s2cr_writes==s2_before);
        no_retry();pass("SMR retirement readback mismatch/error blocks later teardown");
    }
    for(unsigned k=0;k<6;++k) {
        bound_r4(QCOM_FAULT);fail_off=0xc24+4*k;fail_write=fail_after_effect=1;
        fail_value_enabled=1;fail_value=0x100ff;
        assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && regs[fail_off/4]==0x200ff);
        assert(bypass_writes==k+1 && s.restore_failure.op==FC_SMMU_DIAG_WRITE);
        for(unsigned j=k+1;j<6;++j)assert(regs[(0xc24+4*j)/4]==trans());
        no_retry();pass("cross-slot compensation may apply then report failure: no success or retry");
    }
    for(unsigned unreadable=0;unreadable<2;++unreadable) {
        r4();fail_off=0xc24;fail_write=1;
        assert(fajita_smmu_bind(&s,&io,0xa0000000)==FC_IO && !s.smr_attempted);
        fail_off=0x824;
        if(unreadable)fail_read=1;else regs[fail_off/4]=0x80000777;
        before=writes;assert(fajita_smmu_restore(&s,1)==FC_CLEANUP && writes==before);
        assert(s.restore_failure.offset==0x824);
        if(unreadable)assert(!s.restore_failure.observed_valid);
        no_retry();pass("untouched SMR changed/unreadable: no owner overwrite or teardown");
    }
    reset();regs[0x800/4]=0x80080810;
    assert(fajita_smmu_bind(&s,&io,0xa0000000)==FC_BUSY && !writes);
    pass("overlapping valid SID/mask refuses writes");
    reset();regs[0]=8;
    assert(fajita_smmu_bind(&s,&io,0xa0000000)==FC_UNAVAILABLE && !writes);
    pass("EXID mode unsupported: no SMR-valid assumptions or writes");
    /* SDM845 r5 hardware model: VA64=1 sets CB_TCR2[6:5]=0b11 (0x38072) and
     * RO CB_FSR.FORMAT=0x400; restoring CBA2R=0 before CB_TCR2 restores cleanly. */
    r4();mode=QCOM_FAULT;
    flip_off=0x47010;flip_bits=0x60;
    assert(fajita_smmu_bind(&s,&io,0xa0000000)==FC_OK);
    assert(regs[0x47010/4]==0x38072 && regs[0x47000/4]==0x127);
    regs[0x47058/4]=0x400;
    assert(fajita_smmu_faulted(&s)==FC_OK);
    regs[0x47058/4]=0x402;
    assert(fajita_smmu_faulted(&s)==FC_IO);
    flip_off=0;flip_bits=0;
    assert(fajita_smmu_restore(&s,1)==FC_OK);
    assert(regs[0x47058/4]==0x400);
    regs[0x47058/4]=0;
    restored();
    pass("SDM845 r5 CB_TCR2=0x38072 and CB_FSR FORMAT=0x400 bind, fault-check, and restore cleanly");
    r4();flip_off=0x47010;flip_bits=0x80;
    assert(fajita_smmu_bind(&s,&io,0xa0000000)==FC_IO && s.bind_failure.offset==0x47010 && s.bind_failure.observed==0x38092);
    flip_off=0;flip_bits=0;
    assert(fajita_smmu_restore(&s,1)==FC_OK);restored();
    pass("CB_TCR2 unexpected bit difference (0x38092) still rejected and restored cleanly");
    printf("SMMU recovery: %u software cases passed; NO hardware validation\n",cases);
    puts("UNRESOLVED: invalid SMR/disabled CB does not prove ownership; allocator has no firmware lease source.");
    puts("SCOPE: bounded inactive-slot FAULT recovery, no global quirk flag or reserved bypass CB.");
    puts("HARDWARE_UNVERIFIED: firmware behavior, in-flight traffic, ownership and loader return.");
}
'''


def main():
    with tempfile.TemporaryDirectory(prefix='hakios-smmu-recovery-') as td:
        tmp = Path(td)
        (tmp / 'test.c').write_text(TEST)
        command = [os.environ.get('CC', 'clang'), '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                   '-fsanitize=address,undefined', '-fno-omit-frame-pointer', '-I', str(DIR),
                   str(tmp / 'test.c'), '-o', str(tmp / 'test')]
        print('COMPILE:', command, flush=True)
        subprocess.run(command, check=True, cwd=tmp)
        subprocess.run([str(tmp / 'test')], check=True, cwd=tmp, timeout=60)


if __name__ == '__main__':
    main()
