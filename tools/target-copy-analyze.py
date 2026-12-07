#!/usr/bin/env python3
"""Phase-2 target write ranges and software presentation timing. No Frame Done fabrication.
Usage: python -I tools/target-copy-analyze.py DECODED_DIR --policy 1|2 --out NEW_DIR
Optional --start/--end select a documented scenario interval, seconds from trace begin.
"""
import argparse
import bisect
import collections
import csv
import json
import math
from pathlib import Path
import unittest


def trunc_div(n,d): return n//d if n>=0 else -((-n)//d)
def percentile(values,p):
    if not values: return None
    s=sorted(values); return s[max(0,math.ceil(len(s)*p)-1)]


def check_rect(r,h,empty=False):
    w,ht,stride=h['width'],h['height'],h['row_bytes']
    x0,y0,x1,y1=(r[k] for k in ('x0','y0','x1','y1'))
    if not (0<=x0<=x1<=w and 0<=y0<=y1<=ht): return False
    if r['buffer_pa']!=h['cpu_fb_pa'] or not r['buffer_pa'] or r['stride']!=stride: return False
    if empty:
        return (x0,y0,x1,y1)==(0,0,0,0) and all(r[k]==0 for k in ('offset','span_bytes','copied_bytes','row_bytes','rows'))
    if x0==x1 or y0==y1: return False
    row=(x1-x0)*4; rows=y1-y0; offset=y0*stride+x0*4; span=(rows-1)*stride+row
    return (r['row_bytes'],r['rows'],r['offset'],r['span_bytes'],r['copied_bytes'])==(row,rows,offset,span,row*rows) and offset+span<=stride*ht


def check_geometry(r,h):
    if not r['flags'] & 1: return True  # raw input, not yet accepted geometry
    sx,sy,sw,sh=(r[k] for k in ('src_x','src_y','src_w','src_h'))
    dx,dy,dw,dh=(r[k] for k in ('dst_x','dst_y','dst_w','dst_h'))
    if sx<0 or sy<0 or sw<=0 or sh<=0 or sx+sw>r['surface_width'] or sy+sh>r['surface_height']: return False
    if dw<=0 or dh<=0 or r['source_stride']<(sx+sw)*4 or r['target_stride']!=h['row_bytes']: return False
    meta=h['target_copy']; lw,lh=meta['logical_width'],meta['logical_height']
    if lw<=0 or lh<=0: return False
    px0,py0=trunc_div(dx*h['width'],lw),trunc_div(dy*h['height'],lh)
    px1,py1=trunc_div((dx+dw)*h['width'],lw),trunc_div((dy+dh)*h['height'],lh)
    expected=(max(px0,0),max(py0,0),min(px1,h['width']),min(py1,h['height']))
    actual=tuple(r[k] for k in ('clip_x0','clip_y0','clip_x1','clip_y1'))
    unscaled=px1-px0==sw and py1-py0==sh and px0>=0 and px1<=h['width']
    return expected==actual and actual[0]<actual[2] and actual[1]<actual[3] and bool(r['flags']&8)==unscaled


