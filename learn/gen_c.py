#!/usr/bin/env python3
"""gen_c.py 2026-12-10 v2

C-style generation driver (anchor trees via dump mode), generalized for
Experiment 14: an optional expansion cutoff is passed through to the
engine, output files are namespaced by a tag so arms do not overwrite
each other, and the anchor list can be skipped ahead (anchors already
used by an earlier run).

Grows po200 trees from contested anchors in batches of 250, converts
each batch with dump_to_records.py, and stops when the cumulative
leaves reach the budget. Stopping is at batch granularity; the actual
total leaves are reported in manifest_<tag>.txt together with record
counts and sha256 of all produced files.

Usage (in learn/, venv active, model/best_single.onnx = teacher):
    python3 -u gen_c.py <budget_leaves> [cutoff=0] [tag=C] [skip=0]

Experiment 14 arms (same anchors, same budget, skip past Exp13's 6500):
    python3 -u gen_c.py 1227856 0   cut0 6500
    python3 -u gen_c.py 1227856 0.7 cut1 6500
"""
import glob
import hashlib
import json
import re
import subprocess
import sys
import time

VERSION = "gen_c.py 2026-12-10 v2"
BATCH_ANCHORS = 250
PO = 200
MAX_ABS_S = 0.8999
ANCHORS_PATH = "anchors_out/anchors_all.txt"


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def count_records(paths):
    total = 0
    filtered = 0
    for p in paths:
        with open(p) as f:
            recs = json.load(f)
        total += len(recs)
        filtered += sum(1 for r in recs if abs(r["s"]) < MAX_ABS_S)
    return total, filtered


def run_streamed(cmd, log):
    """Run cmd, streaming stdout to terminal and log; return (rc, lines)."""
    lines = []
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    for line in proc.stdout:
        sys.stdout.write(line)
        log.write(line)
        lines.append(line)
    proc.wait()
    return proc.returncode, lines


def main():
    if len(sys.argv) < 2:
        print("usage: gen_c.py <budget_leaves> [cutoff=0] [tag=C] [skip=0]")
        return 1
    budget = int(sys.argv[1])
    cutoff = sys.argv[2] if len(sys.argv) > 2 else "0"
    tag = sys.argv[3] if len(sys.argv) > 3 else "C"
    skip = int(sys.argv[4]) if len(sys.argv) > 4 else 0
    log_path = f"{tag}_gen.log"
    manifest_path = f"manifest_{tag}.txt"
    print(VERSION)
    print(f"budget leaves: {budget}  cutoff: {cutoff}  tag: {tag}  skip: {skip}")
    with open(ANCHORS_PATH) as f:
        anchors = [ln.rstrip("\n") for ln in f if ln.strip()]
    anchors = anchors[skip:]
    print(f"anchors available (after skip): {len(anchors)}")
    started = time.time()

    total_leaves = 0
    total_searches = 0
    params_line = None
    batches = 0
    used = 0
    log = open(log_path, "a", buffering=1)
    log.write(f"\n===== {VERSION} start {time.strftime('%F %T')} "
              f"B={budget} cutoff={cutoff} tag={tag} skip={skip} =====\n")

    while total_leaves < budget and used < len(anchors):
        batches += 1
        chunk = anchors[used:used + BATCH_ANCHORS]
        used += len(chunk)
        batch_sfen = f"anchors_{tag}_batch{batches:03d}.txt"
        with open(batch_sfen, "w") as f:
            f.write("\n".join(chunk) + "\n")
        dump_path = f"dump_{tag}_batch{batches:03d}.txt"
        print(f"--- {tag} batch {batches}: anchors {skip + used - len(chunk) + 1}..{skip + used} ---")
        rc, lines = run_streamed(
            ["./cpp_55shogi", "dump", batch_sfen, str(PO), dump_path, cutoff], log)
        if rc != 0:
            print(f"ERROR: dump exited with {rc}")
            log.close()
            return 1
        for line in lines:
            if params_line is None and "DUMP_PARAMS" in line:
                params_line = line.strip()
            m = re.search(r"SEARCH_STATS .*searches=(\d+) leaves=(\d+)", line)
            if m:
                total_searches += int(m.group(1))
                total_leaves += int(m.group(2))
        out_json = f"records_{tag}_batch{batches:03d}.json"
        rc, _ = run_streamed(
            ["python3", "dump_to_records.py", dump_path, "--out", out_json], log)
        if rc != 0:
            print(f"ERROR: dump_to_records exited with {rc}")
            log.close()
            return 1
        rec_files = sorted(glob.glob(f"records_{tag}_batch*.json"))
        total, filtered = count_records(rec_files)
        elapsed_h = (time.time() - started) / 3600.0
        msg = (f"[batch {batches}] anchors_used={used} records={total} "
               f"filtered={filtered} leaves={total_leaves} / B={budget} "
               f"elapsed={elapsed_h:.2f}h leaves/h={total_leaves / max(elapsed_h, 1e-9):,.0f}")
        print(msg)
        log.write(msg + "\n")

    elapsed_h = (time.time() - started) / 3600.0
    rec_files = sorted(glob.glob(f"records_{tag}_batch*.json"))
    dump_files = sorted(glob.glob(f"dump_{tag}_batch*.txt"))
    total, filtered = count_records(rec_files)
    lines = [
        f"manifest {tag} -- {VERSION}",
        f"finished: {time.strftime('%F %T')}",
        f"params: {params_line}",
        f"budget_leaves: {budget}",
        f"expansion_cutoff: {cutoff}",
        f"anchors_skip: {skip}",
        f"batches: {batches}",
        f"anchors_used: {used}",
        f"total_searches: {total_searches}",
        f"total_leaves_actual: {total_leaves}",
        f"records_raw: {total}",
        f"records_filtered_abs_s_lt_{MAX_ABS_S}: {filtered}",
        f"elapsed_hours: {elapsed_h:.2f}",
        "files (sha256):",
    ]
    for p in dump_files + rec_files:
        lines.append(f"  {sha256_of(p)}  {p}")
    text = "\n".join(lines) + "\n"
    with open(manifest_path, "w") as f:
        f.write(text)
    print(text)
    print(f"wrote {manifest_path}")
    log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
