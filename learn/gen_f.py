#!/usr/bin/env python3
"""gen_f.py 2026-12-08 v1

Experiment 13 (revised) -- F arm generation driver (local or pod).

Runs conventional selfplay (poolC vs poolC, po50) in batches of 200 games.
After each batch it counts records in the NEW selfplay files created since
this driver started, and stops when the filtered count (|s| < 0.8999)
reaches the target (default 1,000,000). The actual total leaves of all
batches (including the overshoot of the final batch) become the budget B
for the C arm.

All binary output is streamed to the terminal and to f_gen.log.
At the end, manifest_F.txt is written (settings, totals, sha256 of files).

Usage (in learn/, venv active, model/best_single.onnx = poolC):
    python3 -u gen_f.py [target_filtered]
"""
import glob
import hashlib
import json
import re
import subprocess
import sys
import time

VERSION = "gen_f.py 2026-12-08 v1"
BATCH_GAMES = 200
PO = 50
MAX_ABS_S = 0.8999
LOG_PATH = "f_gen.log"
MANIFEST_PATH = "manifest_F.txt"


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


def main():
    target = int(sys.argv[1]) if len(sys.argv) > 1 else 1_000_000
    print(VERSION)
    print(f"target filtered records: {target}")
    started = time.time()
    pre_existing = set(glob.glob("data/selfplay_*.json"))
    print(f"pre-existing selfplay files (excluded): {len(pre_existing)}")

    total_leaves = 0
    total_searches = 0
    params_line = None
    batches = 0
    log = open(LOG_PATH, "a", buffering=1)
    log.write(f"\n===== {VERSION} start {time.strftime('%F %T')} =====\n")

    while True:
        batches += 1
        print(f"--- F batch {batches}: {BATCH_GAMES} games, po{PO} ---")
        proc = subprocess.Popen(
            ["./cpp_55shogi", str(BATCH_GAMES), str(PO)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in proc.stdout:
            sys.stdout.write(line)
            log.write(line)
            if params_line is None and line.startswith("PARAMS"):
                params_line = line.strip()
            m = re.search(r"SEARCH_STATS .*searches=(\d+) leaves=(\d+)", line)
            if m:
                total_searches += int(m.group(1))
                total_leaves += int(m.group(2))
        proc.wait()
        if proc.returncode != 0:
            print(f"ERROR: cpp_55shogi exited with {proc.returncode}")
            log.close()
            return 1

        new_files = sorted(set(glob.glob("data/selfplay_*.json")) - pre_existing)
        total, filtered = count_records(new_files)
        elapsed_h = (time.time() - started) / 3600.0
        msg = (f"[batch {batches}] files={len(new_files)} records={total} "
               f"filtered={filtered} leaves={total_leaves} "
               f"elapsed={elapsed_h:.2f}h leaves/h={total_leaves / max(elapsed_h, 1e-9):,.0f}")
        print(msg)
        log.write(msg + "\n")
        if filtered >= target:
            break

    elapsed_h = (time.time() - started) / 3600.0
    new_files = sorted(set(glob.glob("data/selfplay_*.json")) - pre_existing)
    total, filtered = count_records(new_files)
    lines = [
        f"manifest F -- {VERSION}",
        f"finished: {time.strftime('%F %T')}",
        f"params: {params_line}",
        f"batches: {batches} (requested games = {batches * BATCH_GAMES}, "
        f"actual games may exceed by up to 11 per batch)",
        f"total_searches: {total_searches}",
        f"total_leaves_B: {total_leaves}",
        f"records_raw: {total}",
        f"records_filtered_abs_s_lt_{MAX_ABS_S}: {filtered}",
        f"elapsed_hours: {elapsed_h:.2f}",
        "files (sha256):",
    ]
    for p in new_files:
        lines.append(f"  {sha256_of(p)}  {p}")
    text = "\n".join(lines) + "\n"
    with open(MANIFEST_PATH, "w") as f:
        f.write(text)
    print(text)
    print(f"wrote {MANIFEST_PATH}")
    log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
