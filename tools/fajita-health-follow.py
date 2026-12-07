#!/usr/bin/env python3
"""Bounded read-only observation after an explicitly authorized health kernel run.
Never boots, stages a kernel/root, starts a run, stops, reboots or writes a partition.
Live log requests stop after 45s from the run request: oem log after return would
replace the staged final kernel log with loader-only text. Early-return races can
still lose a final log; that is incomplete evidence, never a success or retry.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import time

spec=importlib.util.spec_from_file_location('health_analysis',Path(__file__).with_name('health-diag-analyze.py'))
a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)


def getvar(text,key):
    values=re.findall(r'(?m)^(?:\(bootloader\)\s*)?'+re.escape(key)+r':[^\S\r\n]*([^\r\n]*)$',text)
    if len(values)!=1 or not values[0].strip():raise ValueError('missing/ambiguous '+key)
    return values[0].strip()


def observe(fastboot,expected_hash,epoch,run_started_at,out):
    fastboot=Path(fastboot);out=Path(out)
    if not fastboot.is_absolute() or not fastboot.is_file():raise ValueError('absolute fastboot executable required')
    if hashlib.sha256(fastboot.read_bytes()).hexdigest()!=expected_hash:raise ValueError('fastboot executable hash mismatch')
    if not 0<epoch<1<<64:raise ValueError('invalid epoch')
    age=time.time()-run_started_at
    if not 0<=age<150:raise ValueError('run-request timestamp invalid/stale; no phone query issued')
    out.mkdir(parents=True,exist_ok=False)
    start=time.monotonic();deadline=start+150-age
    report=dict(state='OBSERVING',epoch=epoch,run_started_at=run_started_at,commands=[],captures=[],
                phone_boot_commands=0,phone_run_commands=0,automatic_recovery=False,physical_poweroff_verified=False)
    def save(): (out/'observation.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    def command(args,limit=10):
        remaining=deadline-time.monotonic()
        if remaining<=0:raise TimeoutError('host observation deadline; phone shutdown NOT proven')
        argv=[str(fastboot),'-s','xnuloader',*args]
        row=dict(argv=argv)
        try:
            p=subprocess.run(argv,stdin=subprocess.DEVNULL,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=min(limit,remaining),shell=False)
            row.update(exit=p.returncode,stdout=p.stdout,stderr=p.stderr)
        except OSError as exc:
            row.update(exit='LAUNCH_ERROR',error=str(exc));report['commands'].append(row);save();raise
        except subprocess.TimeoutExpired as exc:
            def text(value):return value.decode('utf-8','replace') if isinstance(value,bytes) else value
            row.update(exit='TIMEOUT',stdout=text(exc.stdout),stderr=text(exc.stderr));report['commands'].append(row);save();raise
        report['commands'].append(row);save()
        if p.returncode:raise RuntimeError('observation command failed; no retry')
        return p.stdout+'\n'+p.stderr
    def capture(name,live):
        if live:command(['oem','log'])
        path=out/name
        if path.exists():raise ValueError('capture path already exists')
        completed=False
        try:
            command(['get_staged',str(path.resolve())],20)
            completed=True
        finally:
            if path.is_file():
                size=path.stat().st_size
                digest=hashlib.sha256(path.read_bytes()).hexdigest() if size<=a.MAX_LOG else None
                report['captures'].append(dict(path=path.name,bytes=size,sha256=digest,live=live,transfer_succeeded=completed));save()
        if not path.is_file() or path.stat().st_size>a.MAX_LOG:raise ValueError('missing/oversized raw log')
        return path.read_bytes()
    save()
    try:
        devices=command(['devices'])
        if [x.split() for x in devices.splitlines() if x.strip()]!=[['xnuloader','fastboot']]:raise ValueError('not exactly one selected loader')
        if getvar(command(['getvar','product']),'product')!='xnuloader':raise ValueError('wrong product')
        if getvar(command(['getvar','ram-only']),'ram-only')!='1':raise ValueError('RAM-only marker absent')
        next_log=0;number=0
        while time.monotonic()<deadline:
            response=command(['getvar','result'])
            result=getvar(response,'result')
            parts=result.split();state=parts[0]
            (out/'last-result.txt').write_text(response,encoding='utf-8')
            if state not in ('running','returned','hung','not-started','no-such-core','early-exception') or len(parts)!=3 or not all(x.isdigit() for x in parts[1:]):
                raise ValueError('unexpected result; no kernel run or staged-log type inferred')
            if state!='running':
                raw=capture('terminal.raw',False)
                report['loader_result']=result
                if state=='returned':
                    assessment=a.analyze(raw,response,epoch)
                    (out/'analysis.json').write_text(json.dumps(assessment,indent=2),encoding='utf-8')
                    report['state']=assessment['state']
                else:report['state']='TERMINAL_FAILURE_OR_NO_RUN'
                break
            elapsed=age+time.monotonic()-start
            if elapsed<45 and elapsed>=next_log:
                raw=capture(f'live-{number:03d}.raw',True);number+=1;next_log=elapsed+5
                text=raw.decode('utf-8','replace')
                if a.FAILURE.search(text) or re.search(r'health-diag: sample[^\r\n]* status=(?:9|10|11) ready=0',text):
                    report['state']='UNSAFE_LOG_OBSERVED_STOPPED';report['manual_recovery_required']=True;break
            time.sleep(min(2,max(0,deadline-time.monotonic())))
        else:report['state']='HOST_DEADLINE_PHONE_STATE_UNKNOWN'
    except (OSError,ValueError,RuntimeError,TimeoutError,subprocess.TimeoutExpired) as exc:
        report['state']='OBSERVATION_FAILED_PHONE_STATE_UNKNOWN';report['error']=str(exc)
    finally:
        report['finished_at']=time.time();save()
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--fastboot',type=Path,required=True);p.add_argument('--fastboot-sha256',required=True)
    p.add_argument('--epoch',type=int,required=True);p.add_argument('--run-started-at',type=float,required=True)
    p.add_argument('--out',type=Path,required=True);p.add_argument('--confirm',choices=['OBSERVE_ONE_HEALTH_RUN'],required=True)
    args=p.parse_args();result=observe(args.fastboot,args.fastboot_sha256,args.epoch,args.run_started_at,args.out)
    print(json.dumps(result,indent=2))
    return 0 if result['state']=='OBSERVATION_AND_RETURN_EVIDENCE' else 2

if __name__=='__main__':raise SystemExit(main())
