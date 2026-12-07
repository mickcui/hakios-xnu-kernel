#!/usr/bin/env python3
"""Audit Phase-1 lease events in decoded timeline.csv; never claims DPU ownership is fixed."""
import argparse
import collections
import csv
import json
from pathlib import Path
import unittest


def complete(done, wanted):
    return wanted != 0 and ((done-wanted) & 0xffffffff) < 0x80000000


def audit(rows):
    leases, active, copies = {}, collections.defaultdict(set), {}
    counts = collections.Counter()
    failures = []
    def bad(r, why):
        counts['violations'] += 1
        if len(failures) < 32: failures.append(dict(sequence=r.get('sequence'), event=r['event'], reason=why))
    for row in rows:
        r = {k: (int(v) if v not in ('', None) and k != 'event' else v) for k,v in row.items()
             if k in ('sequence','event','flags','object_id','sid','swap','layer','source_va','destination_va',
                      'ref_generation','write_generation','drawn','write_fence','completed','faults','target','aux0')}
        ev = r['event']
        if ev.startswith('LEASE_') or ev.startswith('REUSE_'): counts[ev] += 1
        if ev in ('LEASE_ACQUIRE','LEASE_READY'):
            lid, bid = r['destination_va'], r['source_va']
            if not lid or not bid or not r['target']: bad(r,'missing immutable lease/backing/fence identity'); continue
            if r['ref_generation'] != r['write_generation'] or r['target'] != r['write_fence']:
                bad(r,'acquisition/ready generation is inconsistent')
            if ev == 'LEASE_ACQUIRE' and lid in leases: bad(r,'duplicate lease identity')
            if lid not in leases:
                leases[lid] = dict(backing=bid, generation=r['ref_generation'], fence=r['target'],
                                   object_id=r['object_id'], sid=r['sid'], swap=r['swap'], layer=r['layer'],
                                   faults=r['faults'], ready=False, released=False)
                if ev == 'LEASE_READY': counts['ready_at_start_boundary'] += 1
                active[bid].add(lid)
            lease = leases[lid]
            if (lease['backing'],lease['generation'],lease['fence'],lease['object_id']) != (
                    bid,r['ref_generation'],r['target'],r['object_id']): bad(r,'lease identity changed')
            if ev == 'LEASE_READY':
                if not r['flags'] & 1 or not complete(r['completed'],r['target']) or lease['faults'] != r['faults']:
                    bad(r,'ready without exact completed fence/fault epoch')
                lease['ready'] = True
        elif ev == 'LEASE_RELEASE':
            lid, bid = r['destination_va'], r['source_va']
            lease = leases.get(lid)
            if lease is None:
                counts['release_at_start_boundary'] += 1
                continue
            if lease['released'] or lease['backing'] != bid: bad(r,'duplicate release or wrong backing')
            if any(v['lease'] == lid for v in copies.values()): bad(r,'lease released before CPU copy end')
            lease['released'] = True
            active[bid].discard(lid)
        elif ev == 'LEASE_WRITE_SUBMIT':
            if r['aux0'] != 0 or active[r['source_va']]: bad(r,'new GPU write submitted while readers own backing')
        elif ev == 'LEASE_INVALID':
            bad(r,'kernel detected invalid object/generation/backing/fault epoch')
        elif ev == 'REUSE_BLOCKED':
            if r['aux0'] == 0: bad(r,'blocked producer without a reader')
        elif ev == 'REUSE_ALLOWED':
            if r['aux0'] != 0: bad(r,'producer allowed with live readers')
        elif ev in ('COPY_BEGIN','COPY_END'):
            counts[ev] += 1
            if not r['flags'] & 32:
                bad(r,'copy has no source lease evidence'); continue
            lid, bid = r['source_va'], r['destination_va']
            lease = leases.get(lid)
            if lease is None:
                # If the window begins inside a copy, only END can be unknown.
                if ev == 'COPY_END': counts['copy_end_at_start_boundary'] += 1; continue
                bad(r,'copy without an acquired/ready lease'); continue
            if not lease['ready'] or lease['released'] or lid not in active[bid]: bad(r,'copy outside a ready lease')
            if (bid,r['object_id'],r['sid'],r['swap'],r['layer'],r['ref_generation'],r['write_generation'],
                r['drawn'],r['write_fence'],r['faults']) != (
                lease['backing'],lease['object_id'],lease['sid'],lease['swap'],lease['layer'],lease['generation'],
                lease['generation'],lease['fence'],lease['fence'],lease['faults']): bad(r,'copy identity/generation/backing/fence changed')
            if not r['flags'] & 1 or not complete(r['completed'],lease['fence']): bad(r,'copy before exact fence completion')
            if ev == 'COPY_BEGIN':
                if r['target'] in copies: bad(r,'duplicate copy operation')
                copies[r['target']] = dict(lease=lid, backing=bid)
            else:
                before = copies.pop(r['target'],None)
                if before is None: counts['copy_end_at_start_boundary'] += 1
                elif before != dict(lease=lid,backing=bid): bad(r,'copy changed lease/backing')
                else: counts['validated_copy_pairs'] += 1
    return dict(counts=dict(counts), violations=failures,
                open_leases_at_end=sum(not x['released'] for x in leases.values()),
                open_copies_at_end=len(copies),
                observed_source_contract_holds=counts['violations']==0 and counts['validated_copy_pairs']>0,
                qualifications=[
                    'Requires transport_complete=true in the decoder summary; window edges may contain partial lifetimes.',
                    'GPU submission is observed, not an exact physical GPU-write start timestamp.',
                    'Only supported cooperative GPU-owned sources are covered; arbitrary stores through existing writable user mappings are not VM-protected.',
                    'This does not prove DPU scanout safety, lack of leaks outside the observed window, or five-minute visual acceptance.'
                ])


