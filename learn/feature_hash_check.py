# feature_hash_check.py (55将棋用, 2026-12-08 v2)
# 実験13用: 「同一局面 = 同一の学習入力」の前提確認 (C-mean の前提)。
# 学習レコードから局面キー (SFEN 先頭3トークン) の重複グループを抽出し、
# グループ内の全 SFEN 表記 (手数表記が違うものを含む) について
# State.from_sfen(p).feature() のハッシュが一致するかを確認する。
# あわせて gamelibs の hash_key() の一致も見る。
# learn/ で実行すること (game.py と gamelibs が必要)。
#
# 使い方:
#   python3 feature_hash_check.py 'data_C/selfplay_*.json' [--max-groups 200]
import argparse
import glob
import hashlib
import json
import sys

import numpy as np

sys.path.insert(0, ".")
from game import State  # noqa: E402


ORDER = "RBGSPrbgsp"


def position_key(sfen):
    toks = sfen.split()
    if len(toks) < 3:
        return sfen
    board, turn, hands = toks[0], toks[1], toks[2]
    if hands != "-":
        items = []
        num = ""
        for ch in hands:
            if ch.isdigit():
                num += ch
            else:
                items.append((int(num) if num else 1, ch))
                num = ""
        merged = {}
        for c, p in items:
            merged[p] = merged.get(p, 0) + c
        items = sorted(merged.items(),
                       key=lambda kv: ORDER.index(kv[0]) if kv[0] in ORDER else 99)
        hands = "".join((str(c) if c > 1 else "") + p for p, c in items)
    return f"{board} {turn} {hands}"


def load_records(patterns):
    recs = []
    for pat in patterns:
        for path in sorted(glob.glob(pat)):
            with open(path) as f:
                head = f.read(1)
                f.seek(0)
                if head == "[":
                    recs.extend(json.load(f))
                else:
                    recs.extend(json.loads(l) for l in f if l.strip())
    return recs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("patterns", nargs="+")
    ap.add_argument("--max-groups", type=int, default=200)
    args = ap.parse_args()

    print("feature_hash_check.py 2026-12-08 v2")
    recs = load_records(args.patterns)
    groups = {}
    for r in recs:
        key = position_key(r["p"])
        groups.setdefault(key, set()).add(r["p"])
    multi = {k: v for k, v in groups.items() if len(v) >= 2}
    print(f"records {len(recs):,}  position keys {len(groups):,}  "
          f"keys with >=2 SFEN variants: {len(multi):,}")

    checked = 0
    feat_ok = 0
    hash_ok = 0
    bad = []
    for key, variants in list(multi.items())[:args.max_groups]:
        hashes = set()
        keys = set()
        for sfen in variants:
            st = State.from_sfen(sfen)
            feat = np.array(st.feature())
            hashes.add(hashlib.md5(feat.tobytes()).hexdigest())
            try:
                keys.add(st.hash_key())
            except Exception:
                keys.add(None)
        checked += 1
        if len(hashes) == 1:
            feat_ok += 1
        else:
            bad.append(key)
        if len(keys) == 1:
            hash_ok += 1
    print(f"checked groups: {checked}  feature identical: {feat_ok}  "
          f"hash_key identical: {hash_ok}")
    if bad:
        print(f"feature mismatch keys (first 5): {bad[:5]}")
        sys.exit(1)
    print("OK: 同一局面キーの全表記で特徴量が一致しました")


if __name__ == "__main__":
    main()
