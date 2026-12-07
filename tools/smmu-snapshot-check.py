#!/usr/bin/env python3
"""Offline SDM845 Apps-SMMU snapshot inventory; never authorizes hardware writes.

Input is a bounded JSON observation from ONE session, not a register access API.
No device connection, MMIO, reset, firmware calls or experiment execution.
Run with python3 -I. Exit 0 means a report was produced, NOT hardware admission.
"""
import argparse
import json
from pathlib import Path

CAMSS_SIDS = (0x808, 0x810, 0x818, 0xc08, 0xc10, 0xc18)
MAX_INPUT = 256 * 1024


def word(value, name, maximum=0xffffffff):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f'{name}: expected unsigned integer <= {maximum}')
    return value


def keys(obj, allowed, required, name):
    if not isinstance(obj, dict) or set(obj) - allowed or not required <= set(obj):
        raise ValueError(f'{name}: missing or unsupported fields')


def decode_s2cr(value):
    word(value, 's2cr')
    kind = (value >> 16) & 3
    return {'raw': f'0x{value:08x}', 'type': ('TRANS', 'BYPASS', 'FAULT', 'RESERVED')[kind],
            'cbndx': value & 255, 'privcfg': (value >> 24) & 3,
            'exidvalid': bool(value & (1 << 10))}


def classify_probe_readback(value):
    """Classify only the proposed single 0x100ff observation, not full quirk state."""
    fields = decode_s2cr(value)
    outcome = {0x200ff: 'FAULT_READBACK_CONVERSION_OR_IGNORE',
               0x100ff: 'BYPASS_ACCEPTED_CONVERSION_NOT_OBSERVED'}.get(value, 'INCONCLUSIVE')
    return {'observation': fields, 'outcome': outcome, 'conversion_proven': False,
            'full_quirk_proven': False, 'restore_proven': False, 'write_authorized': False}


