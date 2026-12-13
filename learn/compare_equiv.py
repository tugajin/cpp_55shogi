# compare_equiv.py (55将棋用, 2026-12-08 v1)
# 実験13用: dump 変換レコードと自己対局レコードの等価性チェック。
# 平手開始・初手の木 (root の ply = 0 で dump と条件が一致する) を
# 自己対局ファイルから切り出し、dump 変換結果と比較する。
#
# 比較の単位は (局面キー, 深さ)。局面キーは SFEN 先頭3トークンを
# 持ち駒正規化したもの (extract_anchors.py v3 と同一実装)。
# 構造的等価性: キー+深さの多重集合の一致率と出現回数。
# 値の等価性: 対応付けできたレコード同士の Δs を、証明ノード
# (st = 1, 2) とそれ以外に分けて集計する。初手比較では証明値の
# ply オフセット補正はゼロになるはず。
#
# 使い方:
#   python3 compare_equiv.py --dump-records records_hirate_dump.json \
#       --selfplay 'data/selfplay_*.json' [--json equiv.json]
import argparse
import glob
import json
import math
import sys
from collections import Counter, defaultdict

ORDER = "RBGSPrbgsp"
HIRATE_KEY = "rbsgk/4p/5/P4/KGSBR b -"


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


def load_array(path):
    with open(path) as f:
        head = f.read(1)
        f.seek(0)
        if head == "[":
            return json.load(f)
        return [json.loads(l) for l in f if l.strip()]


def find_hirate_segment(recs):
    for i, r in enumerate(recs):
        if r.get("d") == 0 and position_key(r["p"]) == HIRATE_KEY:
            seg = [r]
            for r2 in recs[i + 1:]:
                if r2.get("d") == 0:
                    break
                seg.append(r2)
            return seg
    return None


def corr(xs, ys):
    n = len(xs)
    if n < 2:
        return float("nan")
    mx = sum(xs) / n
    my = sum(ys) / n
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    return cov / math.sqrt(vx * vy) if vx and vy else float("nan")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dump-records", required=True)
    ap.add_argument("--selfplay", required=True, help="自己対局ファイルの glob")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    print("compare_equiv.py 2026-12-08 v1")
    dump_recs = load_array(args.dump_records)
    seg = None
    for path in sorted(glob.glob(args.selfplay)):
        seg = find_hirate_segment(load_array(path))
        if seg is not None:
            print(f"selfplay segment found in {path}: {len(seg)} records")
            break
    if seg is None:
        print("平手初手の木が自己対局ファイルに見つかりませんでした")
        sys.exit(1)

    def keyed(recs):
        m = defaultdict(list)
        for r in recs:
            m[(position_key(r["p"]), r.get("d"))].append(r)
        return m

    dm = keyed(dump_recs)
    sm = keyed(seg)
    dcount = Counter({k: len(v) for k, v in dm.items()})
    scount = Counter({k: len(v) for k, v in sm.items()})
    inter = sum((dcount & scount).values())
    union = sum((dcount | scount).values())
    print(f"dump records {len(dump_recs)}  selfplay records {len(seg)}  "
          f"multiset agreement {inter}/{union} = {inter / union * 100:.1f}%")

    pairs = []
    for k in dm.keys() & sm.keys():
        for a, b in zip(dm[k], sm[k]):
            pairs.append((a, b))
    print(f"paired records: {len(pairs)}")
    result = {"dump_records": len(dump_recs), "selfplay_records": len(seg),
              "agreement_rate": inter / union if union else 0,
              "paired": len(pairs)}
    for label, pred in (("proof (st=1,2)", lambda st: st in (1, 2)),
                        ("other", lambda st: st not in (1, 2))):
        sub = [(a, b) for a, b in pairs if pred(a.get("st"))]
        if not sub:
            continue
        ds = [abs(a["s"] - b["s"]) for a, b in sub]
        c = corr([a["s"] for a, b in sub], [b["s"] for a, b in sub])
        print(f"{label}: n={len(sub)}  mean|Δs| {sum(ds) / len(ds):.5f}  "
              f"max|Δs| {max(ds):.5f}  corr {c:.4f}")
        result[label] = {"n": len(sub), "mean_abs_ds": sum(ds) / len(ds),
                         "max_abs_ds": max(ds), "corr": c}
    # 深さ別の不一致
    depths = sorted({k[1] for k in dcount.keys() | scount.keys()})
    print("depth: dump/selfplay counts")
    for d in depths:
        dn = sum(v for (k, dd), v in dcount.items() if dd == d)
        sn = sum(v for (k, dd), v in scount.items() if dd == d)
        print(f"  d={d}: {dn} / {sn}")
    if args.json:
        with open(args.json, "w") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
        print(f"wrote {args.json}")


if __name__ == "__main__":
    main()
