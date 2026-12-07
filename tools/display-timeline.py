#!/usr/bin/env python3
"""Decode HDTRACE1 RAM timelines. Observations are not an ownership mechanism.

python -I tools/display-timeline.py TRACE.bin --out NEW_DIRECTORY [--recording recording.raw]
python -I tools/display-timeline.py --self-test

Exports every committed record chronologically, per-copy generation checks, buffer
state observations, and bounded DSI busy transitions. Never invents Frame Done
instants from sticky IRQ bits. GPU WRITE flags are declarations, not pixel-write
proof; a programmed SSPP address is not automatically a physical address.
"""
import argparse
import bisect
import collections
import csv
import json
from pathlib import Path
import struct
import unittest

MAGIC = 0x3145434152544448
MAX_BYTES = 128 << 20
HEADER = struct.Struct('<Q4I6Q6IQ152s')
PREFIX = struct.Struct('<QQQII')
GPU = struct.Struct('<5Q14I')
HW = struct.Struct('<2Q20I')
TARGET = struct.Struct('<6Q12I')
GEOMETRY = struct.Struct('<2Q12i8I')
assert TARGET.size == GEOMETRY.size == 96
assert HEADER.size == 256 and PREFIX.size + GPU.size == PREFIX.size + HW.size == 128
HEADER_NAMES = ('magic version header_bytes record_bytes capacity reserved_records committed_records '
                'dropped_records begin_us end_us cpu_fb_pa state flags width height row_bytes '
                'sample_us buffer_bytes padding').split()
GPU_NAMES = ('object_id ref_generation write_generation source_va destination_va swap layer sid drawn '
             'write_fence submitted completed faults seed target aux0 aux1 aux2 aux3').split()
HW_NAMES = ('cpu_fb_pa sspp_address pp_rd pp_wr pp_tear pp_sync pp_autorefresh irq irq2 irq_enable '
            'irq_enable2 ctl_start sspp_stride sspp_format sspp_op dsi_status dsi_irq dsi_major '
            'dsi_minor ctl_top lm_route valid').split()
TARGET_NAMES = ('present_id write_generation buffer_pa offset span_bytes copied_bytes swap policy x0 y0 x1 y1 '
                'stride row_bytes rows reason external_epoch reserved_target').split()
GEOMETRY_NAMES = ('present_id object_id src_x src_y src_w src_h dst_x dst_y dst_w dst_h clip_x0 clip_y0 clip_x1 clip_y1 '
                  'swap layer sid source_stride target_stride surface_width surface_height reserved_geometry').split()
TARGET_TYPES = {22,23,24,26,27,28}
GEOMETRY_TYPES = {25}
TYPES = dict(enumerate(('START', 'HW', 'ENQUEUE', 'GPU_REF', 'WAIT_BEGIN', 'WAIT_END',
                      'COPY_BEGIN', 'COPY_END', 'SETTLE_SKIP', 'CLEAR_BEGIN', 'CLEAR_END',
                      'END', 'CPU_SEED', 'GPU_PROGRESS', 'LEASE_ACQUIRE', 'LEASE_RELEASE', 'LEASE_READY',
                      'LEASE_INVALID', 'REUSE_BLOCKED', 'REUSE_ALLOWED', 'LEASE_WRITE_SUBMIT',
                      'TARGET_BEGIN', 'TARGET_END', 'TARGET_SKIP', 'TARGET_LAYER', 'TARGET_INVALID',
                      'TARGET_EXTERNAL_BEGIN', 'TARGET_EXTERNAL_END'), 1))
HARDWARE_TYPES = {1, 2, 12}
GPU_READY, WAIT_OK, WAIT_SKIPPED, SETTLE, UNTRACKED = 1, 2, 4, 8, 16


def pending(target, completed):
    return target != 0 and ((completed - target) & 0xffffffff) >= 0x80000000