def event(name, **values):
    r=dict(sequence=1,event=name,flags=1,object_id=2,sid=2,swap=3,layer=0,source_va=9,destination_va=1,
           ref_generation=7,write_generation=7,drawn=10,write_fence=10,completed=10,faults=0,target=10,aux0=1)
    r.update(values); return r


class Tests(unittest.TestCase):
    def valid(self):
        return [event('LEASE_ACQUIRE'),event('LEASE_READY'),
                event('COPY_BEGIN',flags=33,source_va=1,destination_va=9,target=55),
                event('COPY_END',flags=33,source_va=1,destination_va=9,target=55),
                event('LEASE_RELEASE',aux0=0)]
    def test_valid(self):
        r=audit(self.valid()); self.assertTrue(r['observed_source_contract_holds']); self.assertEqual(r['open_leases_at_end'],0)
    def test_reuse(self):
        rows=self.valid(); rows.insert(3,event('LEASE_WRITE_SUBMIT',source_va=9,aux0=1)); self.assertFalse(audit(rows)['observed_source_contract_holds'])
    def test_early_release(self):
        rows=self.valid(); rows[3],rows[4]=rows[4],rows[3]; self.assertFalse(audit(rows)['observed_source_contract_holds'])
    def test_wrong_generation(self):
        rows=self.valid(); rows[2]['write_generation']=8; self.assertFalse(audit(rows)['observed_source_contract_holds'])
    def test_wrong_backing(self):
        rows=self.valid(); rows[3]['destination_va']=99; self.assertFalse(audit(rows)['observed_source_contract_holds'])
    def test_unfinished_fence(self):
        rows=self.valid(); rows[2]['completed']=9; self.assertFalse(audit(rows)['observed_source_contract_holds'])
    def test_reset(self):
        rows=self.valid(); rows[3]['faults']=1; self.assertFalse(audit(rows)['observed_source_contract_holds'])
    def test_boundary(self):
        r=audit(self.valid()[1:]); self.assertTrue(r['observed_source_contract_holds']); self.assertEqual(r['counts']['ready_at_start_boundary'],1)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('directory',nargs='?',type=Path)
    p.add_argument('--out',type=Path)
    p.add_argument('--self-test',action='store_true')
    a=p.parse_args()
    if a.self_test: return 0 if unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful() else 1
    if not a.directory: p.error('decoded timeline directory required')
    integrity=json.loads((a.directory/'summary.json').read_text())['header']['transport_complete']
    with (a.directory/'timeline.csv').open(newline='') as f: result=audit(csv.DictReader(f))
    result['transport_complete']=integrity
    result['observed_source_contract_holds'] &= integrity
    text=json.dumps(result,indent=2)
    print(text)
    if a.out:
        with a.out.open('x') as f: f.write(text+'\n')
    return 0 if result['observed_source_contract_holds'] else 2

if __name__=='__main__': raise SystemExit(main())
