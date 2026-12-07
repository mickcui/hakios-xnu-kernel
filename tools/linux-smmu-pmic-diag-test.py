#!/usr/bin/env python3
"""Host tests of actual PMIC patched C, not a reimplemented decision model.

Use python3 -I; --source is the isolated full patched-file snapshot, --linux is
read-only input for git apply --check. Output must be a new directory. Mocks
model kernel APIs/transport, not PMIC physics, IRQ domains, or real scheduling.
No target build, phone commands, original-source edits, or automatic retries.
"""
import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path


def function(text, name):
    m = re.search(r"^(?:static )?(?:int|bool|void|long|irqreturn_t)\s+(?:__init\s+)?" + name + r"\([^;]*?\n\{", text, re.M)
    assert m, name
    pos = m.end(); depth = 1
    while depth:
        depth += (text[pos] == '{') - (text[pos] == '}'); pos += 1
    return text[m.start():pos] + '\n'


def struct(text, name):
    return re.search(r'struct ' + name + r' \{.*?\n\};', text, re.S).group() + '\n'


PRELUDE = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>
#include <limits.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef int irqreturn_t;
#define __init
#define __ro_after_init
#define early_param(a,b)
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x,v) ((x)=(v))
#define BIT(x) (1U << (x))
#define GENMASK(h,l) (((~0U) << (l)) & ((~0U) >> (31-(h))))
#define EPROBE_DEFER 517
#define GFP_KERNEL 0
#define ADC5_DIE_TEMP 6
#define ADC5_USR_DATA_CHECK 0x8000
#define IIO_CHAN_INFO_PROCESSED 1
#define IIO_VAL_INT 1
#define INDIO_DIRECT_MODE 1
#define IRQ_HANDLED 1
#define IRQF_ONESHOT 1
#define THERMAL_TRIP_CRITICAL 3
#define THERMAL_TEMP_INVALID INT_MIN
#define THERMAL_EVENT_UNSPECIFIED 0
#define msecs_to_jiffies(x) (x)
#define WARN_ON(x) assert(!(x))
#define dev_err(...) ((void)0)
#define dev_warn(...) ((void)0)
#define dev_dbg(...) ((void)0)
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095L)
#define PTR_ERR(p) ((int)(intptr_t)(p))
#define ERR_PTR(e) ((void *)(intptr_t)(e))
struct device_node { const char *compatible, *name; u32 reg; bool missing_reg; struct device_node *parent; };
struct of_phandle_args { struct device_node *np; int args_count; u32 args[4]; };
struct device { struct device *parent; struct device_node *of_node; void *data; };
struct platform_device { struct device dev; const char *name; };
struct regmap { int dummy; };
struct mutex { bool held; };
struct completion { int dummy; };
struct thermal_trip { int type; };
struct thermal_zone_device { void *priv; };
struct iio_channel { int dummy; };
struct iio_chan_spec { unsigned long address; int channel; const char *datasheet_name,*extend_name; int info_mask_separate,type; };
struct iio_info { int dummy; };
struct iio_dev { const char *name; int modes; const struct iio_info *info; struct iio_chan_spec *channels; unsigned num_channels; void *priv; };
struct thermal_zone_device_ops { int (*get_temp)(struct thermal_zone_device *, int *); int (*set_trip_temp)(struct thermal_zone_device *, const struct thermal_trip *, int); };
enum vadc_scale_fn_type { SCALE_HW_CALIB_PMIC_THERM };
struct adc5_channels { const char *datasheet_name; unsigned prescale_index; int type; long info_mask; enum vadc_scale_fn_type scale_fn_type; };
struct adc5_data { const struct adc5_channels *adc_chans; const struct iio_info *info; };
static struct adc5_channels channels[256];
static struct iio_info info;
static const struct adc5_data adc5_data_pmic = { channels, &info };
static struct device_node parent_node, adc_node, thermal_node;
static struct regmap map;
static struct iio_dev idev;
static struct thermal_zone_device zone;
static struct iio_channel ichan;
static struct of_phandle_args phandle;
static bool board, no_map, null_channel;
static int parse_error, name_error, channel_error, alloc_error, fw_error, register_error, thermal_register_error;
static int irq_maps, irq_requests, alarm_writes, adc_writes, reads, iio_reads, waits, no_adc_reads, updates, hwmon;
static int read_fail_at, write_error, poll_status, scale_error, sample_temp, sample_error;
static unsigned fw_count, fw_channels[4];
static void *allocations[32]; static int nalloc;
static struct adc5_chip *live_adc;
static void *allocate(size_t size) { void *p; if (alloc_error) return NULL; p=calloc(1,size); assert(p); assert(nalloc<32); allocations[nalloc++]=p; return p; }
static void *devm_kzalloc(struct device *d,size_t s,int f) { return allocate(s); }
static void *devm_kcalloc(struct device *d,size_t n,size_t s,int f) { return allocate(n*s); }
static bool of_machine_is_compatible(const char *s) { return board; }
static bool of_device_is_compatible(struct device_node *np,const char *s) { return np && np->compatible && !strcmp(np->compatible,s); }
static int of_property_read_u32(struct device_node *np,const char *s,u32 *v) { if (!np || np->missing_reg) return -EINVAL; *v=np->reg; return 0; }
static int device_property_read_u32(struct device *d,const char *s,u32 *v) { return of_property_read_u32(d->of_node,s,v); }
static struct device_node *of_get_parent(struct device_node *np) { return np->parent; }
static void of_node_put(struct device_node *np) { }
static int of_property_match_string(struct device_node *np,const char *p,const char *v) { return name_error ? name_error : 0; }
static int of_parse_phandle_with_args(struct device_node *np,const char *p,const char *c,int index,struct of_phandle_args *args) { if (parse_error) return parse_error; *args=phandle; return 0; }
static void dev_set_drvdata(struct device *d,void *p) { d->data=p; }
static struct regmap *dev_get_regmap(struct device *d,void *p) { return no_map ? NULL : &map; }
static void mutex_init(struct mutex *m) { m->held=false; }
static void mutex_lock(struct mutex *m) { assert(!m->held); m->held=true; }
static void mutex_unlock(struct mutex *m) { assert(m->held); m->held=false; }
static bool mutex_is_locked(struct mutex *m) { return m->held; }
static void init_completion(struct completion *c) { }
static void reinit_completion(struct completion *c) { waits++; }
static int wait_for_completion_timeout(struct completion *c,int timeout) { waits++; return 1; }
static void usleep_range(int a,int b) { }
static void complete(struct completion *c) { }
static int platform_get_irq(struct platform_device *p,int n) { irq_maps++; return 9; }
static int devm_request_irq(struct device *d,int irq,void *fn,int flags,const char *name,void *data) { irq_requests++; return 0; }
static int devm_request_threaded_irq(struct device *d,int irq,void *a,void *b,int flags,const char *n,void *data) { irq_requests++; return 0; }
static int dev_err_probe(struct device *d,int e,const char *s,...) { return e; }
static void *iio_priv(struct iio_dev *d) { return d->priv; }
static struct iio_dev *devm_iio_device_alloc(struct device *d,size_t s) { idev.priv=allocate(s); if (!idev.priv) return NULL; live_adc=idev.priv; return &idev; }
static int devm_iio_device_register(struct device *d,struct iio_dev *i) { return register_error; }
static unsigned device_get_child_node_count(struct device *d) { return fw_count; }
static const void *device_get_match_data(struct device *d) { return &adc5_data_pmic; }
#define device_for_each_child_node_scoped(dev,child) for (unsigned child=0; child<fw_count; child++)
static int regmap_bulk_read(struct regmap *m,unsigned addr,u8 *buf,int len) {
    reads++; if (reads==read_fail_at) return -EIO;
    memset(buf,0,len);
    if (addr==0x3108) buf[0]=poll_status;
    if (addr==0x3150) buf[0]=0x12;
    if (addr==0x3151) buf[0]=0x34;
    return 0;
}
static int regmap_bulk_write(struct regmap *m,unsigned addr,u8 *buf,int len) {
    adc_writes++; assert(addr==0x3142); assert(len==6);
    assert(buf[2]==6); assert(buf[4]&BIT(7)); assert(buf[5]&BIT(7)); return write_error;
}
static int qcom_adc5_hw_scale(int fn,unsigned pre,const struct adc5_data *d,u16 code,int *val) { if (scale_error) return scale_error; assert(code==0x3412); *val=sample_temp; return 0; }
static int regmap_read(struct regmap *m,unsigned addr,unsigned *val) {
    reads++; if (reads==read_fail_at) return -EIO;
    switch (addr) { case 0x2404: *val=9; break; case 0x2405: *val=9; break; case 0x2401: *val=1; break; default: *val=0; }
    return 0;
}
static int regmap_write(struct regmap *m,unsigned addr,u8 val) { alarm_writes++; return 0; }
static void *thermal_zone_device_priv(struct thermal_zone_device *tz) { return tz->priv; }
static struct iio_channel *devm_iio_channel_get(struct device *d,const char *name) { return channel_error ? ERR_PTR(channel_error) : null_channel ? NULL : &ichan; }
static int iio_read_channel_processed(struct iio_channel *ch,int *val);
static struct thermal_zone_device *devm_thermal_of_zone_register(struct device *d,int id,void *chip,const struct thermal_zone_device_ops *ops) {
    int temp=-123456, ret; zone.priv=chip;
    if (thermal_register_error) return ERR_PTR(thermal_register_error);
    ret=ops->get_temp(&zone,&temp);
    if (pmic_test_diag()) { assert(ret==0 ? temp==sample_temp : temp==-123456); }
    return &zone;
}
static int thermal_zone_get_crit_temp(struct thermal_zone_device *tz,int *val) { *val=125000; return 0; }
static void devm_thermal_add_hwmon_sysfs(struct device *d,struct thermal_zone_device *tz) { hwmon++; }
static void thermal_zone_device_update(struct thermal_zone_device *tz,int why) { updates++; }
'''

TESTS = r'''
static int cases;
#define CHECK(x) do { cases++; if (!(x)) { fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#x); abort(); } } while (0)
static void reset(void) {
    while(nalloc) free(allocations[--nalloc]);
    pmic_diag_request=0; pmic_diag_fault=false; board=true;
    parent_node=(struct device_node){"qcom,pm8998","pmic",0,false,NULL};
    adc_node=(struct device_node){"qcom,spmi-adc-rev2","adc",0x3100,false,&parent_node};
    thermal_node=(struct device_node){"qcom,spmi-temp-alarm","alarm",0x2400,false,&parent_node};
    phandle=(struct of_phandle_args){&adc_node,1,{6}};
    no_map=null_channel=false;
    parse_error=name_error=channel_error=alloc_error=fw_error=register_error=thermal_register_error=0;
    irq_maps=irq_requests=alarm_writes=adc_writes=reads=iio_reads=waits=no_adc_reads=updates=hwmon=0;
    read_fail_at=write_error=scale_error=sample_error=0; poll_status=1; sample_temp=42625;
    fw_count=1; fw_channels[0]=6; fw_channels[1]=7;
    memset(&idev,0,sizeof(idev)); live_adc=NULL;
}
static struct platform_device adc_pdev(void) { return (struct platform_device){ .dev={.of_node=&adc_node}, .name="adc" }; }
static struct platform_device tm_pdev(void) { return (struct platform_device){ .dev={.of_node=&thermal_node}, .name="tm" }; }
static void start_adc(void) { struct platform_device p=adc_pdev(); CHECK(pmic_diag_setup("1")==0); CHECK(adc5_probe(&p)==0); CHECK(live_adc && live_adc->poll_eoc); CHECK(!irq_maps && !irq_requests && !adc_writes); }
static int sample(void) { int val=0; return adc5_read_raw(&idev,&idev.channels[0],&val,NULL,IIO_CHAN_INFO_PROCESSED); }
int main(void) {
    struct platform_device p; int ret,temp; struct thermal_trip trip={THERMAL_TRIP_CRITICAL};
    const char *invalid[]={NULL,"","0","2","01","1x","-1"," 1"};
    for (unsigned i=0;i<sizeof(invalid)/sizeof(*invalid);i++) {
        reset(); CHECK(pmic_diag_setup((char *)invalid[i])==-EINVAL); CHECK(pmic_diag_setup("1")==-EINVAL);
        p=adc_pdev(); CHECK(adc5_probe(&p)==-EINVAL); p=tm_pdev(); CHECK(qpnp_tm_probe(&p)==-EINVAL);
        CHECK(!reads && !adc_writes && !alarm_writes && !irq_maps);
    }
    reset(); CHECK(pmic_diag_setup("1")==0); CHECK(pmic_diag_setup("1")==-EINVAL); CHECK(fajita_smmu_pmic_diag_mode()==-EINVAL);
    reset(); CHECK(fajita_smmu_pmic_diag_mode()==0); board=false; CHECK(fajita_smmu_pmic_diag_mode()==0);
    CHECK(pmic_diag_setup("1")==0); CHECK(fajita_smmu_pmic_diag_mode()==-ENODEV);
    p=adc_pdev(); CHECK(adc5_probe(&p)==-ENODEV); p=tm_pdev(); CHECK(qpnp_tm_probe(&p)==-ENODEV); CHECK(!reads && !irq_maps);
    for (int i=0;i<7;i++) {
        reset(); CHECK(pmic_diag_setup("1")==0);
        if(i==0) parent_node.reg=1;
        if(i==1) parent_node.compatible="qcom,pmi8998";
        if(i==2) adc_node.reg=0x13100;
        if(i==3) adc_node.compatible="qcom,spmi-adc7";
        if(i==4) adc_node.missing_reg=true;
        if(i==5) adc_node.parent=NULL;
        if(i==6) parent_node.missing_reg=true;
        p=adc_pdev(); CHECK(adc5_probe(&p)==-ENODEV); CHECK(!reads && !irq_maps && !adc_writes);
    }
    for (int i=0;i<6;i++) {
        reset(); CHECK(pmic_diag_setup("1")==0);
        if(i==0) thermal_node.reg=0x2500;
        if(i==1) phandle.args[0]=7;
        if(i==2) phandle.args_count=2;
        if(i==3) parse_error=-EINVAL;
        if(i==4) name_error=-ENOENT;
        if(i==5) phandle.np=&thermal_node;
        p=tm_pdev(); CHECK(qpnp_tm_probe(&p)<0); CHECK(!reads && !irq_maps && !alarm_writes);
    }
    reset(); start_adc(); CHECK(sample()==IIO_VAL_INT); CHECK(adc_writes==1); CHECK(!fajita_smmu_pmic_diag_failed()); CHECK(sample()==IIO_VAL_INT && adc_writes==2);
    /* Actual conversion: configuration read, write, status, low/high data failures. */
    for(int i=0;i<7;i++) {
        reset(); start_adc(); reads=0;
        if(i<4) read_fail_at=i+1;
        if(i==4) write_error=-EIO;
        if(i==5) poll_status=0;
        if(i==6) poll_status=BIT(7)|1;
        ret=sample(); CHECK(ret==(i==5 ? -ETIMEDOUT : -EIO)); CHECK(fajita_smmu_pmic_diag_failed());
        int before=adc_writes; read_fail_at=write_error=0; poll_status=1;
        CHECK(sample()==-EIO && adc_writes==before); CHECK(!live_adc->lock.held);
        p=adc_pdev(); CHECK(adc5_probe(&p)==-EIO); CHECK(adc_writes==before); CHECK(!irq_maps && !irq_requests);
    }
    reset(); start_adc(); scale_error=-ERANGE; CHECK(sample()==-ERANGE); CHECK(fajita_smmu_pmic_diag_failed()); CHECK(sample()==-EIO && adc_writes==1);
    reset(); start_adc(); struct iio_chan_spec bad=idev.channels[0]; bad.address=ULONG_MAX; temp=0;
    CHECK(adc5_read_raw(&idev,&bad,&temp,NULL,IIO_CHAN_INFO_PROCESSED)==-EPERM); CHECK(!adc_writes);
    bad=idev.channels[0]; bad.channel=7; CHECK(adc5_read_raw(&idev,&bad,&temp,NULL,IIO_CHAN_INFO_PROCESSED)==-EPERM); CHECK(!adc_writes);
    CHECK(adc5_read_raw(&idev,&idev.channels[0],&temp,NULL,42)==-EINVAL); CHECK(!adc_writes);
    reset(); start_adc(); live_adc->chan_props[0].channel=7; CHECK(sample()==-EPERM); CHECK(!adc_writes && fajita_smmu_pmic_diag_failed());
    reset(); start_adc(); live_adc->base=0x3200; CHECK(sample()==-EPERM && !adc_writes);
    reset(); start_adc(); live_adc->poll_eoc=false; CHECK(sample()==-EPERM && !adc_writes);
    for(int i=0;i<5;i++) {
        reset(); CHECK(pmic_diag_setup("1")==0);
        if(i==0) fw_count=0;
        if(i==1) fw_count=2;
        if(i==2) fw_error=-EINVAL;
        if(i==3) alloc_error=1;
        if(i==4) no_map=true;
        p=adc_pdev(); CHECK(adc5_probe(&p)<0); CHECK(!irq_maps && !adc_writes && !alarm_writes);
    }
    reset(); start_adc(); p=tm_pdev(); CHECK(qpnp_tm_probe(&p)==0);
    CHECK(iio_reads==1 && adc_writes==1); CHECK(!alarm_writes && !irq_maps && !irq_requests && !waits);
    struct qpnp_tm_chip *chip=p.dev.data; CHECK(!chip->initialized);
    temp=-1; CHECK(qpnp_tm_get_temp(&zone,&temp)==0 && temp==sample_temp && adc_writes==2);
    CHECK(qpnp_tm_get_temp(&zone,NULL)==-EINVAL);
    CHECK(qpnp_tm_set_trip_temp(&zone,&trip,120000)==-EPERM); trip.type=0; CHECK(qpnp_tm_set_trip_temp(&zone,&trip,120000)==-EPERM);
    CHECK(qpnp_tm_init(chip)==-EPERM && !alarm_writes);
    chip->adc=NULL; temp=-999; CHECK(qpnp_tm_get_temp(&zone,&temp)==-ENODEV && temp==-999);
    chip->adc=&ichan; sample_error=-EIO; CHECK(qpnp_tm_get_temp(&zone,&temp)==-EIO && temp==-999);
    /* Registration callback itself returns error, never DEFAULT_TEMP. */
    reset(); start_adc(); sample_error=-EIO; p=tm_pdev(); CHECK(qpnp_tm_probe(&p)==0); CHECK(iio_reads==1 && !adc_writes && !alarm_writes);
    for(int i=0;i<7;i++) {
        reset(); start_adc(); reads=0;
        if(i==0) channel_error=-ENODEV;
        if(i==1) channel_error=-EPROBE_DEFER;
        if(i==2) null_channel=true;
        if(i>=3 && i<=5) read_fail_at=i-2;
        if(i==6) thermal_register_error=-EINVAL;
        p=tm_pdev(); CHECK(qpnp_tm_probe(&p)<0); CHECK(!irq_maps && !irq_requests && !alarm_writes && !adc_writes);
    }
    /* No parameter (including another machine): existing normal paths remain. */
    for(int i=0;i<2;i++) {
        reset(); board=i; p=adc_pdev(); CHECK(adc5_probe(&p)==0); CHECK(irq_maps==1 && irq_requests==1 && !live_adc->pmic_diag);
        p=tm_pdev(); CHECK(qpnp_tm_probe(&p)==0); CHECK(irq_maps==2 && irq_requests==2 && alarm_writes==2); CHECK(iio_reads==0);
        temp=-1; CHECK(qpnp_tm_get_temp(&zone,&temp)==0 && temp==sample_temp);
    }
    reset(); printf("PASS %d assertions; actual helper, ADC conversion/read/probe, thermal callback/probe; host mocks only\n",cases); return 0;
}
'''


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,required=True); p.add_argument('--linux',type=Path,required=True)
    p.add_argument('--patch',type=Path,required=True); p.add_argument('--out',type=Path,required=True)
    p.add_argument('--cc',default='clang')
    a=p.parse_args(); a.out.mkdir(parents=True,exist_ok=False)
    results=[]
    def run(cmd,name):
        r=subprocess.run([str(x) for x in cmd],text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        (a.out/(name+'.log')).write_text(r.stdout)
        results.append({'name':name,'command':[str(x) for x in cmd],'returncode':r.returncode})
        (a.out/'results.json').write_text(json.dumps(results,indent=2)+'\n')
        print(name, 'exit',r.returncode, r.stdout[-1200:])
        if r.returncode: raise SystemExit(r.returncode)
    run(['git','-C',a.linux,'apply','--check',a.patch.resolve()],'apply-check')
    paths=['drivers/soc/qcom/fajita-smmu-pmic-diag.c','include/linux/soc/qcom/fajita-smmu-pmic-diag.h','drivers/iio/adc/qcom-spmi-adc5.c','drivers/thermal/qcom/qcom-spmi-temp-alarm.c']
    texts=[(a.source/x).read_text() for x in paths]
    (a.out/'input-hashes.json').write_text(json.dumps({x:hashlib.sha256(t.encode()).hexdigest() for x,t in zip(paths,texts)},indent=2)+'\n')
    helper,header,adc,thermal=texts
    for path,text in zip(paths,texts):
        dst=a.out/'source'/path; dst.parent.mkdir(parents=True,exist_ok=True); dst.write_text(text)
    helper=re.sub(r'^#include.*\n','',helper,flags=re.M)
    constants=adc[adc.index('#define ADC5_USR_REVISION1'):adc.index('/**\n * struct adc5_channel_prop')]
    prelude=PRELUDE.replace('static struct thermal_zone_device *devm_thermal_of_zone_register','static int pmic_test_diag(void);\nstatic struct thermal_zone_device *devm_thermal_of_zone_register')
    body=prelude+helper+'\nstatic int pmic_test_diag(void) { return pmic_diag_request==1; }\n'+constants+struct(adc,'adc5_channel_prop')+struct(adc,'adc5_chip')
    body+='''
