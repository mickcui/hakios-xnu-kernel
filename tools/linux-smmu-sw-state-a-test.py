#!/usr/bin/env python3
"""Compile the actual applied Linux Stage-A exporter against a bounded host model.
The Qualcomm helper is extracted from the applied C file, not reimplemented.
No phone, MMIO, package installation or shared kernel build. Run python3 -I in WSL.
"""
import argparse
import hashlib
import json
from pathlib import Path
import os
import re
import subprocess

STUB = r'''
#ifndef SW_HOST_H
#define SW_HOST_H
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <limits.h>
#include <sys/types.h>
#include <pthread.h>
#include <stdatomic.h>
#define _ARM_SMMU_H
#define __init
#define __ro_after_init
#define __user
#define early_param(name, fn)
#define THIS_MODULE NULL
#define GFP_KERNEL 1
#define GFP_NOWAIT 2
#define __GFP_NOWARN 4
#define CAP_SYS_ADMIN 21
#define FMODE_READ 1
#define FMODE_WRITE 2
#define ARM_SMMU_V2 2
#define ARM_MMU500 1
#define ARM_SMMU_FEAT_STREAM_MATCH 2
#define ARM_SMMU_MAX_CBS 128
#define READ_ONCE(x) __atomic_load_n(&(x), __ATOMIC_RELAXED)
#define WRITE_ONCE(x,v) __atomic_store_n(&(x),(v),__ATOMIC_RELAXED)
#define ERR_PTR(e) ((void *)(intptr_t)(e))
#define PTR_ERR(p) ((int)(intptr_t)(p))
#define IS_ERR_OR_NULL(p) (!(p) || (uintptr_t)(p) >= (uintptr_t)-4095)
#define DEFINE_MUTEX(n) pthread_mutex_t n=PTHREAD_MUTEX_INITIALIZER
#define mutex_lock(p) assert(!pthread_mutex_lock(p))
#define mutex_unlock(p) assert(!pthread_mutex_unlock(p))
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int64_t s64;
typedef _Atomic int atomic_t;
typedef _Atomic int64_t atomic64_t;
#define ATOMIC_INIT(v) (v)
#define ATOMIC64_INIT(v) (v)
static inline bool atomic_add_unless(atomic_t *a,int add,int unless) {
    int old=atomic_load(a);
    while(old!=unless)if(atomic_compare_exchange_weak(a,&old,old+add))return true;
    return false;
}
static inline void atomic_dec(atomic_t *a){atomic_fetch_sub(a,1);}
static inline s64 atomic64_inc_return(atomic64_t *a){return atomic_fetch_add(a,1)+1ULL;}
struct device_node { bool match; };
struct device { struct device_node *of_node; };
struct arm_smmu_impl { int tag; };
struct qcom_smmu_match_data { int tag; };
struct arm_smmu_sw_state;
/* No MMIO base, dynamic tables, context map, clocks or PM fields exist here. */
struct arm_smmu_device {
    struct device *dev;
    uint64_t ioaddr;
    unsigned version,model;
    u32 features,num_mapping_groups,num_context_banks,num_s2_context_banks;
    u16 streamid_mask,smr_mask_mask;
    const struct arm_smmu_impl *impl;
    struct arm_smmu_sw_state *sw_state;
};
struct qcom_smmu {
    struct arm_smmu_device smmu;
    const struct qcom_smmu_match_data *data;
    bool bypass_quirk;
    u8 bypass_cbndx;
};
static const struct arm_smmu_impl sdm845_smmu_500_impl={1},wrong_impl={2};
static const struct qcom_smmu_match_data sdm845_smmu_500_data={1},wrong_data={2};
static inline struct qcom_smmu *to_qcom_smmu(struct arm_smmu_device *s){return (struct qcom_smmu *)s;}
struct inode { void *i_private; };
struct file { unsigned f_mode;void *private_data;loff_t f_pos; };
struct file_operations {
    void *owner;
    int (*open)(struct inode *,struct file *);
    ssize_t (*read)(struct file *,char *,size_t,loff_t *);
    loff_t (*llseek)(struct file *,loff_t,int);
    int (*release)(struct inode *,struct file *);
};
struct dentry { unsigned id; };
static int capable(int);
static int of_machine_is_compatible(const char *);
static int of_device_is_compatible(struct device_node *,const char *);
static void *kmalloc(size_t,int);
static void *kzalloc(size_t,int);
static void kfree(void *);
static struct dentry *debugfs_create_dir(const char *,struct dentry *);
static struct dentry *debugfs_create_file(const char *,unsigned,struct dentry *,void *,const struct file_operations *);
static void debugfs_remove(struct dentry *);
static ssize_t simple_read_from_buffer(char *,size_t,loff_t *,const void *,size_t);
static loff_t fixed_size_llseek(struct file *,loff_t,int,size_t);
static void dev_warn(struct device *,const char *,...) __attribute__((format(printf,2,3)));
static int kstrtobool(const char *s,bool *v){
    if(!strcmp(s,"1")||!strcmp(s,"y")){*v=true;return 0;}
    if(!strcmp(s,"0")||!strcmp(s,"n")){*v=false;return 0;}
    return -EINVAL;
}
static ssize_t strscpy(char *d,const char *s,size_t n){
    size_t len=strlen(s);if(len>=n)return -E2BIG;memcpy(d,s,len+1);return (ssize_t)len;
}
#endif
'''
TEST = r'''
#include "host.h"
#include "arm-smmu-sw-state.h"
#include "helper.inc"
#include "arm-smmu-sw-state.c"
static bool privileged=true,board=true,foreign_root,fail_null;
static unsigned fs_calls,fs_fail,removes,warnings,lookups,cases;
static atomic_uint allocations,live_allocations;
static unsigned fail_alloc;
static struct dentry dentries[3];
static struct inode info_inode;
static pthread_mutex_t proxy_lock=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t proxy_cv=PTHREAD_COND_INITIALIZER;
static bool dead,pause_open,open_paused,release_open,remove_waiting;
static unsigned active_proxy;
static _Thread_local bool opening;
static struct device_node node;
static struct device dev;
static struct qcom_smmu q;
static int capable(int cap){assert(cap==CAP_SYS_ADMIN);return privileged;}
static int of_machine_is_compatible(const char *s){assert(!strcmp(s,"oneplus,fajita"));++lookups;return board;}
static int of_device_is_compatible(struct device_node *n,const char *s){assert(!strcmp(s,"qcom,sdm845-smmu-500"));++lookups;return n&&n->match;}
static void *kmalloc(size_t size,int flags){
    if(opening){
        assert(flags==(GFP_NOWAIT|__GFP_NOWARN));
        assert(!pthread_mutex_lock(&proxy_lock));
        if(pause_open){open_paused=true;pthread_cond_broadcast(&proxy_cv);while(!release_open)pthread_cond_wait(&proxy_cv,&proxy_lock);}
        assert(!pthread_mutex_unlock(&proxy_lock));
    }else assert(flags==GFP_KERNEL);
    unsigned call=atomic_fetch_add(&allocations,1)+1;
    if(call==fail_alloc)return NULL;
    void *p=malloc(size);assert(p);atomic_fetch_add(&live_allocations,1);return p;
}
static void *kzalloc(size_t size,int flags){void *p=kmalloc(size,flags);if(p)memset(p,0,size);return p;}
static void kfree(void *p){if(p){assert(atomic_fetch_sub(&live_allocations,1)>0);free(p);}}
static struct dentry *fs_result(void){
    if(++fs_calls==fs_fail)return fail_null?NULL:ERR_PTR(-ENOMEM);
    assert(fs_calls<=3);return &dentries[fs_calls-1];
}
static struct dentry *debugfs_create_dir(const char *name,struct dentry *parent){
    if(!parent){assert(!strcmp(name,"arm_smmu_sw"));if(foreign_root)return ERR_PTR(-EEXIST);}
    else assert(parent==&dentries[0]&&!strcmp(name,"apps"));
    return fs_result();
}
static struct dentry *debugfs_create_file(const char *name,unsigned mode,struct dentry *parent,void *data,const struct file_operations *fops){
    assert(!strcmp(name,"info")&&mode==0400&&parent==&dentries[1]&&fops==&sw_state_fops);
    struct dentry *d=fs_result();if(!IS_ERR_OR_NULL(d)){info_inode.i_private=data;dead=false;}return d;
}
static void debugfs_remove(struct dentry *root){
    if(!root)return;
    assert(root==&dentries[0]);
    assert(!pthread_mutex_trylock(&sw_state_publish_lock));pthread_mutex_unlock(&sw_state_publish_lock);
    ++removes;pthread_mutex_lock(&proxy_lock);dead=true;remove_waiting=true;pthread_cond_broadcast(&proxy_cv);
    while(active_proxy)pthread_cond_wait(&proxy_cv,&proxy_lock);
    pthread_mutex_unlock(&proxy_lock);
}
static ssize_t simple_read_from_buffer(char *out,size_t count,loff_t *pos,const void *data,size_t size){
    if(*pos<0)return -EINVAL;
    if((uint64_t)*pos>=size)return 0;
    if(count>size-(size_t)*pos)count=size-(size_t)*pos;
    memcpy(out,(const char *)data+*pos,count);*pos+=(loff_t)count;return (ssize_t)count;
}
static loff_t fixed_size_llseek(struct file *f,loff_t off,int whence,size_t size){
    loff_t pos=whence==SEEK_SET?off:whence==SEEK_CUR?f->f_pos+off:whence==SEEK_END?(loff_t)size+off:-1;
    if(pos<0||(uint64_t)pos>size)return -EINVAL;f->f_pos=pos;return pos;
}
static void dev_warn(struct device *d,const char *fmt,...){(void)fmt;assert(d==&dev);++warnings;}
static int open_file(struct file *f){
    pthread_mutex_lock(&proxy_lock);if(dead){pthread_mutex_unlock(&proxy_lock);return -ENOENT;}++active_proxy;pthread_mutex_unlock(&proxy_lock);
    opening=true;int ret=sw_state_fops.open(&info_inode,f);opening=false;
    pthread_mutex_lock(&proxy_lock);--active_proxy;pthread_cond_broadcast(&proxy_cv);pthread_mutex_unlock(&proxy_lock);return ret;
}
static ssize_t proxy_read(struct file *f,char *b,size_t n){
    pthread_mutex_lock(&proxy_lock);bool gone=dead;pthread_mutex_unlock(&proxy_lock);
    return gone?-EIO:sw_state_fops.read(f,b,n,&f->f_pos);
}
static void reset(void){
    assert(!sw_state_owner&&!atomic_load(&sw_state_open_count)&&!atomic_load(&live_allocations));
    memset(&q,0,sizeof(q));node.match=true;dev.of_node=&node;
    q.smmu=(struct arm_smmu_device){.dev=&dev,.ioaddr=0x15000000,.version=ARM_SMMU_V2,.model=ARM_MMU500,
        .features=ARM_SMMU_FEAT_STREAM_MATCH,.num_mapping_groups=76,.num_context_banks=45,.num_s2_context_banks=0,
        .streamid_mask=0x7fff,.smr_mask_mask=0x7fff,.impl=&sdm845_smmu_500_impl};
    q.data=&sdm845_smmu_500_data;q.bypass_cbndx=255;
    privileged=board=true;foreign_root=fail_null=false;
    fs_calls=fs_fail=removes=warnings=lookups=fail_alloc=0;atomic_store(&allocations,0);
    pause_open=open_paused=release_open=remove_waiting=dead=false;active_proxy=0;
    sw_state_enabled=false;info_inode.i_private=NULL;atomic_store(&sw_state_instance,0);
}
static void enable_create(void){assert(!sw_state_setup("1"));arm_smmu_sw_state_create(&q.smmu);assert(q.smmu.sw_state&&fs_calls==3&&!warnings);}
static void done(const char *name){assert(!sw_state_owner&&!atomic_load(&sw_state_open_count)&&!atomic_load(&live_allocations));++cases;printf("PASS software: %s\n",name);}
static void retire(void){arm_smmu_sw_state_remove(&q.smmu);assert(!q.smmu.sw_state&&!sw_state_owner);}
static void save_json(struct file *f,const char *name){
    char text[SW_STATE_TEXT_MAX+1];ssize_t n=proxy_read(f,text,SW_STATE_TEXT_MAX);assert(n>0);text[n]=0;
    FILE *out=fopen(name,"wb");assert(out);assert(fwrite(text,1,(size_t)n,out)==(size_t)n);assert(!fclose(out));
}
static struct file racing_file;
static int racing_ret;
static void *opener(void *p){(void)p;racing_ret=open_file(&racing_file);return NULL;}
static void *remover(void *p){(void)p;retire();return NULL;}
static void *reader_stress(void *p){(void)p;for(unsigned i=0;i<64;++i){struct file f={.f_mode=FMODE_READ};int r=open_file(&f);if(r==-EMFILE)continue;assert(!r);char b[32];assert(proxy_read(&f,b,sizeof(b))>0);sw_state_fops.release(&info_inode,&f);}return NULL;}
int main(void){
    reset();arm_smmu_sw_state_create((void *)1);arm_smmu_sw_state_remove((void *)1);
    assert(!lookups&&!fs_calls&&!atomic_load(&allocations));done("runtime default off touches no state");
    reset();assert(!sw_state_setup("1")&&sw_state_enabled);assert(sw_state_setup("invalid")==-EINVAL&&!sw_state_enabled);
    assert(!sw_state_setup("1"));assert(sw_state_setup(NULL)==-EINVAL&&!sw_state_enabled);assert(!sw_state_setup("0"));done("invalid boot opt-in fails closed");
    for(unsigned k=0;k<11;++k){reset();assert(!sw_state_setup("1"));
        if(k==0)board=false;if(k==1)node.match=false;if(k==2)q.smmu.ioaddr=0x5040000;
        if(k==3)q.smmu.num_mapping_groups=0;if(k==4)q.smmu.num_mapping_groups=129;
        if(k==5)q.smmu.num_context_banks=0;if(k==6)q.smmu.num_context_banks=129;
        if(k==7)q.smmu.num_s2_context_banks=46;if(k==8)q.smmu.features=0;
        if(k==9)q.smmu.version=0;if(k==10)q.smmu.model=0;
        arm_smmu_sw_state_create(&q.smmu);assert(!q.smmu.sw_state&&!fs_calls);done("target/capability admission refusal");}
    for(unsigned k=0;k<3;++k){reset();assert(!sw_state_setup("1"));
        if(k==0)q.smmu.impl=&wrong_impl;if(k==1)q.data=&wrong_data;if(k==2){q.bypass_quirk=true;q.bypass_cbndx=45;}
        arm_smmu_sw_state_create(&q.smmu);assert(!q.smmu.sw_state&&!fs_calls&&warnings==1);done("QCOM implementation/reserved-index refusal");}
    reset();struct arm_smmu_sw_probe_info meta;
    assert(qcom_smmu_sw_state_get_info(NULL,&meta)==-EINVAL);assert(qcom_smmu_sw_state_get_info(&q.smmu,NULL)==-EINVAL);done("helper null arguments");
    for(unsigned mode=0;mode<2;++mode){reset();q.bypass_quirk=mode;q.bypass_cbndx=mode?44:255;enable_create();
        struct file f={.f_mode=FMODE_READ};assert(!open_file(&f));save_json(&f,mode?"quirk-on.json":"quirk-off.json");
        char original[SW_STATE_TEXT_MAX];size_t length=q.smmu.sw_state->length;memcpy(original,q.smmu.sw_state->text,length);
        q.bypass_quirk=!mode;q.smmu.num_mapping_groups=1;
        assert(!sw_state_fops.llseek(&f,0,SEEK_SET));char b[SW_STATE_TEXT_MAX];size_t got=0;
        for(;;){ssize_t n=proxy_read(&f,b+got,7);assert(n>=0);if(!n)break;got+=(size_t)n;}
        assert(got==length&&!memcmp(original,b,length));assert(sw_state_fops.llseek(&f,-1,SEEK_SET)==-EINVAL);
        retire();assert(proxy_read(&f,b,1)==-EIO);info_inode.i_private=(void *)1;
        assert(!sw_state_fops.release(&info_inode,&f));assert(!sw_state_fops.release(&info_inode,&f));
        done("immutable JSON, partial reads, seek, remove and late release");}
    reset();enable_create();struct file f={.f_mode=FMODE_READ};void *valid=info_inode.i_private;
    info_inode.i_private=(void *)1;privileged=false;assert(open_file(&f)==-EPERM);privileged=true;
    f.f_mode=FMODE_READ|FMODE_WRITE;assert(open_file(&f)==-EACCES);info_inode.i_private=valid;
    f.f_mode=FMODE_READ;fail_alloc=atomic_load(&allocations)+1;assert(open_file(&f)==-ENOMEM&&!atomic_load(&sw_state_open_count));
    fail_alloc=0;assert(!open_file(&f));sw_state_fops.release(&info_inode,&f);retire();done("capability/write/OOM refusal, quota restored");
    for(unsigned k=1;k<=3;++k)for(unsigned null=0;null<2;++null){reset();assert(!sw_state_setup("1"));fs_fail=k;fail_null=null;
        arm_smmu_sw_state_create(&q.smmu);assert(!q.smmu.sw_state&&warnings==1);done("debugfs publication failure cleanup");}
    reset();assert(!sw_state_setup("1"));fail_alloc=1;arm_smmu_sw_state_create(&q.smmu);
    assert(!fs_calls&&!q.smmu.sw_state&&warnings==1);done("creation allocation failure does not publish");
    reset();assert(!sw_state_setup("1"));foreign_root=true;arm_smmu_sw_state_create(&q.smmu);
    assert(!removes&&!q.smmu.sw_state);done("foreign debugfs root not removed");
    reset();enable_create();struct arm_smmu_sw_state *first=q.smmu.sw_state;
    arm_smmu_sw_state_create(&q.smmu);assert(q.smmu.sw_state==first&&warnings==1&&fs_calls==3);retire();
    arm_smmu_sw_state_remove(&q.smmu);assert(removes==1);done("duplicate create and idempotent removal");
    reset();assert(!sw_state_setup("1"));atomic_store(&sw_state_instance,INT64_MAX);
    arm_smmu_sw_state_create(&q.smmu);assert(!q.smmu.sw_state&&!fs_calls);done("instance overflow refuses publication");
    reset();enable_create();struct file files[5]={0};
    for(unsigned i=0;i<5;++i){files[i].f_mode=FMODE_READ;assert(open_file(&files[i])==(i<4?0:-EMFILE));}
    retire();for(unsigned i=0;i<4;++i)sw_state_fops.release(&info_inode,&files[i]);done("four-FD bound includes files surviving removal");
    reset();enable_create();size_t old=q.smmu.sw_state->length;q.smmu.sw_state->length=SW_STATE_TEXT_MAX;
    f=(struct file){.f_mode=FMODE_READ};assert(open_file(&f)==-EIO);q.smmu.sw_state->length=0;assert(open_file(&f)==-EIO);
    q.smmu.sw_state->length=old;retire();done("invalid text lengths refused");
    reset();enable_create();pause_open=true;racing_file=(struct file){.f_mode=FMODE_READ};pthread_t a,b;
    assert(!pthread_create(&a,NULL,opener,NULL));pthread_mutex_lock(&proxy_lock);while(!open_paused)pthread_cond_wait(&proxy_cv,&proxy_lock);pthread_mutex_unlock(&proxy_lock);
    assert(!pthread_create(&b,NULL,remover,NULL));pthread_mutex_lock(&proxy_lock);while(!remove_waiting)pthread_cond_wait(&proxy_cv,&proxy_lock);
    release_open=true;pthread_cond_broadcast(&proxy_cv);pthread_mutex_unlock(&proxy_lock);
    assert(!pthread_join(a,NULL)&&!pthread_join(b,NULL));assert(racing_ret==-ENODEV);done("remove drains in-progress open without publication-lock inversion");
    reset();enable_create();pthread_t readers[8];for(unsigned i=0;i<8;++i)assert(!pthread_create(&readers[i],NULL,reader_stress,NULL));
    for(unsigned i=0;i<8;++i)assert(!pthread_join(readers[i],NULL));retire();done("bounded concurrent snapshot readers");
    printf("Stage-A: %u actual-C host cases passed; debugfs/allocator model only, no real kernel or hardware claim\n",cases);
    return 0;
}
'''


