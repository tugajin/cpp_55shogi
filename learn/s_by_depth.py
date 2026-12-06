# 深さ別の s 分布を出すスクリプト (55将棋用, 2026-12-04 v1)
# 木学習の「全深さが対局で大敗したのは決着局面が多かったからか」を
# 切り分けるための測定専用スクリプト。学習は行わない。
#
# レコードを深さ d ごとに集計し、|s| の帯域別シェアを出す。
# 帯域の区切りはエンジンの値の作りに合わせている:
#   - ネットの生評価はノード生成時に ±0.8999 にクランプされる
#     → |s| > 0.8999 のレコードは証明 (詰み/詰まされ) 由来の
#       バックアップ値とみなせる
#   - |s| >= 0.99 はそのうち序盤手数で証明がついたもの (決着局面)
#
# 使い方:
#   python3 s_by_depth.py 'data_tree7/selfplay_*.json'
#   python3 s_by_depth.py 'data_tree7/selfplay_*.json' \
#                         'data_tree7_po30/selfplay_*.json' \
#                         'data_acc2/selfplay_*.json'
# 引数の glob は全部まとめて 1 つの集計にする (生成元別には分けない)。
import argparse
import glob
import json
from collections import Counter

PROOF_LIMIT = 0.8999   # 生評価のクランプ上限。これを超えたら証明由来
DECIDED = 0.99         # 決着局面の目安
CLOSE = 0.1            # 接戦局面の目安


def band_of(abs_s):
    if abs_s <= CLOSE:
        return "<=0.1"
    if abs_s <= 0.5:
        return "0.1-0.5"
    if abs_s <= PROOF_LIMIT:
        return "0.5-0.8999"
    if abs_s < DECIDED:
        return "0.8999-0.99"
    return ">=0.99"


BANDS = ["<=0.1", "0.1-0.5", "0.5-0.8999", "0.8999-0.99", ">=0.99"]


class Acc:
    def __init__(self):
        self.n = 0
        self.sum_s = 0.0
        self.sum_abs = 0.0
        self.bands = Counter()

    def add(self, s):
        a = abs(s)
        self.n += 1
        self.sum_s += s
        self.sum_abs += a
        self.bands[band_of(a)] += 1

    def merge(self, other):
        self.n += other.n
        self.sum_s += other.sum_s
        self.sum_abs += other.sum_abs
        self.bands.update(other.bands)


def fmt_row(label, acc, total):
    if acc.n == 0:
        return f"{label:>6} {'0':>12}"
    share = acc.n / total * 100 if total else 0.0
    cells = "  ".join(f"{acc.bands[b] / acc.n * 100:5.1f}%" for b in BANDS)
    proof = sum(acc.bands[b] for b in ("0.8999-0.99", ">=0.99")) / acc.n * 100
    return (f"{label:>6} {acc.n:>12,} {share:5.1f}%  "
            f"{acc.sum_s / acc.n:+.3f}  {acc.sum_abs / acc.n:.3f}  "
            f"{cells}  proof {proof:5.1f}%")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("patterns", nargs="+", help="selfplay JSON の glob パターン (複数可、合算する)")
    ap.add_argument("--json", default=None, help="集計結果を JSON でも書き出す先")
    args = ap.parse_args()

    print("s_by_depth.py 2026-12-04 v1")
    files = []
    for pat in args.patterns:
        files.extend(sorted(glob.glob(pat)))
    print(f"files: {len(files):,}")

    by_depth = {}
    no_depth = Acc()
    for path in files:
        with open(path) as f:
            data = json.load(f)
        for rec in data:
            s = float(rec["s"])
            if "d" in rec:
                by_depth.setdefault(int(rec["d"]), Acc()).add(s)
            else:
                no_depth.add(s)

    total = Acc()
    for acc in by_depth.values():
        total.merge(acc)
    total.merge(no_depth)

    header = (f"{'depth':>6} {'records':>12} {'share':>6}  {'mean_s':>6}  "
              f"{'mean|s|':>7}  " +
              "  ".join(f"{b:>6}" for b in BANDS) +
              "  proof>0.8999")
    print(header)
    max_d = max(by_depth) if by_depth else -1
    for d in range(0, min(max_d, 9) + 1):
        if d in by_depth:
            print(fmt_row(f"d={d}", by_depth[d], total.n))
    deep = Acc()
    for d, acc in by_depth.items():
        if d >= 10:
            deep.merge(acc)
    if deep.n:
        print(fmt_row("d>=10", deep, total.n))
    if no_depth.n:
        print(fmt_row("dなし", no_depth, total.n))

    le1 = Acc()
    ge2 = Acc()
    for d, acc in by_depth.items():
        if d <= 1:
            le1.merge(acc)
        else:
            ge2.merge(acc)
    print(fmt_row("d<=1", le1, total.n))
    print(fmt_row("d>=2", ge2, total.n))
    print(fmt_row("all", total, total.n))

    if args.json:
        def dump(acc):
            return {"n": acc.n,
                    "mean_s": (acc.sum_s / acc.n) if acc.n else None,
                    "mean_abs_s": (acc.sum_abs / acc.n) if acc.n else None,
                    "bands": {b: acc.bands[b] for b in BANDS}}
        out = {"by_depth": {str(d): dump(a) for d, a in sorted(by_depth.items())},
               "d<=1": dump(le1), "d>=2": dump(ge2), "all": dump(total)}
        with open(args.json, "w") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print(f"wrote {args.json}")


if __name__ == "__main__":
    main()