static int adc5_get_fw_channel_data(struct adc5_chip *adc,struct adc5_channel_prop *p,unsigned child,const struct adc5_data *d) { if(fw_error) return fw_error; memset(p,0,sizeof(*p)); p->channel=fw_channels[child]; return 0; }
'''
    for fn in ['adc5_read','adc5_write','adc5_read_voltage_data','adc5_poll_wait_eoc','adc5_update_dig_param','adc5_configure','adc5_do_conversion']:
        body+=function(adc,fn)
    body+='typedef int (*adc_do_conversion)(struct adc5_chip *,struct adc5_channel_prop *,const struct iio_chan_spec *,u16 *,u16 *);\n'
    for fn in ['adc5_isr','adc_read_raw_common','adc5_read_raw','adc5_get_fw_data','adc5_probe']: body+=function(adc,fn)
    body+='''
static int iio_read_channel_processed(struct iio_channel *ch,int *val) { iio_reads++; if(sample_error) return sample_error; assert(live_adc); int r=adc5_read_raw(&idev,&idev.channels[0],val,NULL,IIO_CHAN_INFO_PROCESSED); return r<0?r:0; }
'''
    body+=thermal[thermal.index('#define QPNP_TM_REG_DIG_MAJOR'):thermal.index('static const struct of_device_id qpnp_tm_match_table')]
    body+=TESTS
    (a.out/'host.c').write_text(body)
    run([a.cc,'-std=gnu11','-g','-O1','-Wall','-Wextra','-Werror','-Wno-unused-parameter','-Wno-sign-compare','-Wno-unused-function','-fsanitize=address,undefined','-fno-omit-frame-pointer',a.out/'host.c','-o',a.out/'host'],'compile')
    run([a.out/'host'],'host')
    off='#include <stdbool.h>\n#define IS_ENABLED(x) 0\n'+re.sub(r'^#include.*\n','',header,flags=re.M)+'''\nint main(void) { fajita_smmu_pmic_diag_fail(); return fajita_smmu_pmic_diag_mode() || fajita_smmu_pmic_diag_node(0,0) || fajita_smmu_pmic_diag_channel(0) || fajita_smmu_pmic_diag_failed(); }\n'''
    (a.out/'off.c').write_text(off)
    run([a.cc,'-std=gnu11','-Wall','-Werror','-fsanitize=address,undefined',a.out/'off.c','-o',a.out/'off'],'compile-off')
    run([a.out/'off'],'config-off')
    # Structural coverage of minimal integration boundaries not simulated by APIs.
    assert 'bool "Fajita attended' in (a.source/'drivers/soc/qcom/Kconfig').read_text()
    for dep in ['QCOM_SPMI_TEMP_ALARM=y','QCOM_SPMI_ADC5=y','THERMAL=y','IIO=y','SDM845_GCC_SMMU_DIAG','ARM_SMMU_SW_STATE','default n']:
        assert dep in (a.source/'drivers/soc/qcom/Kconfig').read_text(),dep
    assert 'CONFIG_FAJITA_SMMU_PMIC_DIAG' in (a.source/'drivers/soc/qcom/Makefile').read_text()
    assert function(adc,'adc5_configure') == function((a.linux/paths[2]).read_text(),'adc5_configure'), 'conversion register sequence changed'
    assert 'module_param' not in helper
    print('PASS config wiring, boot-only declaration, unchanged existing conversion-write sequence')


if __name__=='__main__': main()