def validate(raw):
    if len(raw) < HEADER.size or len(raw) > MAX_BYTES:
        raise ValueError('trace size outside bounded transport')
    h = dict(zip(HEADER_NAMES, HEADER.unpack_from(raw)))
    padding = h.pop('padding')
    if struct.unpack_from('<I', padding)[0] == 0x32544754:
        _, policy, logical_w, logical_h, requested = struct.unpack_from('<5I', padding)
        h['target_copy'] = dict(policy=policy, requested=requested, logical_width=logical_w, logical_height=logical_h)
    if (h['magic'], h['version'], h['header_bytes'], h['record_bytes']) != (MAGIC, 1, 256, 128):
        raise ValueError('unknown trace ABI')
    if h['buffer_bytes'] != len(raw) or h['capacity'] != (len(raw) - 256) // 128:
        raise ValueError('trace envelope/capacity mismatch')
    if h['state'] != 2:
        raise ValueError('trace was not frozen; refusing a moving timeline')
    if h['committed_records'] > min(h['reserved_records'], h['capacity']):
        raise ValueError('impossible committed count')
    order, holes = [], 0
    for i in range(min(h['reserved_records'], h['capacity'])):
        off = 256 + i * 128
        seq, begin, end, typ, flags = PREFIX.unpack_from(raw, off)
        if seq == 0:
            holes += 1
            continue
        if seq != i + 1 or typ not in TYPES or end < begin:
            raise ValueError(f'invalid committed record at slot {i}')
        order.append((begin, seq, off))
    order.sort()  # publication order on different CPUs is NOT timestamp order
    h['uncommitted_slots'] = holes
    h['transport_complete'] = (holes == 0 and len(order) == h['committed_records'] == h['reserved_records']
                               and h['dropped_records'] == 0 and h['flags'] == 0
                               and 0 < h['begin_us'] <= h['end_us'])
    return h, order


def records(raw, order):
    for _, _, off in order:
        seq, begin, end, typ, flags = PREFIX.unpack_from(raw, off)
        names, fmt = ((HW_NAMES, HW) if typ in HARDWARE_TYPES else (TARGET_NAMES, TARGET) if typ in TARGET_TYPES
                      else (GEOMETRY_NAMES, GEOMETRY) if typ in GEOMETRY_TYPES else (GPU_NAMES, GPU))
        r = dict(zip(names, fmt.unpack_from(raw, off + PREFIX.size)))
        r.update(sequence=seq, begin_us=begin, end_us=end, type=typ, event=TYPES[typ], flags=flags)
        yield r


def generation_verdict(copy, wait, mappings):
    if copy['flags'] & 32:
        return 'lease_audit_required', None
    if copy['flags'] & UNTRACKED:
        return 'untracked_source', None
    if wait is None:
        return 'wait_not_in_window', None
    if wait['target'] == 0 or wait['flags'] & WAIT_SKIPPED:
        return 'no_fence_wait_target', None
    if not (wait['flags'] & GPU_READY and wait['flags'] & WAIT_OK and copy['flags'] & GPU_READY):
        return 'wait_or_gpu_state_unknown', None
    if wait['faults'] != copy['faults'] or wait['faults'] != 0:
        return 'fault_history_requires_review', None
    if pending(wait['target'], wait['completed']):
        return 'wait_completion_not_observed', None
    target = mappings.get((copy['object_id'], wait['target'], wait['faults']))
    if target is None:
        return 'wait_target_generation_unknown', None
    if target[1] != copy['write_generation']:
        return 'different_declared_write_generation', target
    if target[0] != copy['ref_generation']:
        return 'same_declared_write_generation_new_reference', target
    return 'same_observed_generation', target