def assess(data):
    keys(data, {'schema', 'session', 'origin', 'source', 'registers', 'slots', 'contexts'},
         {'schema', 'session', 'origin', 'source', 'registers', 'slots', 'contexts'}, 'snapshot')
    if type(data['schema']) is not int or data['schema'] != 1:
        raise ValueError('unsupported schema')
    for name in ('session', 'source'):
        if not isinstance(data[name], str) or not 1 <= len(data[name]) <= 1024:
            raise ValueError(f'{name}: expected nonempty bounded string')
    if data['origin'] not in ('historical', 'current-capture', 'test-fixture'):
        raise ValueError('origin: unsupported observation kind')
    registers = data['registers']
    keys(registers, {'scr0', 'idr0', 'idr1', 'idr2', 'iidr', 'gfsr'}, set(), 'registers')
    for name, value in registers.items():
        word(value, name)
        if value == 0xffffffff:
            raise ValueError(f'{name}: all-ones observation is not usable evidence')
    for name, limit in (('slots', 128), ('contexts', 128)):
        if not isinstance(data[name], list) or len(data[name]) > limit:
            raise ValueError(f'{name}: expected bounded list')
    nsmr = registers['idr0'] & 255 if 'idr0' in registers else None
    ncb = registers['idr1'] & 255 if 'idr1' in registers else None
    blocked = ['NO_FIRMWARE_OWNERSHIP_CONTRACT', 'NO_SESSION_EXCLUSIVE_LEASE',
               'NO_HARDWARE_VERIFIED_EXCEPTION_RECOVERY']
    if data['origin'] != 'current-capture':
        blocked.append('NOT_CURRENT_SESSION_EVIDENCE')
    if not {'scr0', 'idr0', 'idr1', 'gfsr'} <= set(registers):
        blocked.append('INCOMPLETE_GLOBAL_SNAPSHOT')
    if nsmr is not None and not 1 <= nsmr <= 128:
        blocked.append('UNSUPPORTED_MAPPING_GEOMETRY')
    if ncb is not None and not 1 <= ncb <= 128:
        blocked.append('UNSUPPORTED_CONTEXT_GEOMETRY')
    scr0 = registers.get('scr0')
    normal_mode = scr0 is not None and not (scr0 & 8)
    if scr0 is None:
        blocked.append('VALIDITY_MODE_UNKNOWN')
    elif scr0 & 8:
        blocked.append('EXID_MODE_NOT_INTERPRETED')
    if scr0 is not None and scr0 & 1:
        blocked.append('GLOBAL_CLIENT_DISABLED')
    if 'idr0' in registers and not registers['idr0'] & (1 << 27):
        blocked.append('STREAM_MATCHING_NOT_ADVERTISED')
    if registers.get('gfsr', 0):
        blocked.append('GLOBAL_FAULT_PRESENT_NO_ACK')
    slots, indices, refs, overlaps = [], set(), set(), []
    for entry in data['slots']:
        keys(entry, {'index', 'smr', 's2cr'}, {'index', 'smr', 's2cr'}, 'slot')
        index = word(entry['index'], 'slot index', 127)
        if index in indices or (nsmr is not None and index >= nsmr):
            raise ValueError('duplicate or capability-out-of-range slot')
        indices.add(index)
        smr, s2cr = word(entry['smr'], 'smr'), word(entry['s2cr'], 's2cr')
        if smr == 0xffffffff or s2cr == 0xffffffff:
            raise ValueError('all-ones slot observation is not usable evidence')
        valid = bool(smr & 0x80000000) if normal_mode else None
        sid, mask = smr & 0x7fff, (smr >> 16) & 0x7fff
        row = {'index': index, 'smr_raw': f'0x{smr:08x}', 'valid': valid,
               'sid': sid if normal_mode else None, 'mask': mask if normal_mode else None,
               's2cr': decode_s2cr(s2cr), 'ownership_proven': False}
        slots.append(row)
        if valid:
            matching = [sid_ for sid_ in CAMSS_SIDS if not ((sid ^ sid_) & ~mask)]
            if matching:
                overlaps.append({'index': index, 'camera_sids': matching})
            if row['s2cr']['type'] == 'TRANS':
                cb = s2cr & 255
                refs.add(cb)
                if ncb is not None and cb >= ncb:
                    blocked.append('ACTIVE_TRANS_CB_OUT_OF_RANGE')
    complete = normal_mode and nsmr is not None and 1 <= nsmr <= 128 and indices == set(range(nsmr))
    if not complete:
        blocked.append('INCOMPLETE_OR_UNINTERPRETED_STREAM_TABLE')
    contexts, seen = [], set()
    for entry in data['contexts']:
        keys(entry, {'index', 'sctlr', 'fsr'}, {'index', 'sctlr', 'fsr'}, 'context')
        index = word(entry['index'], 'context index', 127)
        if index in seen or (ncb is not None and index >= ncb):
            raise ValueError('duplicate or capability-out-of-range context')
        seen.add(index)
        control, fsr = word(entry['sctlr'], 'sctlr'), word(entry['fsr'], 'fsr')
        if control == 0xffffffff or fsr == 0xffffffff:
            raise ValueError('all-ones context observation is not usable evidence')
        contexts.append({'index': index, 'enabled': bool(control & 1), 'fsr_raw': f'0x{fsr:08x}',
                         'referenced_by_visible_active_trans': index in refs, 'ownership_proven': False})
    target = next((slot for slot in slots if slot['index'] == 9), None)
    if target is None:
        blocked.append('SLOT9_NOT_OBSERVED')
    elif target['valid'] is not False:
        blocked.append('SLOT9_NOT_PROVEN_INVALID')
    elif target['s2cr']['raw'] != '0x000200ff':
        blocked.append('SLOT9_NOT_PROPOSED_BASELINE')
    return {'session': data['session'], 'origin': data['origin'], 'source': data['source'],
            'num_mapping_groups_observed': nsmr, 'num_context_banks_observed': ncb,
            'complete_non_exid_stream_snapshot': bool(complete), 'slots': slots, 'contexts': contexts,
            'active_trans_cb_references': sorted(refs), 'camss_matching_entries': overlaps,
            'slot9_ownership_proven': False, 'context_bank_programming_required_for_probe': False,
            'write_authorized': False, 'state': 'BLOCKED_SAFETY', 'blockers': sorted(set(blocked))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    args = parser.parse_args()
    try:
        with args.snapshot.open('rb') as source:
            raw = source.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError('snapshot exceeds 256 KiB limit')
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError(f'duplicate JSON key: {key}')
                result[key] = value
            return result
        data = json.loads(raw, object_pairs_hook=unique_object)
        report = assess(data)
    except (OSError, ValueError, TypeError, RecursionError) as error:
        parser.exit(2, f'smmu-snapshot-check: {error}\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
