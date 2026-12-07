#!/usr/bin/env python3
"""Summarize opt-in fbdiag logs, without treating sticky IRQs as event counts.

Usage: python -I tools/fajita-display-diag.py logs/NAME-run.log
       python -I tools/fajita-display-diag.py --self-test
The log may be truncated/decimated. No result here proves a displayed frame completed.
"""
import argparse
import collections
import pathlib
import re
import unittest


def fields(line):
    return dict(re.findall(r"\b([a-z_][a-z_0-9]*)=([^\s;]+)", line))


def number(value):
    return int(value, 16 if value.lower().startswith("0x") else 10)


def pending(wanted, completed):
    # The kernel's signed 32-bit fence comparison, including wrap.
    return wanted != 0 and ((completed - wanted) & 0xffffffff) >= 0x80000000


def surface_state(value):
    drawn, submitted, completed, faults, ready = map(int, value.split(","))
    return dict(drawn=drawn, submitted=submitted, completed=completed,
                faults=faults, ready=bool(ready))


def analyze(lines):
    result = dict(config={}, pp={}, frames=0, surfaces=0, submit_refs=0,
                  pending=0, reference_changed=0, faults=0, unknown=0,
                  timeout_frames=0, malformed=0, begin=False, end=False,
                  cpu_us=[], totals=None)
    pp = collections.defaultdict(list)
    for line in lines:
        if "fbdiag: " not in line:
            continue
        text = line.split("fbdiag: ", 1)[1]
        kind = text.split()[0]
        f = fields(text)
        try:
            if kind == "begin":
                result["begin"] = True
            elif kind == "end":
                result["end"] = True
                result["totals"] = {k: number(f[k]) for k in
                                    ("frames", "timeout_layers", "changed_layers", "pending_layers")}
            elif kind == "config":
                result["config"][number(f["pp"])] = dict(
                    tear=number(f["tear"]), counter=number(f["counter"]),
                    ext_te=number(f["ext_te"]), autorefresh=number(f["autorefresh"]))
            elif kind == "frame":
                result["frames"] += 1
                result["timeout_frames"] += number(f["timeout_mask"]) != 0
                cost = number(f["cpu_done"]) - number(f["copy_t"])
                if cost >= 0:
                    result["cpu_us"].append(cost)
            elif kind == "surface":
                result["surfaces"] += 1
                w, a, b = (surface_state(f[k]) for k in ("wait", "copy", "end"))
                result["unknown"] += not a["ready"]
                result["pending"] += a["ready"] and pending(a["drawn"], a["completed"])
                result["reference_changed"] += len({number(f["queued"]), w["drawn"], a["drawn"], b["drawn"]}) > 1
                result["faults"] += any(s["faults"] for s in (w, a, b))
            elif kind == "submit":
                result["submit_refs"] += 1
            elif kind == "pp":
                pp[number(f["pp"])].append(tuple(number(f[k]) for k in
                                                 ("rd_frame", "rd_line", "wr_line", "done_latched", "rd_latched")))
        except (KeyError, ValueError):
            result["malformed"] += 1
    for index, samples in pp.items():
        result["pp"][index] = dict(samples=len(samples),
            frame_first=samples[0][0], frame_last=samples[-1][0],
            observed_frame_changes=sum(a[0] != b[0] for a, b in zip(samples, samples[1:])),
            rd_min=min(s[1] for s in samples), rd_max=max(s[1] for s in samples),
            wr_min=min(s[2] for s in samples), wr_max=max(s[2] for s in samples),
            done_set_samples=sum(s[3] != 0 for s in samples),
            rd_set_samples=sum(s[4] != 0 for s in samples))
    return result


def report(r):
    print("Diagnostic records only; NOT a pass/fail acceptance test.")
    print(f"Window markers: begin={r['begin']} end={r['end']}; malformed={r['malformed']}")
    if not r["begin"] or not r["end"]:
        print("WARNING: incomplete window or truncated log; absence of evidence is not success.")
    print(f"Printed frames={r['frames']} surface snapshots={r['surfaces']} submit references={r['submit_refs']}")
    print(f"Printed samples: pending at copy={r['pending']}; changed reference fence={r['reference_changed']}; "
          f"fault-history samples={r['faults']}; GPU unknown={r['unknown']}; timeout frames={r['timeout_frames']}")
    print("A changed fence may be a GPU READ reference, not a write. Fault history invalidates a simple completed-fence inference.")
    if r["totals"] is not None:
        print("Kernel window totals (layers, except frames):", r["totals"])
    if r["cpu_us"]:
        costs = sorted(r["cpu_us"])
        print(f"Printed CPU-copy duration: median={costs[len(costs)//2]} us max={costs[-1]} us (decimated sample)")
    for pp, config in sorted(r["config"].items()):
        print(f"PP{pp} configuration: {config}; external-TE enabled is NOT proof of incoming TE edges.")
    for pp, values in sorted(r["pp"].items()):
        print(f"PP{pp} observations: {values}")
    print("IRQ set samples are NOT event counts; RD frame counter is NOT panel frame-done. No active PP is assumed.")
    if r["frames"] == 0:
        print("No diagnostic frames: check boot args, SoC gate, window, and log retention.")


class Tests(unittest.TestCase):
    def test_fence(self):
        self.assertTrue(pending(11, 10))
        self.assertFalse(pending(11, 11))
        self.assertFalse(pending(0, 10))

    def test_wrap(self):
        self.assertFalse(pending(0xfffffffe, 1))
        self.assertTrue(pending(1, 0xfffffffe))

    def test_unknown(self):
        r = analyze(["fbdiag: surface queued=7 wait=7,7,0,0,0 copy=7,7,0,0,0 end=7,7,0,0,0"])
        self.assertEqual(r["unknown"], 1)
        self.assertEqual(r["pending"], 0)

    def test_changed(self):
        r = analyze(["fbdiag: surface queued=3 wait=3,4,3,0,1 copy=4,4,3,0,1 end=5,5,4,0,1"])
        self.assertEqual((r["reference_changed"], r["pending"]), (1, 1))

    def test_fault(self):
        r = analyze(["fbdiag: surface queued=3 wait=3,4,3,0,1 copy=4,4,4,1,1 end=4,4,4,1,1"])
        self.assertEqual(r["faults"], 1)

    def test_sticky(self):
        line = "fbdiag: pp pp=3 rd_frame=42 rd_line=2340 wr_line=0 done_latched=1 rd_latched=1"
        r = analyze([line] * 100)["pp"][3]
        self.assertEqual(r["done_set_samples"], 100)
        self.assertEqual(r["observed_frame_changes"], 0)
        self.assertNotIn("done_events", r)

    def test_truncated(self):
        r = analyze(["fbdiag: surface queued=", "ordinary log"])
        self.assertEqual(r["malformed"], 1)
        self.assertFalse(r["end"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", nargs="?", type=pathlib.Path)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Tests)
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
    if args.log is None:
        parser.error("provide a log or --self-test")
    with args.log.open(encoding="utf-8", errors="replace") as stream:
        result = analyze(stream)
    report(result)
    return 0 if result["frames"] and not result["malformed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
