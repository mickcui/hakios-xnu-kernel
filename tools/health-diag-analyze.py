#!/usr/bin/env python3
"""Offline health-log evidence checks. No phone actions or hardware acceptance."""
import argparse
import hashlib
import json
from pathlib import Path
import re

MAX_LOG=8*1024*1024
SAMPLE_KEYS=set('seq elapsed_ms status ready bq_source bq_valid bq_flags soc battery_mc bq_gen bq_age_ms tsens_source tsens_valid maximum_mc tsens_gen tsens_age_ms mask required'.split())
FAILURE=re.compile(r'panic\(|panic:|panic buffer|MEDIA QUIESCENCE UNCONFIRMED|early-exception|\b(?:restore|restoration)\s+(?:FAIL|FAILED)\b|bq274xx:.*(?:ending RAM run|incomplete/invalid)|health-diag: refused',re.I)


def fields(text):
    result={}
    for token in text.split():
        key,sep,value=token.partition('=')
        if not sep or key in result or not re.fullmatch('[a-z_]+',key) or len(value)>80:
            raise ValueError('invalid/duplicate diagnostic field')
        result[key]=value
    return result


def analyze(data, loader_result, epoch):
    if len(data)>MAX_LOG:raise ValueError('log too large')
    if not 0<epoch<1<<64:raise ValueError('invalid epoch')
    separator=b'\n== KERNEL LOG ==\n'; terminator=b'\n== END OF LOG ==\n'
    kernel=data; envelope=False; envelope_error=False
    if separator in data or terminator in data:
        envelope=True
        if data.count(separator)!=1 or data.count(terminator)!=1:
            envelope_error=True
        else:
            start=data.index(separator)+len(separator);end=data.index(terminator)
            if end<start or end+len(terminator)!=len(data):envelope_error=True
            else:kernel=data[start:end]
    text=kernel.decode('utf-8','replace')
    full_text=data.decode('utf-8','replace')
    errors=['invalid_loader_log_envelope'] if envelope_error else []
    begins=[]; ends=[]; samples={}; duplicates=0
    for line in text.splitlines():
        if 'health-diag:' not in line:continue
        record=line.split('health-diag:',1)[1].strip()
        kind,sep,body=record.partition(' ')
        if kind not in ('begin','sample','end') or not sep:
            errors.append('refused_or_malformed_record');continue
        try: row=fields(body)
        except ValueError:
            errors.append('malformed_fields');continue
        if kind=='begin':begins.append(row);continue
        if kind=='end':ends.append(row);continue
        if set(row)!=SAMPLE_KEYS:errors.append('sample_schema');continue
        parsed={}
        try:
            for key,value in row.items():
                hexfield=key in ('mask','required','bq_flags')
                if not re.fullmatch('[0-9a-f]{1,16}' if hexfield else '-?[0-9]{1,20}',value):raise ValueError()
                parsed[key]=int(value,16 if hexfield else 10)
            seq=parsed['seq']
            if not 0<=seq<51 or not 0<=parsed['status']<=12 or parsed['ready']!=int(parsed['status']==0):raise ValueError()
            if parsed['bq_valid'] not in (0,1) or parsed['tsens_valid'] not in (0,1):raise ValueError()
            if parsed['bq_source'] not in (0,1) or parsed['tsens_source'] not in (0,2,3):raise ValueError()
            if not 0<=parsed['bq_gen']<1<<64 or not 0<=parsed['tsens_gen']<1<<64 or parsed['bq_flags']>=1<<32:raise ValueError()
            if any(not -(1<<31)<=parsed[k]<1<<31 for k in ('soc','battery_mc','maximum_mc')):raise ValueError()
            if any(not -1<=parsed[k]<=(2**64-1)//1000000 for k in ('bq_age_ms','tsens_age_ms')):raise ValueError()
        except ValueError:
            errors.append('sample_numeric');continue
        if seq in samples:
            if samples[seq]!=parsed:errors.append('conflicting_duplicate')
            else:duplicates+=1
        else:samples[seq]=parsed
    expected_begin=dict(schema='1',epoch=str(epoch),window_s='50',period_s='1',external_return_s='60',observer_only='1')
    if not begins or any(row!=expected_begin for row in begins):errors.append('missing_or_mismatched_begin')
    ordered=[samples[i] for i in sorted(samples)]
    if not ordered or sorted(samples)!=list(range(len(samples))):errors.append('missing_sample_sequence')
    elapsed=[r['elapsed_ms'] for r in ordered]
    if any(not 0<=x<50000 for x in elapsed) or any(b<=a for a,b in zip(elapsed,elapsed[1:])):errors.append('elapsed_order')
    ready=[r for r in ordered if r['ready']]
    for r in ready:
        if not (r['bq_source']==1 and r['bq_valid']==1 and r['bq_flags']==0 and 20<r['soc']<=100 and -40000<=r['battery_mc']<60000
                and r['tsens_source']==3 and r['tsens_valid']==1 and -40000<=r['maximum_mc']<95000
                and r['mask']==r['required']==0x1fffff and 0<=r['bq_age_ms']<10000 and 0<=r['tsens_age_ms']<4000
                and r['bq_gen']>0 and r['tsens_gen']>0):errors.append('inconsistent_ready_sample')
    transitions=sum(a['status']!=b['status'] for a,b in zip(ordered,ordered[1:]))
    expected_end=dict(epoch=str(epoch),reason='window_complete',samples=str(len(ordered)),ready=str(len(ready)),
                      not_ready=str(len(ordered)-len(ready)),transitions=str(transitions),return_request='external',unverified_exit='1')
    if not ends or any(row!=expected_end for row in ends):errors.append('missing_or_mismatched_end')
    if len(ready)<3 or (ready and ready[-1]['elapsed_ms']-ready[0]['elapsed_ms']<10000):errors.append('insufficient_ready_observation')
    if ready and (ready[-1]['bq_gen']<=ready[0]['bq_gen'] or ready[-1]['tsens_gen']<=ready[0]['tsens_gen']):errors.append('source_not_updated')
    if any(b['bq_gen']<a['bq_gen'] or b['tsens_gen']<a['tsens_gen'] for a,b in zip(ready,ready[1:])):
        errors.append('source_generation_regressed')
    if any(r['status'] in (5,6,8,9,10,11,12) for r in ordered):errors.append('unsafe_or_invalid_health_observed')
    failure_lines=[line for line in full_text.splitlines() if FAILURE.search(line)]
    if failure_lines:errors.append('failure_marker_seen')
    if '--- loader_return_after expired ---' not in text:errors.append('timer_return_not_observed')
    matches=re.findall(r'(?m)^(?:\(bootloader\)\s*)?result:\s*(\S+)\s+(\d+)\s+(\d+)(?:\s+\[[^\r\n]*\])?\s*$',loader_result)
    returned=len(matches)==1 and matches[0][0]=='returned'
    if not returned:errors.append('returned_result_missing_or_failed')
    if returned and int(matches[0][1])!=len(kernel):errors.append('final_log_length_mismatch')
    return dict(state='OBSERVATION_AND_RETURN_EVIDENCE' if not errors else 'INCOMPLETE_OR_FAILED',
                errors=sorted(set(errors)),sample_count=len(ordered),ready_count=len(ready),
                nonready_count=len(ordered)-len(ready),transition_observed=bool(transitions),
                initial_nonready_observed=bool(ordered and not ordered[0]['ready']),duplicate_samples=duplicates,
                returned_observed=returned,no_failure_marker_seen=not failure_lines,failure_lines=failure_lines,
                input_sha256=hashlib.sha256(data).hexdigest(),loader_log_envelope=envelope,
                total_log_bytes=len(data),kernel_log_bytes=len(kernel),hardware_protection_verified=False,
                physical_poweroff_verified=False,boot_authorized=False,
                limitation='Logs can establish observed snapshots and a return, not conversion freshness, safety-trip recovery or future permission.')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--log',type=Path,required=True);p.add_argument('--loader-result',type=Path,required=True)
    p.add_argument('--epoch',type=int,required=True);p.add_argument('--out',type=Path,required=True)
    a=p.parse_args()
    with a.log.open('rb') as f:data=f.read(MAX_LOG+1)
    with a.loader_result.open('rb') as f:result=f.read(8193)
    if len(result)>8192:raise SystemExit('loader result too large')
    report=analyze(data,result.decode('utf-8','replace'),a.epoch)
    a.out.mkdir(parents=True,exist_ok=False)
    (a.out/'result.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report,indent=2))
    return 0 if not report['errors'] else 2

if __name__=='__main__':raise SystemExit(main())
