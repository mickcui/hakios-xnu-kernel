#!/usr/bin/env python3
"""Offline analyzer checks against actual-C host output plus labeled mutations."""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import unittest
spec=importlib.util.spec_from_file_location('analyze',Path(__file__).with_name('health-diag-analyze.py'))
a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)
DATA=None

def loader(data,state='returned',extra=0):return f'result: {state} {len(data)+extra} 0\n'
def check(data):return a.analyze(data,loader(data),1794614400)

class Tests(unittest.TestCase):
    def test_actual_c_fixture(self):
        r=check(DATA);self.assertEqual(r['errors'],[])
        self.assertEqual(r['sample_count'],50);self.assertEqual(r['ready_count'],47)
        self.assertTrue(r['initial_nonready_observed']);self.assertTrue(r['transition_observed'])
        self.assertFalse(r['hardware_protection_verified']);self.assertFalse(r['physical_poweroff_verified'])
    def test_panic_despite_returned_zero(self):
        data=DATA+b'panic(cpu 7 caller fixture): HOST MUTATION\n'
        self.assertIn('failure_marker_seen',check(data)['errors'])
    def test_failed_loader_states(self):
        for state in ('hung','not-started','early-exception','running'):
            with self.subTest(state=state):self.assertIn('returned_result_missing_or_failed',a.analyze(DATA,loader(DATA,state),1794614400)['errors'])
    def test_missing_truncated_and_bad_epoch(self):
        for data in (b'',DATA[:len(DATA)//2],DATA.replace(b'health-diag: end',b'ignored: end'),DATA.replace(b'epoch=1794614400',b'epoch=1794614401')):
            self.assertTrue(check(data)['errors'])
        with self.assertRaises(ValueError):a.analyze(DATA,loader(DATA),0)
    def test_lengths_and_timer(self):
        self.assertIn('final_log_length_mismatch',a.analyze(DATA,loader(DATA,extra=1),1794614400)['errors'])
        self.assertIn('timer_return_not_observed',check(DATA.replace(b'--- loader_return_after expired ---',b'no timer evidence'))['errors'])
    def test_sequence_and_duplicates(self):
        line=next(x for x in DATA.splitlines(keepends=True) if b'sample seq=5 ' in x)
        self.assertIn('missing_sample_sequence',check(DATA.replace(line,b''))['errors'])
        dup=check(DATA+line);self.assertEqual(dup['errors'],[]);self.assertEqual(dup['duplicate_samples'],1)
        self.assertIn('conflicting_duplicate',check(DATA+line.replace(b'soc=77',b'soc=78'))['errors'])
    def test_ready_bounds(self):
        line=next(x for x in DATA.splitlines(keepends=True) if b'sample seq=5 ' in x)
        for old,new in [(b'soc=77',b'soc=20'),(b'battery_mc=30000',b'battery_mc=60000'),
                        (b'maximum_mc=40000',b'maximum_mc=95000'),(b'bq_flags=0',b'bq_flags=1'),
                        (b'tsens_source=3',b'tsens_source=2'),(b'mask=1fffff',b'mask=1fff'),
                        (b'bq_age_ms=1',b'bq_age_ms=10000'),(b'tsens_age_ms=1',b'tsens_age_ms=4000')]:
            with self.subTest(new=new):self.assertIn('inconsistent_ready_sample',check(DATA.replace(line,line.replace(old,new)))['errors'])
    def test_generations(self):
        frozen=re.sub(rb'bq_gen=\d+',b'bq_gen=1',DATA)
        self.assertIn('source_not_updated',check(frozen)['errors'])
        line=next(x for x in DATA.splitlines(keepends=True) if b'sample seq=5 ' in x)
        mutated=re.sub(rb'bq_gen=\d+',b'bq_gen=1000',line)
        self.assertIn('source_generation_regressed',check(DATA.replace(line,mutated))['errors'])
    def test_abi_invalid_values(self):
        for old,new in [(b'bq_valid=0',b'bq_valid=2'),(b'bq_source=0',b'bq_source=9'),
                        (b'bq_gen=0',b'bq_gen=99999999999999999999'),(b'bq_age_ms=-1',b'bq_age_ms=-2')]:
            self.assertIn('sample_numeric',check(DATA.replace(old,new))['errors'])
    def test_loader_raw_envelope_and_null_filtering(self):
        kernel=DATA+b'\0'
        raw=b'LOADER HOST FIXTURE\n'+b'\n== KERNEL LOG ==\n'+kernel+b'\n== END OF LOG ==\n'
        result=a.analyze(raw,loader(kernel),1794614400)
        self.assertEqual(result['errors'],[]);self.assertTrue(result['loader_log_envelope'])
        self.assertEqual(result['kernel_log_bytes'],len(kernel))
        self.assertIn('final_log_length_mismatch',a.analyze(raw.replace(b'\0',b''),loader(kernel),1794614400)['errors'])
        self.assertIn('invalid_loader_log_envelope',a.analyze(raw+b'extra',loader(kernel),1794614400)['errors'])
        bad=raw.replace(b'LOADER HOST FIXTURE',b'GPU restoration FAIL')
        self.assertIn('failure_marker_seen',a.analyze(bad,loader(kernel),1794614400)['errors'])

    def test_initial_ready_not_fabricated(self):
        source=next(x for x in DATA.splitlines(keepends=True) if b'sample seq=3 ' in x)
        data=DATA
        for i in range(3):
            old=next(x for x in data.splitlines(keepends=True) if f'sample seq={i} '.encode() in x)
            new=source.replace(b'seq=3 ',f'seq={i} '.encode()).replace(b'elapsed_ms=3000 ',f'elapsed_ms={i*1000} '.encode())
            data=data.replace(old,new)
        data=data.replace(b'samples=50 ready=47 not_ready=3 transitions=1',b'samples=50 ready=50 not_ready=0 transitions=0')
        result=check(data);self.assertEqual(result['errors'],[])
        self.assertFalse(result['initial_nonready_observed']);self.assertFalse(result['transition_observed'])

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--fixture',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    args=p.parse_args();DATA=args.fixture.read_bytes()+b'--- loader_return_after expired ---\n'
    args.out.mkdir(parents=True,exist_ok=False)
    import io
    stream=io.StringIO();r=unittest.TextTestRunner(stream=stream,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests))
    (args.out/'test.log').write_text(stream.getvalue(),encoding='utf-8')
    (args.out/'result.json').write_text(json.dumps(dict(tests=r.testsRun,failures=len(r.failures),errors=len(r.errors),exit=0 if r.wasSuccessful() else 1,phone_operations=0,fixture_scope='Actual-C host logger output with synthetic loader return marker; not phone evidence'),indent=2))
    print(stream.getvalue());raise SystemExit(0 if r.wasSuccessful() else 1)