def analyze(h, events):
    mappings, conflicts = {}, set()
    refs = collections.defaultdict(list)
    hardware, progresses, gpu_events = [], [], []
    counts = collections.Counter()
    for r in events:
        counts[r['event']] += 1
        if r['type'] in HARDWARE_TYPES:
            hardware.append(r)
            continue
        if r['type'] >= 15:
            continue  # backing generations have a distinct namespace; source-lease-audit.py joins them
        gpu_events.append(r)
        if r['type'] == 14:
            progresses.append(r)
        if r['type'] == 13 or r['flags'] & 32 or not r['object_id'] or not r['flags'] & GPU_READY:
            continue
        key = (r['object_id'], r['drawn'], r['faults'])
        value = (r['ref_generation'], r['write_generation'])
        if key in mappings and mappings[key] != value:
            conflicts.add(key)
        else:
            mappings[key] = value
        if r['type'] == 4:
            refs[r['object_id']].append(r)
    for key in conflicts:
        mappings.pop(key, None)
    # All lists are ordered by observation begin time, not the reservation slot.
    hw_times = [r['begin_us'] for r in hardware]
    ref_times = {obj: [r['begin_us'] for r in rows] for obj, rows in refs.items()}
    waits, open_copies, copies = {}, {}, []
    verdicts = collections.Counter()
    unmatched_ends = 0
    for r in gpu_events:
        key = (r['object_id'], r['swap'], r['layer'])
        if r['type'] == 6:
            waits[key] = r
        elif r['type'] in (7, 10):
            # Operation ID pairs helpers/settles/clears even when swap and sid repeat.
            verdict, target = generation_verdict(r, waits.get(key), mappings) if r['type'] == 7 else ('clear_no_source', None)
            open_copies[r['target']] = (r, waits.get(key), verdict, target)
        elif r['type'] in (8, 11):
            entry = open_copies.pop(r['target'], None)
            if entry is None:
                unmatched_ends += 1
                continue
            first, wait, verdict, target = entry
            # Begin snapshot finished before copy; end marker is taken BEFORE the end snapshot.
            lo, hi = first['end_us'], r['begin_us']
            if hi < lo or first['object_id'] != r['object_id']:
                verdict = 'invalid_copy_pair'
            hw_rows = hardware[bisect.bisect_left(hw_times, lo):bisect.bisect_right(hw_times, hi)] if hi >= lo and not first['flags'] & 64 else []
            busy = [x for x in hw_rows if x['end_us'] <= hi and x['valid'] & 1 and x['dsi_status'] & 4]
            matched = [x for x in busy if x['valid'] & 2 and x['cpu_fb_pa'] != 0
                       and x['sspp_address'] == x['cpu_fb_pa']]
            obj = first['object_id']
            rs, ts = refs.get(obj, []), ref_times.get(obj, [])
            # Include a submit observation straddling the begin boundary, conservatively.
            start = max(0, bisect.bisect_left(ts, lo) - 1)
            candidates = rs[start:bisect.bisect_right(ts, hi)] if hi >= lo else []
            declared_inside = sum(x['aux0'] & 2 != 0 and x['begin_us'] >= lo and x['end_us'] <= hi for x in candidates)
            declared_boundary = sum(x['aux0'] & 2 != 0 and x['begin_us'] <= hi and x['end_us'] >= lo
                                    and not (x['begin_us'] >= lo and x['end_us'] <= hi) for x in candidates)
            verdicts[verdict] += 1
            copies.append(dict(copy_id=r['target'], swap=first['swap'], layer=first['layer'], sid=first['sid'],
                object_id=obj, settle=bool(first['flags'] & SETTLE), destination_kind='cpu_staging' if first['flags'] & 64 else 'scanout', y0=first['aux0'], y1=first['aux1'],
                begin_bound_us=lo, end_bound_us=hi, duration_us=max(0, hi-lo), verdict=verdict,
                wait_target=wait['target'] if wait else None,
                wait_ref_generation=target[0] if target else None, wait_write_generation=target[1] if target else None,
                copy_ref_generation=first['ref_generation'], copy_write_generation=first['write_generation'],
                end_snapshot_ref_generation=r['ref_generation'], end_snapshot_write_generation=r['write_generation'],
                pending_write_before_copy=bool(first['flags'] & GPU_READY and pending(first['write_fence'], first['completed'])),
                seed_begin=first['seed'], seed_end=r['seed'], declared_write_submits_inside=declared_inside,
                declared_write_submits_at_boundary=declared_boundary, dsi_mdp_busy_samples_inside=len(busy),
                programmed_address_match_busy_samples=len(matched)))
    transitions = []
    max_gap = 0
    last = None
    for r in hardware:
        if last is not None:
            max_gap = max(max_gap, r['begin_us'] - last['begin_us'])
            if last['valid'] & 1 and r['valid'] & 1 and bool(last['dsi_status'] & 4) != bool(r['dsi_status'] & 4):
                transitions.append(dict(event='MDP_BUSY_ENTER_OBSERVED' if r['dsi_status'] & 4 else 'MDP_BUSY_EXIT_OBSERVED',
                    earliest_us=last['begin_us'], latest_us=r['end_us'],
                    sample_gap_us=r['begin_us']-last['begin_us'],
                    pp_done_latched=bool(r['irq'] & 0x100), dsi_done_latched=bool(r['dsi_irq'] & 0x100)))
        last = r
    summary = dict(header=h, event_counts=dict(counts), generation_mapping_conflicts=len(conflicts),
        copy_intervals=len(copies), unpaired_copy_begins=len(open_copies), unpaired_copy_ends=unmatched_ends,
        generation_verdicts=dict(verdicts), copies_with_pending_write_snapshot=sum(x['pending_write_before_copy'] for x in copies),
        copies_with_declared_write_submit_inside=sum(x['declared_write_submits_inside'] > 0 for x in copies),
        copies_with_dsi_busy_observation=sum(x['dsi_mdp_busy_samples_inside'] > 0 for x in copies),
        copies_with_matching_programmed_address_and_busy=sum(x['programmed_address_match_busy_samples'] > 0 for x in copies),
        dsi_valid_samples=sum(bool(x['valid'] & 1) for x in hardware),
        dsi_mdp_busy_samples=sum(bool(x['valid'] & 1 and x['dsi_status'] & 4) for x in hardware),
        linux_wr_pointer_active_samples=sum(0 < (x['pp_wr'] & 0xffff) < h['height'] for x in hardware),
        pp_done_set_samples=sum(bool(x['irq'] & 0x100) for x in hardware),
        observed_dsi_busy_transitions=len(transitions), maximum_hw_sample_gap_us=max_gap,
        exact_frame_done_timestamps_available=False, actual_pixel_immutability_proven=False,
        dpu_address_translation_identity_proven=False,
        notes=[
            'Transport completeness is not completeness of all physical hardware events.',
            'Declared WRITE generations and CPU seed notices do not prove actual bytes changed; untracked aliases/stores remain possible.',
            'Source generations are joined by allocation object ID, exact wait target fence, and fault epoch; sid alone is never used.',
            'DSI busy transitions are bounded observation intervals, not exact transfer/Frame Done instants; short transfers can be missed.',
            'Matching programmed SSPP address and CPU PA requires independent address-translation confirmation before a physical alias proof.',
            'A busy sample inside a CPU copy region identifies potential overlap, not pixel corruption or a completed acceptance test.',
            'Unpaired copies at window boundaries are partial observations; any dropped/hole records invalidate full timeline claims.'
        ])
    return summary, copies, transitions