def analyze(h,events,policy,start=None,end=None):
    meta=h.get('target_copy',{})
    if meta.get('policy')!=policy or meta.get('requested')!=policy: raise ValueError('requested target experiment not confirmed in trace header')
    hardware=[r for r in events if r['event'] in ('START','HW','END')]
    hw_times=[r['begin_us'] for r in hardware]
    outstanding={}; writes=[]; presents=[]; skips=[]; errors=[]; counts=collections.Counter(); inputs={}
    def fail(r,why):
        counts['violations']+=1
        if len(errors)<32: errors.append(dict(sequence=r['sequence'],event=r['event'],reason=why))
    for r in events:
        ev=r['event']
        if not ev.startswith('TARGET_'): continue
        counts[ev]+=1
        if ev=='TARGET_LAYER':
            key=(r['present_id'],r['layer'])
            if r['flags']&2:
                inputs[key]=r
            if r['flags']&1:
                raw=inputs.pop(key,None)
                if raw is None: counts['geometry_input_outside_window']+=1
                else:
                    src=tuple(raw[k] for k in ('src_x','src_y','src_w','src_h'))
                    dst=tuple(raw[k] for k in ('dst_x','dst_y','dst_w','dst_h'))
                    if src[2]<=0 or src[3]<=0: src=(0,0,raw['surface_width'],raw['surface_height'])
                    if dst[2]<=0 or dst[3]<=0: dst=(0,0,meta['logical_width'],meta['logical_height'])
                    if src!=tuple(r[k] for k in ('src_x','src_y','src_w','src_h')) or dst!=tuple(r[k] for k in ('dst_x','dst_y','dst_w','dst_h')):
                        fail(r,'applied geometry differs from normalized input')
                if not check_geometry(r,h): fail(r,'invalid applied clipping/scaling/stride geometry')
            continue
        if ev in ('TARGET_EXTERNAL_BEGIN','TARGET_EXTERNAL_END','TARGET_INVALID'):
            fail(r,'out-of-band writer or invalid target/history; A/B evidence contaminated')
            continue
        if r['policy']!=policy: fail(r,'policy changed within the run')
        pid=r['present_id']
        if ev=='TARGET_SKIP':
            if policy!=2 or not check_rect(r,h,True): fail(r,'invalid no-change skip')
            skips.append(r)
            if not r['reason'] & 4: presents.append((r['begin_us'],pid,r['swap']))
        elif ev=='TARGET_BEGIN':
            if pid in outstanding or not check_rect(r,h): fail(r,'duplicate/invalid target begin')
            if policy==1 and (r['x0'],r['y0'],r['x1'],r['y1'])!=(0,0,h['width'],h['height']): fail(r,'full-copy A used a partial range')
            if r['reason']&3 and (r['x0'],r['y0'],r['x1'],r['y1'])!=(0,0,h['width'],h['height']): fail(r,'invalid history was not forced full')
            outstanding[pid]=r
        elif ev=='TARGET_END':
            before=outstanding.pop(pid,None)
            if before is None:
                counts['end_at_start_boundary']+=1
                continue
            identity=('write_generation','buffer_pa','offset','span_bytes','copied_bytes','swap','policy','x0','y0','x1','y1','stride','row_bytes','rows')
            if not check_rect(r,h) or any(r[k]!=before[k] for k in identity): fail(r,'target end range/identity differs')
            if r['external_epoch']!=before['external_epoch']: fail(r,'external writer changed during copy')
            lo,hi=before['end_us'],r['begin_us']
            if hi<lo: fail(r,'negative target-copy interval'); continue
            inside=[x for x in hardware[bisect.bisect_left(hw_times,lo):bisect.bisect_right(hw_times,hi)] if x['end_us']<=hi and x['valid']&1]
            busy=[x for x in inside if x['dsi_status']&4]
            same=[x for x in busy if x['valid']&2 and x['sspp_address']==r['buffer_pa']]
            writes.append(dict(present_id=pid,swap=r['swap'],write_generation=r['write_generation'],policy=policy,
                begin_us=lo,end_us=hi,duration_us=hi-lo,buffer_pa=r['buffer_pa'],offset=r['offset'],stride=r['stride'],
                x0=r['x0'],y0=r['y0'],x1=r['x1'],y1=r['y1'],row_bytes=r['row_bytes'],rows=r['rows'],
                span_bytes=r['span_bytes'],copied_bytes=r['copied_bytes'],settle=bool(r['reason']&4),reason=r['reason'],
                valid_hw_samples_inside=len(inside),dsi_busy_samples_inside=len(busy),matching_address_busy_samples=len(same),
                frame_done_us=None,transfer_owner='unknown'))
            if not r['reason'] & 4: presents.append((hi,pid,r['swap']))
    window_start=h['begin_us'] if start is None else h['begin_us']+int(start*1e6)
    window_end=h['end_us'] if end is None else h['begin_us']+int(end*1e6)
    if not h['begin_us']<=window_start<window_end<=h['end_us']: raise ValueError('scenario interval outside trace window')
    ticks=sorted(t for t,_,_ in presents if window_start<=t<window_end)
    intervals=[(b-a)/1000 for a,b in zip(ticks,ticks[1:])]
    buckets=[]
    for at in range(window_start,window_end,5_000_000):
        until=min(at+5_000_000,window_end)
        n=bisect.bisect_left(ticks,until)-bisect.bisect_left(ticks,at)
        buckets.append(dict(start_s=(at-h['begin_us'])/1e6,end_s=(until-h['begin_us'])/1e6,presents=n,fps=n*1e6/(until-at)))
    total_bytes=sum(r['copied_bytes'] for r in writes)
    summary=dict(policy=policy,transport_complete=h['transport_complete'],event_counts=dict(counts),violations=errors,
        target_range_checks_passed=h['transport_complete'] and not counts['violations'] and bool(writes or skips),
        matched_target_writes=len(writes),no_change_skips=len(skips),open_writes_at_end=len(outstanding),
        geometry_inputs_without_applied_record=len(inputs),
        unapplied_geometry_examples=[{k:r[k] for k in ('present_id','object_id','swap','layer','src_x','src_y','src_w','src_h','dst_x','dst_y','dst_w','dst_h','source_stride','surface_width','surface_height')} for r in list(inputs.values())[:16]],
        target_bytes=total_bytes,target_write_duration_p95_us=percentile([r['duration_us'] for r in writes],.95),
        target_write_duration_p99_us=percentile([r['duration_us'] for r in writes],.99),
        target_writes_with_busy_samples=sum(r['dsi_busy_samples_inside']>0 for r in writes),
        target_writes_without_internal_hw_sample=sum(r['valid_hw_samples_inside']==0 for r in writes),
        software_presentation=dict(window_start_s=(window_start-h['begin_us'])/1e6,window_end_s=(window_end-h['begin_us'])/1e6,
            frames=len(ticks),fps=len(ticks)*1e6/(window_end-window_start),
            frame_interval_p95_ms=percentile(intervals,.95),frame_interval_p99_ms=percentile(intervals,.99),
            includes_static_time=start is None),
        attributable_frame_done_available=False,
        notes=[
            'CPU-only composition copies are not target framebuffer writes; only TARGET events are analyzed here.',
            'Target end means CPU stores issued, not proven device visibility or PP FRAME_DONE.',
            'span_bytes includes gaps between row slices; copied_bytes is the actual strided pixel byte count.',
            'No busy sample does not prove idle; short target writes may fit between hardware samples.',
            'SSPP raw address equality is not an independent proof of translation identity or per-line DMA reads.',
            'Uncontrolled autorefresh and sticky IRQs do not provide a completion event attributable to a software frame.',
            'Whole-window FPS/P95/P99 include static periods unless an independently documented scenario interval is selected.',
            'A and B share CPU staging/composition/damage comparison/history update; differences from legacy direct copy cannot be attributed solely to damage.',
            'Damage is derived from final pixels, not decoded CoreAnimation private damage metadata.'
        ])
    return summary,writes,buckets


