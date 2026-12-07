#!/usr/bin/env python3
"""Read-only collector state-machine tests; every fastboot call is mocked."""
import argparse
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('follow',Path(__file__).with_name('fajita-health-follow.py'))
f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
FIXTURE=None

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.exe=self.root/'fastboot.exe';self.exe.write_bytes(b'MOCK ONLY NEVER EXECUTED')
        self.hash=hashlib.sha256(self.exe.read_bytes()).hexdigest();self.mono=0;self.state='running'
        self.states=['running','returned'];self.calls=[];self.fail=None;self.bad=False
        self.kernel=FIXTURE+b'--- loader_return_after expired ---\n'
        self.raw=b'HOST LOADER FIXTURE\n\n== KERNEL LOG ==\n'+self.kernel+b'\n== END OF LOG ==\n'
        patch.object(f.time,'time',side_effect=lambda:1000+self.mono).start()
        patch.object(f.time,'monotonic',side_effect=lambda:self.mono).start()
        patch.object(f.time,'sleep',side_effect=self.sleep).start()
        patch.object(f.subprocess,'run',side_effect=self.fake_run).start()
        self.addCleanup(patch.stopall)
    def sleep(self,n):self.mono+=n
    def fake_run(self,argv,**kw):
        self.assertEqual(argv[:3],[str(self.exe),'-s','xnuloader']);self.assertFalse(kw['shell'])
        self.assertGreater(kw['timeout'],0);self.assertLessEqual(kw['timeout'],20)
        cmd=argv[3:];self.calls.append(cmd)
        if self.fail=='launch':raise OSError('mock launch failure')
        if self.fail=='timeout':raise subprocess.TimeoutExpired(argv,10,output=b'partial metadata')
        stdout='';stderr=''
        if cmd==['devices']:stdout='xnuloader\tfastboot\n'
        elif cmd==['getvar','product']:stderr='product: '+('other' if self.fail=='identity' else 'xnuloader')+'\n'
        elif cmd==['getvar','ram-only']:stderr='ram-only: 1\n'
        elif cmd==['getvar','result']:
            self.state=self.states.pop(0) if self.states else self.state
            stderr='result: '+self.state+(f' {len(self.kernel)} 0' if self.state!='idle' else '')+'\n'
        elif cmd==['oem','log']:
            self.assertEqual(self.state,'running','must not overwrite final staging after returned')
        elif cmd[0]=='get_staged':
            data=self.raw if self.state=='returned' else b'LIVE HOST FIXTURE\n'
            if self.bad:data+=b'panic(cpu 7 caller fixture): mock fault\n'
            Path(cmd[1]).write_bytes(data)
            if self.fail=='transfer':return subprocess.CompletedProcess(argv,1,stdout,'mock transfer failed')
        else:self.fail_test('unexpected command '+repr(cmd))
        return subprocess.CompletedProcess(argv,0,stdout,stderr)
    def fail_test(self,message):raise AssertionError(message)
    def observe(self,age=0):return f.observe(self.exe,self.hash,1794614400,1000-age,self.root/'out')
    def test_success_preserves_raw(self):
        r=self.observe();self.assertEqual(r['state'],'OBSERVATION_AND_RETURN_EVIDENCE')
        self.assertEqual((self.root/'out/terminal.raw').read_bytes(),self.raw)
        self.assertFalse(r['physical_poweroff_verified']);self.assertEqual(r['phone_run_commands'],0)
        self.assertEqual(self.calls.count(['oem','log']),1)
    def test_no_live_log_request_near_return(self):
        r=self.observe(age=46);self.assertEqual(r['state'],'OBSERVATION_AND_RETURN_EVIDENCE')
        self.assertNotIn(['oem','log'],self.calls)
    def test_returned_first_never_resets_staged_log(self):
        self.states=['returned'];self.assertEqual(self.observe()['state'],'OBSERVATION_AND_RETURN_EVIDENCE')
        self.assertNotIn(['oem','log'],self.calls)
    def test_idle_is_not_a_run(self):
        self.states=['idle'];self.assertEqual(self.observe()['state'],'OBSERVATION_FAILED_PHONE_STATE_UNKNOWN')
        self.assertFalse(any(c[0]=='get_staged' for c in self.calls))
    def test_hung_preserves_terminal_data_without_recovery(self):
        self.states=['hung'];r=self.observe()
        self.assertEqual(r['state'],'TERMINAL_FAILURE_OR_NO_RUN')
        self.assertTrue((self.root/'out/terminal.raw').exists())
        self.assertNotIn(['oem','log'],self.calls)
        self.assertFalse(any(c[0] in ('boot','stage','flash','reboot') or c==['oem','run'] or c==['oem','stop'] for c in self.calls))

    def test_deadline_no_restart(self):
        self.states=['running'];r=self.observe(age=149)
        self.assertEqual(r['state'],'HOST_DEADLINE_PHONE_STATE_UNKNOWN')
        self.assertTrue(all(c[0] not in ('boot','stage','flash','reboot') for c in self.calls))
    def test_unsafe_live_stops(self):
        self.bad=True;self.states=['running']
        self.assertEqual(self.observe()['state'],'UNSAFE_LOG_OBSERVED_STOPPED')
        self.assertEqual(sum(c==['getvar','result'] for c in self.calls),1)
    def test_partial_transfer_kept(self):
        self.fail='transfer';r=self.observe()
        self.assertEqual(r['state'],'OBSERVATION_FAILED_PHONE_STATE_UNKNOWN')
        self.assertTrue((self.root/'out/live-000.raw').exists())
        self.assertFalse(r['captures'][0]['transfer_succeeded'])
    def test_failures_no_retry(self):
        self.fail='timeout';r=self.observe();self.assertEqual(len(self.calls),1)
        self.assertEqual(r['commands'][0]['exit'],'TIMEOUT')
    def test_launch_failure_recorded(self):
        self.fail='launch';r=self.observe();self.assertEqual(len(self.calls),1)
        self.assertEqual(r['commands'][0]['exit'],'LAUNCH_ERROR')
    def test_identity_failure(self):
        self.fail='identity';self.assertEqual(self.observe()['state'],'OBSERVATION_FAILED_PHONE_STATE_UNKNOWN')
        self.assertEqual(len(self.calls),2)
    def test_invalid_time_and_hash_no_queries(self):
        for age in (-1,150,1000):
            with self.assertRaises(ValueError):self.observe(age)
        with self.assertRaises(ValueError):f.observe(self.exe,'0'*64,1794614400,1000,self.root/'out')
        self.assertEqual(self.calls,[])

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--fixture',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    args=p.parse_args();FIXTURE=args.fixture.read_bytes();args.out.mkdir(parents=True,exist_ok=False)
    stream=io.StringIO();r=unittest.TextTestRunner(stream=stream,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests))
    (args.out/'test.log').write_text(stream.getvalue(),encoding='utf-8')
    (args.out/'result.json').write_text(json.dumps(dict(tests=r.testsRun,failures=len(r.failures),errors=len(r.errors),exit=0 if r.wasSuccessful() else 1,real_phone_commands=0,scope='ALL_SUBPROCESS_MOCKED'),indent=2))
    print(stream.getvalue());raise SystemExit(0 if r.wasSuccessful() else 1)