def export(raw, out, recording=None):
    h, order = validate(raw)
    events = list(records(raw, order))
    summary, copies, transitions = analyze(h, events)
    video_begin_ns = None
    if recording:
        with recording.open('rb') as stream:
            rec_header = stream.read(32)
        if len(rec_header) != 32 or rec_header[:8] != b'RWREC003':
            raise ValueError('unsupported source-surface recording header')
        video_begin_ns = struct.unpack_from('<Q', rec_header, 24)[0]
        summary['source_video_begin_ns'] = video_begin_ns
        summary['notes'].append('Recording is source IOSurface pixels, NOT a camera recording of panel tearing.')
    out.mkdir(parents=True, exist_ok=False)
    fields = ['sequence', 'event', 'begin_us', 'end_us', 'flags', 'video_seconds'] + list(dict.fromkeys(GPU_NAMES + HW_NAMES + TARGET_NAMES + GEOMETRY_NAMES))
    with (out / 'timeline.csv').open('w', newline='', encoding='utf-8') as f, \
         (out / 'buffer-states.csv').open('w', newline='', encoding='utf-8') as b:
        writer, buffers = csv.DictWriter(f, fields, extrasaction='ignore'), csv.DictWriter(b, fields, extrasaction='ignore')
        writer.writeheader(); buffers.writeheader()
        for r in events:
            if video_begin_ns is not None:
                r['video_seconds'] = (r['begin_us'] * 1000 - video_begin_ns) / 1e9
            writer.writerow(r)
            if r['type'] not in HARDWARE_TYPES and r.get('object_id', 0):
                buffers.writerow(r)
    for name, rows in (('copy-intervals.csv', copies), ('dsi-busy-intervals.csv', transitions)):
        with (out / name).open('w', newline='', encoding='utf-8') as f:
            if rows:
                writer = csv.DictWriter(f, list(rows[0]))
                writer.writeheader(); writer.writerows(rows)
    (out / 'summary.json').write_text(json.dumps(summary, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    return summary


# Synthetic transport fixtures, never presented as real phone measurements.
def fixture(events, dropped=0, hole=False, flags=0):
    cap = max(1, len(events))
    raw = bytearray(256 + cap * 128)
    HEADER.pack_into(raw, 0, MAGIC, 1, 256, 128, cap, len(events) + dropped, len(events) - int(hole), dropped,
                     1, 10000, 0x9d400000, 2, flags, 1080, 2340, 4320, 1000, len(raw), bytes(152))
    for i, (typ, begin, end, data, event_flags) in enumerate(events):
        if hole and i == 0:
            continue
        off = 256 + 128 * i
        PREFIX.pack_into(raw, off, i + 1, begin, end, typ, event_flags)
        fmt, names = ((HW, HW_NAMES) if typ in HARDWARE_TYPES else (TARGET, TARGET_NAMES) if typ in TARGET_TYPES
                      else (GEOMETRY, GEOMETRY_NAMES) if typ in GEOMETRY_TYPES else (GPU, GPU_NAMES))
        fmt.pack_into(raw, off + 32, *(data.get(k, 0) for k in names))
    return raw


def decoded(raw):
    h, order = validate(raw)
    return analyze(h, list(records(raw, order)))


class Tests(unittest.TestCase):
    def test_layout(self):
        self.assertEqual((HEADER.size, GPU.size, HW.size), (256, 96, 96))

    def test_target_transport(self):
        raw = fixture([(22,10,11,dict(present_id=9,buffer_pa=4096,x0=2,x1=4,stride=32),0),
                       (25,12,13,dict(present_id=9,src_x=-2,dst_y=-3,surface_width=100,surface_height=200),2)])
        struct.pack_into('<5I',raw,104,0x32544754,2,1125,2436,2)
        h, order = validate(raw)
        rs = list(records(raw,order))
        self.assertEqual(h['target_copy']['logical_height'],2436)
        self.assertEqual(rs[0]['buffer_pa'],4096)
        self.assertEqual(rs[1]['src_x'],-2)
        self.assertEqual(rs[1]['surface_height'],200)

    def test_staging_not_scanout(self):
        cpu = dict(object_id=1,sid=2,target=1,swap=8,aux0=0,aux1=780)
        hw = dict(valid=3,dsi_status=4,cpu_fb_pa=0x9d400000,sspp_address=0x9d400000)
        summary, copies, _ = decoded(fixture([(7,10,11,cpu,64),(2,12,13,hw,0),(8,20,21,cpu,64)]))
        self.assertEqual(copies[0]['destination_kind'],'cpu_staging')
        self.assertEqual(summary['copies_with_dsi_busy_observation'],0)

    def test_fence_wrap(self):
        self.assertFalse(pending(0xfffffffe, 1))
        self.assertTrue(pending(1, 0xfffffffe))

    def test_invalid_envelope(self):
        raw = fixture([])
        raw[0] = 0
        with self.assertRaises(ValueError): validate(raw)
        with self.assertRaises(ValueError): validate(b'')

    def test_hole(self):
        h, _ = validate(fixture([(14, 10, 11, {}, 0)], hole=True))
        self.assertFalse(h['transport_complete'])
        self.assertEqual(h['uncommitted_slots'], 1)

    def test_dropped(self):
        h, _ = validate(fixture([(14, 10, 11, {}, 0)], dropped=3, flags=1))
        self.assertFalse(h['transport_complete'])

    def test_early(self):
        h, _ = validate(fixture([], flags=2))
        self.assertFalse(h['transport_complete'])

    def test_timestamp_sort(self):
        raw = fixture([(14, 20, 21, {}, 0), (14, 10, 11, {}, 0)])
        _, order = validate(raw)
        self.assertEqual([r['sequence'] for r in records(raw, order)], [2, 1])

    def test_recycled_sid(self):
        copy = dict(flags=GPU_READY, object_id=2, faults=0, ref_generation=2, write_generation=2)
        wait = dict(flags=GPU_READY | WAIT_OK, target=7, completed=7, faults=0)
        verdict, _ = generation_verdict(copy, wait, {(1, 7, 0): (2, 2)})
        self.assertEqual(verdict, 'wait_target_generation_unknown')

    def test_generation_change(self):
        copy = dict(flags=GPU_READY, object_id=1, faults=0, ref_generation=3, write_generation=2)
        wait = dict(flags=GPU_READY | WAIT_OK, target=7, completed=7, faults=0)
        self.assertEqual(generation_verdict(copy, wait, {(1, 7, 0): (1, 1)})[0], 'different_declared_write_generation')
        self.assertEqual(generation_verdict(copy, wait, {(1, 7, 0): (2, 2)})[0], 'same_declared_write_generation_new_reference')

    def test_skipped_wait(self):
        copy = dict(flags=GPU_READY)
        wait = dict(flags=WAIT_SKIPPED, target=0)
        self.assertEqual(generation_verdict(copy, wait, {})[0], 'no_fence_wait_target')

    def test_sticky_irq(self):
        hw = dict(irq=0x100, valid=1, dsi_status=0, pp_wr=0)
        summary, _, transitions = decoded(fixture([(2, t, t+1, hw, 0) for t in (10, 20, 30)]))
        self.assertEqual(summary['pp_done_set_samples'], 3)
        self.assertEqual(transitions, [])
        self.assertFalse(summary['exact_frame_done_timestamps_available'])

    def test_potential_overlap(self):
        cpu = dict(object_id=1, sid=2, target=1, swap=8, aux0=0, aux1=780)
        hw = dict(valid=3, dsi_status=4, cpu_fb_pa=0x9d400000, sspp_address=0x9d400000)
        summary, copies, _ = decoded(fixture([(7, 10, 11, cpu, 0), (2, 12, 13, hw, 0), (8, 20, 21, cpu, 0)]))
        self.assertEqual(copies[0]['programmed_address_match_busy_samples'], 1)
        self.assertFalse(summary['dpu_address_translation_identity_proven'])
        self.assertFalse(summary['actual_pixel_immutability_proven'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace', nargs='?', type=Path)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--recording', type=Path)
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        return 0 if unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful() else 1
    if not args.trace or not args.out:
        parser.error('provide TRACE and --out NEW_DIRECTORY')
    if args.trace.stat().st_size > MAX_BYTES:
        parser.error('trace exceeds bounded transport size')
    try:
        summary = export(args.trace.read_bytes(), args.out, args.recording)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps({k: v for k, v in summary.items() if k not in ('header', 'notes')}, indent=2))
    print('transport_complete:', summary['header']['transport_complete'])
    print('No automatic acceptance verdict. See summary.json limitations and full timeline.csv.')
    return 0 if summary['header']['transport_complete'] and summary['copy_intervals'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