def read_events(path):
    events=[]
    with path.open(newline='') as f:
        for row in csv.DictReader(f):
            if row['event'] in ('START','HW','END') or row['event'].startswith('TARGET_'):
                events.append({k:(int(v) if k not in ('event','video_seconds') else v) for k,v in row.items() if v!=''})
    return events


class Tests(unittest.TestCase):
    def header(self): return dict(width=4,height=3,row_bytes=24,cpu_fb_pa=4096,begin_us=1,end_us=1000,transport_complete=True,
                                  target_copy=dict(policy=2,requested=2,logical_width=4,logical_height=3))
    def pair(self):
        r=dict(sequence=1,event='TARGET_BEGIN',begin_us=10,end_us=11,present_id=1,write_generation=1,policy=2,
               buffer_pa=4096,swap=1,x0=1,y0=1,x1=3,y1=3,stride=24,row_bytes=8,rows=2,offset=28,span_bytes=32,
               copied_bytes=16,reason=0,external_epoch=0)
        return [r,dict(r,sequence=2,event='TARGET_END',begin_us=20,end_us=21)]
    def test_stride(self):
        h=self.header(); r=self.pair()[0]; self.assertTrue(check_rect(r,h)); self.assertEqual(r['span_bytes'],32); self.assertEqual(r['copied_bytes'],16)
    def test_outside(self):
        r=self.pair()[0]; r['x1']=5; self.assertFalse(check_rect(r,self.header()))
    def test_bad_span(self):
        r=self.pair()[0]; r['span_bytes']=16; self.assertFalse(check_rect(r,self.header()))
    def test_pair(self):
        s,w,_=analyze(self.header(),self.pair(),2); self.assertTrue(s['target_range_checks_passed']); self.assertIsNone(w[0]['frame_done_us'])
    def test_missing_sample(self):
        s,_,_=analyze(self.header(),self.pair(),2); self.assertEqual(s['target_writes_without_internal_hw_sample'],1); self.assertFalse(s['attributable_frame_done_available'])
    def test_busy_not_frame_done(self):
        rows=self.pair()
        rows.insert(1,dict(sequence=3,event='HW',begin_us=12,end_us=13,valid=3,dsi_status=4,sspp_address=4096))
        summary,writes,_=analyze(self.header(),rows,2)
        self.assertEqual(summary['target_writes_with_busy_samples'],1)
        self.assertEqual(writes[0]['matching_address_busy_samples'],1)
        self.assertIsNone(writes[0]['frame_done_us'])

    def test_bad_end(self):
        rows=self.pair(); rows[1]['offset']=0; self.assertFalse(analyze(self.header(),rows,2)[0]['target_range_checks_passed'])
    def test_full_must_be_full(self):
        h=self.header(); h['target_copy'].update(policy=1,requested=1); rows=self.pair();
        for r in rows: r['policy']=1
        self.assertFalse(analyze(h,rows,1)[0]['target_range_checks_passed'])
    def test_negative_projection(self):
        h=self.header(); r=dict(flags=1,src_x=0,src_y=0,src_w=3,src_h=2,dst_x=-1,dst_y=-1,dst_w=5,dst_h=4,
            surface_width=3,surface_height=2,source_stride=16,target_stride=24,clip_x0=0,clip_y0=0,clip_x1=4,clip_y1=3)
        self.assertTrue(check_geometry(r,h)); r['clip_x1']=3; self.assertFalse(check_geometry(r,h))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('directory',nargs='?',type=Path); p.add_argument('--policy',type=int,choices=(1,2)); p.add_argument('--out',type=Path)
    p.add_argument('--start',type=float); p.add_argument('--end',type=float); p.add_argument('--self-test',action='store_true')
    a=p.parse_args()
    if a.self_test: return 0 if unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful() else 1
    if not a.directory or not a.policy or not a.out: p.error('directory, policy and NEW output directory required')
    try:
        h=json.loads((a.directory/'summary.json').read_text())['header']
        summary,writes,buckets=analyze(h,read_events(a.directory/'timeline.csv'),a.policy,a.start,a.end)
        a.out.mkdir(parents=True,exist_ok=False)
        for name,rows in (('target-writes.csv',writes),('fps-windows.csv',buckets)):
            with (a.out/name).open('w',newline='') as f:
                if rows:
                    writer=csv.DictWriter(f,list(rows[0])); writer.writeheader(); writer.writerows(rows)
        (a.out/'target-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
        print(json.dumps(summary,indent=2))
    except (ValueError,OSError) as exc: p.error(str(exc))
    return 0 if summary['target_range_checks_passed'] else 2

if __name__=='__main__': raise SystemExit(main())
