#!/usr/bin/env python3
"""Run actual GLINK + APR + Q6 zero-probe protocol through a fake DSP peer.
Golden packet fields, restricted SID1821 DMA, teardown and failure injection.
No physical output, proprietary firmware, phone or kernel build.
"""
import importlib.util
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
SESSION = r'''
struct session_sim {
    struct lp_pcm pcm;
    uint8_t buffer[16384];
    unsigned prepare,release,maps,syncs,unmaps,commands;
    uint32_t trace[64],last_token,drop,fail;
    bool quiet_owned,mapped,remote_map,stream,clock,afe,copp,run;
    bool prepare_fail,unsafe,map_fail,bad_sid,sync_fail,unmap_fail,release_fail;
    bool cancel_run,die_open,wrong_address,wrong_handle;
    uint32_t completion_status,completion_bytes;
};
static struct session_sim z;
static bool zero(const uint8_t*p,unsigned n){for(unsigned i=0;i<n;i++)if(p[i])return false;return true;}
static int prepare(void*p,struct lp_quiet_config*c){struct session_sim*z=p;z->prepare++;z->quiet_owned=true;
    *c=(struct lp_quiet_config){.sample_rate=48000,.bit_clock_id=0x106,.bit_clock_hz=1536000,.channels=1,.bits=16,.ws_source=1,.clock_attribute=1,.clock_root=0,.amp_reset_asserted=!z->unsafe,.rails_owned=true,.pins_owned=true,.electrical_verified=true};return z->prepare_fail?LP_IO:0;}
static int quiet_release(void*p){struct session_sim*z=p;z->release++;if(z->release_fail)return LP_IO;assert(!z->mapped&&!z->remote_map&&!z->stream&&!z->afe&&!z->clock&&!z->copp);z->quiet_owned=false;return 0;}
static int dma_map(void*p,uint16_t sid,uint32_t n,struct lp_dma*m){struct session_sim*z=p;assert(sid==0x1821&&n==16384&&z->quiet_owned);z->maps++;if(z->map_fail)return LP_IO;
    z->mapped=true;memset(z->buffer,0xa5,sizeof(z->buffer));*m=(struct lp_dma){z->buffer,0x100000,16384,(uint16_t)(z->bad_sid?0x1801:0x1821),true,z};return 0;}
static int dma_sync(void*p,struct lp_dma*m){struct session_sim*z=p;assert(z->mapped&&m->cookie==z&&zero(z->buffer,sizeof(z->buffer)));z->syncs++;return z->sync_fail?LP_IO:0;}
static int dma_unmap(void*p,struct lp_dma*m){struct session_sim*z=p;assert(m->cookie==z&&z->mapped&&!z->remote_map&&!z->stream&&!z->afe&&!z->clock&&!z->copp);z->unmaps++;if(z->unmap_fail)return LP_IO;z->mapped=false;return 0;}
static void q6_peer(struct sim*s,unsigned ch,const uint8_t*req,size_t size){
    struct session_sim*z=s->custom;uint32_t op=u32(req+16),token=u32(req+12);const uint8_t*b=req+20;unsigned n=(unsigned)size-20;
    assert(u16(req)==0x250&&u16(req+2)==size&&req[5]==5&&req[9]==4&&req[4]==req[8]);
    assert(token>z->last_token&&z->commands<64);z->last_token=token;z->trace[z->commands++]=op;
    uint8_t reply[16]={0};unsigned rsp=0,type=1,rn=0;
    if(op==z->fail){basic(s,ch,req,7);return;}
    switch(op){
    case 0x1290c:assert(req[4]==3&&!n&&!u16(req+6)&&!u16(req+10));w32(reply,1);rsp=0x1290d;rn=4;break;
    case 0x10d92:assert(req[4]==7&&n==20&&!u16(req+6)&&!u16(req+10)&&u16(b)==3&&u16(b+2)==1&&!u32(b+4)&&u32(b+8)==0x100000&&u32(b+12)==0x1821&&u32(b+16)==16384&&z->mapped&&z->syncs);z->remote_map=true;w32(reply,0x3a);rsp=0x10d93;rn=4;break;
    case 0x10db3:assert(req[4]==7&&n==16&&u16(req+6)==0x101&&u16(req+10)==0x101&&!u32(b)&&!u16(b+4)&&u16(b+6)==16&&u32(b+8)==0x10c68&&u32(b+12)==0x10da5);z->stream=true;if(z->die_open)s->dead=true;break;
    case 0x10d98:assert(req[4]==7&&n==24&&u32(b)==20&&u16(b+4)==1&&u16(b+6)==16&&u32(b+8)==48000&&u16(b+12)==1&&!u16(b+14)&&b[16]==3&&zero(b+17,7));break;
    case 0x100f3:assert(req[4]==4&&n==48&&u32(b)==32&&zero(b+4,12)&&u32(b+16)==0x1028f&&u32(b+20)==0x10290&&u16(b+24)==20&&!u16(b+26)&&u32(b+28)==1&&u32(b+32)==0x106&&u16(b+40)==1&&!u16(b+42));if(u32(b+44)){assert(u32(b+44)==1&&u32(b+36)==1536000);z->clock=true;}else{assert(!u32(b+36)&&!z->afe);z->clock=false;}break;
    case 0x100ef:assert(req[4]==4&&n==48&&u16(b)==0x1006&&u16(b+2)==32&&zero(b+4,12)&&u32(b+16)==0x1020c&&u32(b+20)==0x1020d&&u16(b+24)==20&&!u16(b+26)&&u32(b+28)==1&&u16(b+32)==16&&u16(b+34)==1&&!u16(b+36)&&u16(b+38)==1&&u32(b+40)==48000&&zero(b+44,4));break;
    case 0x100e5:assert(req[4]==4&&n==4&&u16(b)==0x1006&&!u16(b+2)&&z->clock);z->afe=true;break;
    case 0x10326:assert(req[4]==8&&n==28&&u16(req+6)==0x1006&&u16(req+10)==0x1006&&!u16(b)&&u16(b+2)==1&&u16(b+4)==0x1006&&!u16(b+6)&&u32(b+8)==0x10312&&u16(b+12)==1&&u16(b+14)==16&&u32(b+16)==48000&&b[20]==3&&zero(b+21,7));z->copp=true;w16(reply+4,42);rsp=0x10329;rn=8;break;
    case 0x10325:assert(req[4]==8&&n==16&&!u32(b)&&u32(b+4)==1&&u16(b+8)==1&&u16(b+10)==1&&u16(b+12)==42&&!u16(b+14)&&z->copp);break;
    case 0x10daa:assert(req[4]==7&&n==12&&zero(b,12)&&z->stream&&z->remote_map&&z->afe&&z->copp);z->run=true;if(z->cancel_run)lp_pcm_cancel(&z->pcm);break;
    case 0x10dab:assert(req[4]==7&&n==32&&u32(b)==0x100000&&u32(b+4)==0x1821&&u32(b+8)==0x3a&&u32(b+12)==960&&zero(b+16,16)&&z->mapped&&z->remote_map&&z->run&&zero(z->buffer,16384));w32(reply,z->wrong_address?0x101000:0x100000);w32(reply+4,0x1821);w32(reply+8,z->wrong_handle?0x3b:0x3a);w32(reply+12,z->completion_status);rsp=0x10d99;rn=z->completion_bytes?z->completion_bytes:16;type=0;break;
    case 0x10bd3:assert(req[4]==7&&!n&&u16(req+6)==0x101&&u16(req+10)==0x101);z->run=false;break;
    case 0x10bce:assert(req[4]==7&&!n&&u16(req+6)==0x101&&u16(req+10)==0x101);break;
    case 0x10bcd:assert(req[4]==7&&!n&&u16(req+6)==0x101&&u16(req+10)==0x101);z->stream=z->run=false;break;
    case 0x10327:assert(req[4]==8&&!n&&u16(req+6)==0x1006&&u16(req+10)==42);z->copp=false;break;
    case 0x100e6:assert(req[4]==4&&n==4&&u16(b)==0x1006&&!u16(b+2));z->afe=false;break;
    case 0x10d94:assert(req[4]==7&&n==4&&u32(b)==0x3a&&!z->stream);z->remote_map=false;break;
    default:abort();
    }
    if(op==z->drop)return;
    if(rsp)response(s,ch,req,rsp,type,reply,rn);else basic(s,ch,req,0);
}
static void setup_session(void){connected();memset(&z,0,sizeof(z));s.custom=&z;s.apr_reply=q6_peer;struct lp_pcm_native native={&z,prepare,quiet_release,dma_map,dma_sync,dma_unmap};T(!lp_pcm_init(&z.pcm,&a,&native));}
static bool saw(uint32_t opcode){for(unsigned i=0;i<z.commands;i++)if(z.trace[i]==opcode)return true;return false;}
static void session_tests(void){
    setup_session();T(lp_pcm_zero_probe(&z.pcm)==0);
    T(z.pcm.write_status_valid&&!z.pcm.write_status&&!z.pcm.write_inflight);
    const uint32_t expected[]={0x1290c,0x10d92,0x10db3,0x10d98,0x100f3,0x100ef,0x100e5,0x10326,0x10325,0x10daa,0x10dab,0x10bd3,0x10bce,0x10bcd,0x10327,0x100e6,0x100f3,0x10d94};
    T(z.commands==sizeof(expected)/sizeof(expected[0])&&!memcmp(z.trace,expected,sizeof(expected)));
    T(z.pcm.stop_confirmed&&!z.pcm.quarantined&&z.unmaps==1&&z.release==1&&!z.mapped&&!z.remote_map&&!z.quiet_owned);
    T(z.pcm.write_completion_bytes==16&&u32(z.pcm.write_completion)==0x100000&&u32(z.pcm.write_completion+4)==0x1821);
    T(lp_pcm_zero_probe(&z.pcm)==LP_CANCELLED);T(!lp_pcm_stop(&z.pcm));T(lp_pcm_init(&z.pcm,&a,&z.pcm.native)==LP_BUSY&&z.pcm.used);
    for(unsigned f=0;f<15;f++){
        setup_session();
        switch(f){case 0:z.prepare_fail=true;break;case 1:z.unsafe=true;break;case 2:z.map_fail=true;break;case 3:z.bad_sid=true;break;case 4:z.sync_fail=true;break;
        case 5:z.drop=0x10d92;break;case 6:z.drop=0x10326;break;case 7:z.fail=0x10bcd;break;case 8:z.fail=0x100e6;break;case 9:z.fail=0x10d94;break;case 10:z.unmap_fail=true;break;case 11:z.release_fail=true;break;case 12:z.cancel_run=true;break;case 13:z.die_open=true;break;case 14:z.wrong_address=true;break;}
        int e=lp_pcm_zero_probe(&z.pcm);T(e!=0);
        if(f<2)T(!z.commands&&!z.maps&&z.release==1);
        if(f==2)T(z.commands==1&&!z.unmaps&&z.release==1);
        if(f==3||f==4)T(!saw(0x10d92)&&z.unmaps==1&&z.release==1);
        if(f>=5&&f<=11)T(z.pcm.quarantined&&!z.pcm.stop_confirmed&&z.pcm.cleanup_error);
        if(f==5)T(!z.pcm.map_handle&&!z.unmaps&&!z.release&&z.mapped&&z.remote_map);
        if(f==6)T(z.pcm.copp==UINT16_MAX&&!z.unmaps&&z.mapped&&z.copp);
        if(f==7)T(!saw(0x10d94)&&z.pcm.asm_open&&z.mapped&&!z.unmaps);
        if(f==8)T(z.pcm.afe&&z.pcm.clock&&z.clock&&!z.unmaps);
        if(f==9)T(z.pcm.remote_map&&z.remote_map&&!z.unmaps);
        if(f==10)T(z.mapped&&z.unmaps==1&&!z.release);
        if(f==11)T(!z.mapped&&z.pcm.quiet&&z.release==1);
        if(f==12)T(e==LP_CANCELLED&&z.pcm.stop_confirmed&&!z.pcm.quarantined&&!saw(0x10dab)&&z.unmaps==1);
        if(f==13)T(z.pcm.quarantined&&!z.unmaps&&z.mapped);
        if(f==14)T(e==LP_PROTOCOL&&z.pcm.stop_confirmed&&z.unmaps==1);
        T(s.now<15000);
    }
    setup_session();z.wrong_handle=true;T(lp_pcm_zero_probe(&z.pcm)==LP_PROTOCOL);
    T(!z.pcm.write_status_valid&&z.pcm.stop_confirmed&&z.unmaps==1);
    setup_session();z.completion_status=7;T(lp_pcm_zero_probe(&z.pcm)==LP_REMOTE_ERROR);
    T(z.pcm.write_status_valid&&z.pcm.write_status==7&&z.pcm.stop_confirmed&&z.unmaps==1);
    for(unsigned n=8;n<=12;n+=4){setup_session();z.completion_bytes=n;T(lp_pcm_zero_probe(&z.pcm)!=0);T(!z.pcm.write_status_valid);T(!z.unmaps||z.pcm.stop_confirmed);}
    setup_session();lp_pcm_cancel(&z.pcm);T(lp_pcm_zero_probe(&z.pcm)==LP_CANCELLED&&!z.commands&&!z.prepare);
}
int main(void){session_tests();printf("Q6 zero-session protocol: %u assertions passed, plus golden wire/ownership checks; NO hardware or playback\n",tests);}
'''


def main():
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('apr_transport_tests', ROOT / 'tools/audio-apr-transport-test.py')
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    helper.compile_run(helper.BASE + SESSION,
                       ['hakios.lpass_glink.c', 'hakios.lpass_apr.c', 'hakios.lpass_pcm.c'],
                       prefix='audio-apr-session-')


if __name__ == '__main__':
    main()
