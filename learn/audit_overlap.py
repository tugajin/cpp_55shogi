# audit_overlap.py (55将棋用, 2026-12-08 v2)
# 実験13用: Fairy 監査セット (15,000局面) と学習データの局面重複を条件別に測る。
# 監査の独立性の確認用。重複は exact SFEN と局面キー (先頭3トークン) の
# 両方で数える (手数表記の違いで同一局面を取りこぼさないため)。
#
# 使い方:
#   python3 audit_overlap.py --audit fairy_labels_v2.jsonl \
#       --data C='data_C/selfplay_*.json' --data D='data_D/*.json'
import argparse
import glob
import json
import sys


ORDER = "RBGSPrbgsp"


def key_of(sfen):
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



def load_audit(path):
    exact = set()
    keys = set()
    with open(path) as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            s = r["sfen"]
            exact.add(s)
            keys.add(key_of(s))
    return exact, keys


def load_data(pattern):
    exact = set()
    keys = set()
    n = 0
    for path in sorted(glob.glob(pattern)):
        with open(path) as f:
            head = f.read(1)
            f.seek(0)
            if head == "[":
                recs = json.load(f)
            else:
                recs = [json.loads(l) for l in f if l.strip()]
        for r in recs:
            n += 1
            exact.add(r["p"])
            keys.add(key_of(r["p"]))
    return n, exact, keys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audit", required=True)
    ap.add_argument("--data", action="append", default=[],
                    help="名前=glob (複数可)")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    print("audit_overlap.py 2026-12-08 v2")
    a_exact, a_keys = load_audit(args.audit)
    print(f"audit: exact {len(a_exact):,}  keys {len(a_keys):,}")
    out = {"audit_exact": len(a_exact), "audit_keys": len(a_keys), "data": {}}
    for spec in args.data:
        name, pat = spec.split("=", 1)
        n, d_exact, d_keys = load_data(pat)
        ov_e = len(a_exact & d_exact)
        ov_k = len(a_keys & d_keys)
        print(f"{name}: records {n:,}  unique exact {len(d_exact):,}  keys {len(d_keys):,}  "
              f"overlap exact {ov_e:,} ({ov_e / len(a_exact) * 100:.2f}% of audit)  "
              f"overlap key {ov_k:,} ({ov_k / len(a_keys) * 100:.2f}%)")
        out["data"][name] = {"records": n, "unique_exact": len(d_exact),
                             "unique_keys": len(d_keys),
                             "overlap_exact": ov_e, "overlap_key": ov_k}
    if args.json:
        with open(args.json, "w") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print(f"wrote {args.json}")


if __name__ == "__main__":
    main()
