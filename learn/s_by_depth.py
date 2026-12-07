# 深さ別の s 分布を出すスクリプト (55将棋用, 2026-12-04 v1 / 2026-12-07 v2)
# 木学習の「全深さが対局で大敗したのは決着局面が多かったからか」を
# 切り分けるための測定専用スクリプト。学習は行わない。
#
# レコードを深さ d ごとに集計し、|s| の帯域別シェアを出す。
#
# v2 訂正 (2026-12-07): v1 の「|s| > 0.8999 は証明由来」という前提は
# 誤りだったため、帯域の説明を改める。コード上の事実は次のとおり:
#   - 生評価のクランプは predict() で |score| >= 1.0 の場合にだけ
#     ±0.8999 へ丸める。生評価・バックアップ値は証明なしでも
#     0.8999 以上になりうる。
#   - 証明値は score_win(ply) = 0.9999 - ply/2000 で手数に依存し、
#     ply >= 201 では 0.8999 未満になる。
# したがって |s| の帯域は証明由来かどうかを表さない。帯域の区切り
# 自体は v1 との比較可能性のためにそのまま残し、表示名だけを
# 「|s| の帯域」として正す。証明由来の判定はレコードの "st"
# フィールド (2026-12-07 以降の生成データ) で行う。
#   - |s| >= 0.99 は高絶対値の目安 (決着局面が多い帯域)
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

HIGH_ABS = 0.8999      # 帯域の区切り (v1 との比較用に維持)。証明の境界ではない
DECIDED = 0.99         # 高絶対値の目安
CLOSE = 0.1            # 接戦局面の目安


def band_of(abs_s):
    if abs_s <= CLOSE:
        return "<=0.1"
    if abs_s <= 0.5:
        return "0.1-0.5"
    if abs_s <= HIGH_ABS:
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
    high = sum(acc.bands[b] for b in ("0.8999-0.99", ">=0.99")) / acc.n * 100
    return (f"{label:>6} {acc.n:>12,} {share:5.1f}%  "
            f"{acc.sum_s / acc.n:+.3f}  {acc.sum_abs / acc.n:.3f}  "
            f"{cells}  |s|>0.8999 {high:5.1f}%")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("patterns", nargs="+", help="selfplay JSON の glob パターン (複数可、合算する)")
    ap.add_argument("--json", default=None, help="集計結果を JSON でも書き出す先")
    args = ap.parse_args()

    print("s_by_depth.py 2026-12-07 v2")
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
              "  |s|>0.8999")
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