def function_text(text, name):
    start = text.index('int ' + name + '(')
    brace = text.index('{', start)
    depth = 0
    for end in range(brace, len(text)):
        if text[end] == '{': depth += 1
        elif text[end] == '}': depth -= 1
        if depth == 0:
            return text[start:end + 1] + '\n'
    raise ValueError('unterminated helper')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--linux-tree', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    source = args.linux_tree.resolve() / 'drivers/iommu/arm/arm-smmu'
    out = args.out.resolve(); out.mkdir(parents=True, exist_ok=False)
    files = ['arm-smmu-sw-state.c', 'arm-smmu-sw-state.h', 'arm-smmu-qcom.c', 'arm-smmu.c', 'arm-smmu.h']
    hashes = {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in files}
    (out / 'inputs.json').write_text(json.dumps(hashes, indent=2))
    frozen = out / 'source'; frozen.mkdir()
    for name in files:
        data = (source / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == hashes[name]
        (frozen / name).write_bytes(data)
    (out / 'test-driver.py').write_bytes(Path(__file__).read_bytes())
    source = frozen
    added = (source / 'arm-smmu-sw-state.c').read_text()
    helper = function_text((source / 'arm-smmu-qcom.c').read_text(), 'qcom_smmu_sw_state_get_info')
    for text in (added, helper):
        assert not re.search(r'\b(readl|readq|writel|writeq|ioremap|read_sysreg|arm_smmu_rpm_get|pm_runtime_\w+|qcom_scm_\w+)\s*\(', text)
        assert not re.search(r'\b(context_map|smrs|s2crs|cbs|pgtbl_ops)\b', text)
    assert 'debugfs_create_file_unsafe' not in added
    assert not re.search(r'\.(write|unlocked_ioctl|mmap)\s*=', added)
    core = (source / 'arm-smmu.c').read_text()
    probe = core[core.index('static int arm_smmu_device_probe('):core.index('static void arm_smmu_device_shutdown(')]
    assert probe.index('arm_smmu_sw_state_create(smmu)') > probe.index('pm_runtime_enable(dev)')
    remove = core[core.index('static void arm_smmu_device_remove('):core.index('static int __maybe_unused arm_smmu_runtime_resume(')]
    assert remove.index('arm_smmu_sw_state_remove(smmu)') < remove.index('iommu_device_unregister')
    shutdown = core[core.index('static void arm_smmu_device_shutdown('):core.index('static void arm_smmu_device_remove(')]
    assert shutdown.index('arm_smmu_sw_state_remove(smmu)') < shutdown.index('arm_smmu_rpm_get')
    (out / 'host.h').write_text(STUB)
    headers = ['atomic.h','capability.h','debugfs.h','err.h','fs.h','init.h','kernel.h','module.h','mutex.h','of.h','slab.h','string.h','types.h']
    (out / 'linux').mkdir()
    for name in headers: (out / 'linux' / name).write_text('#include "host.h"\n')
    (out / 'helper.inc').write_text(helper)
    (out / 'test.c').write_text(TEST)
    (out / 'off.c').write_text('#include "host.h"\n#include "arm-smmu-sw-state.h"\nint main(void){arm_smmu_sw_state_create((void *)1);arm_smmu_sw_state_remove((void *)1);return 0;}\n')
    cc = os.environ.get('CC', 'clang')
    common = [cc, '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function',
              '-Wno-misleading-indentation', '-pthread', '-fsanitize=address,undefined', '-fno-omit-frame-pointer', '-I', str(out), '-I', str(source)]
    commands = []
    for name, extra in [('test', ['-DCONFIG_ARM_SMMU_SW_STATE=1']), ('off', [])]:
        command = common + extra + [str(out / (name + '.c')), '-o', str(out / name)]
        result = subprocess.run(command, capture_output=True, cwd=out)
        (out / (name + '-compile.log')).write_bytes(result.stdout + result.stderr)
        commands.append({'command': command, 'exit': result.returncode})
        (out / 'commands.json').write_text(json.dumps(commands, indent=2))
        result.check_returncode()
        command = [str(out / name)]
        result = subprocess.run(command, capture_output=True, cwd=out, timeout=90)
        (out / (name + '-run.log')).write_bytes(result.stdout + result.stderr)
        commands.append({'command': command, 'exit': result.returncode})
        (out / 'commands.json').write_text(json.dumps(commands, indent=2))
        print(result.stdout.decode(), end=''); result.check_returncode()
    for flag, name in [(False, 'quirk-off.json'), (True, 'quirk-on.json')]:
        data = json.loads((out / name).read_text())
        assert data['bypass_quirk'] is flag and data['bypass_cbndx'] == (44 if flag else None)
        assert data['num_mapping_groups'] == 76 and data['num_context_banks'] == 45
        assert data['coverage_scope'] == 'probe_metadata' and data['dynamic_tables'] == 'not_exported'
        assert not data['hardware_readback_collected'] and not data['firmware_ownership_proven'] and not data['write_authorized']
    print('CONFIG-off stub, JSON parsing and integration/call-surface checks passed; no hardware validation.')


if __name__ == '__main__':
    main()
