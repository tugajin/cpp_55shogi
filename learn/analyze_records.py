#!/usr/bin/env python3
# 自己対局記録の比較集計 (2026-12-31)
# 使い方: python3 analyze_records.py <label> <file...> -- <label2> <file...>
# 例: python3 analyze_records.py ubfm data/selfplay_20261230-23*.json -- descent data/selfplay_20261231-00*.json
import json, sys
from collections import Counter

def analyze(label, files):
    total = 0
    uniq = set()
    undecided = 0
    uniq_undecided = set()
    proof = Counter()
    depths = []
    for path in files:
        try:
            recs = json.load(open(path))
        except Exception as e:
            print(f"skip {path}: {e}")
            continue
        for r in recs:
            total += 1
            p = r.get("p", "")
            # 局面キー: SFEN先頭3フィールド (手数無視)
            key = " ".join(p.split()[:3])
            uniq.add(key)
            s = r.get("s", 0.0)
            if abs(s) < 0.8999:
                undecided += 1
                uniq_undecided.add(key)
            proof[r.get("st", -99)] += 1
            if "d" in r:
                depths.append(r["d"])
    print(f"[{label}] files={len(files)} records={total} unique={len(uniq)}")
    if total:
        print(f"  undecided(|s|<0.8999): {undecided} ({undecided/total:.1%}) unique_undecided={len(uniq_undecided)}")
        print(f"  proof st: win(1)={proof[1]} ({proof[1]/total:.1%}) lose(2)={proof[2]} ({proof[2]/total:.1%}) "
              f"draw(0)={proof[0]} unresolved(-1)={proof[-1]} ({proof[-1]/total:.1%}) other={total-proof[1]-proof[2]-proof[0]-proof[-1]}")
    if depths:
        depths.sort()
        print(f"  depth: mean={sum(depths)/len(depths):.2f} median={depths[len(depths)//2]} max={depths[-1]}")
    return total, len(uniq_undecided)

def main():
    args = sys.argv[1:]
    groups = [[]]
    for a in args:
        if a == "--":
            groups.append([])
        else:
            groups[-1].append(a)
    for g in groups:
        if len(g) >= 2:
            analyze(g[0], g[1:])

if __name__ == "__main__":
    main()
