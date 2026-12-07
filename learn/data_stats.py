# 学習データの統計を出すスクリプト (55将棋用, 2026-12-04 v1 / 2026-12-04 v2
# / 2026-12-07 v3)
# データセット同士の比較 (多様性の切り分け) のために、生成元ごとに
# レコード数・ユニーク局面数・重複率・深さ分布・s の分布・r の分布と、
# 生成元をまたぐ局面の重なりを集計する。学習は行わない。
#
# v2: --max-depth N を追加。深さ N 以下 (d フィールドの無いレコードは
# 含む) に絞って集計する。train_network.py の --max-depth と同じ扱いで、
# 実際に学習に使われる部分集合の統計を取るためのもの。
#
# v3: --max-abs-s X を追加。|s| >= X のレコードを除外して集計する
# (train_network.py の --max-abs-s と同じ扱い)。実験11の帰属分析のため、
# フィルタ後のレコード数・ユニーク局面数・深さ別ユニーク局面数を出す。
# 深さ別ユニークは深さごとの集合の大きさで、同一局面が複数の深さに
# 現れればそれぞれに数える。あわせて、レコードに "st" (証明状態)
# がある場合はその分布も出す。
#
# 使い方:
#   python3 data_stats.py 'data_tree7_po30/selfplay_*.json' \
#                         'data_tree7/selfplay_*.json' \
#                         'data_acc2/selfplay_*.json' \
#                         [--max-depth 1] [--max-abs-s 0.8999] [--json stats.json]
# 引数の glob が 1 つずつ「生成元 (データセット)」になる。
import argparse
import glob
import json
import math
from collections import Counter


def summarize_source(pattern, max_depth=None, max_abs_s=None):
    files = sorted(glob.glob(pattern))
    n_records = 0
    n_filtered_out = 0
    positions = Counter()
    positions_by_depth = {}
    depth_counts = Counter()
    r_counts = Counter()
    st_counts = Counter()
    s_values = []
    for path in files:
        with open(path) as f:
            data = json.load(f)
        for rec in data:
            if max_depth is not None and "d" in rec and rec["d"] > max_depth:
                continue
            if max_abs_s is not None and abs(float(rec["s"])) >= max_abs_s:
                n_filtered_out += 1
                continue
            n_records += 1
            positions[rec["p"]] += 1
            d = rec.get("d", "なし")
            positions_by_depth.setdefault(d, set()).add(rec["p"])
            depth_counts[d] += 1
            r_counts[rec.get("r", -99)] += 1
            if "st" in rec:
                st_counts[rec["st"]] += 1
            s_values.append(float(rec["s"]))
    n_unique = len(positions)
    if s_values:
        mean = sum(s_values) / len(s_values)
        var = sum((v - mean) ** 2 for v in s_values) / len(s_values)
        s_stats = {
            "mean": mean,
            "std": math.sqrt(var),
            "min": min(s_values),
            "max": max(s_values),
            "decided_share": sum(1 for v in s_values if abs(v) >= 0.99) / len(s_values),
            "close_share": sum(1 for v in s_values if abs(v) <= 0.1) / len(s_values),
        }
    else:
        s_stats = None
    return {
        "pattern": pattern,
        "files": len(files),
        "records": n_records,
        "filtered_out": n_filtered_out,
        "unique_positions": n_unique,
        "duplicate_rate": (1.0 - n_unique / n_records) if n_records else 0.0,
        "depth_counts": {str(k): v for k, v in sorted(depth_counts.items(), key=lambda kv: str(kv[0]))},
        "unique_by_depth": {str(k): len(v) for k, v in
                            sorted(positions_by_depth.items(), key=lambda kv: str(kv[0]))},
        "r_counts": {str(k): v for k, v in sorted(r_counts.items(), key=lambda kv: str(kv[0]))},
        "st_counts": {str(k): v for k, v in sorted(st_counts.items(), key=lambda kv: str(kv[0]))},
        "s": s_stats,
        "_positions": positions,
    }


def fmt_s(s):
    if s is None:
        return "s: (なし)"
    return (f"s: mean {s['mean']:+.3f} std {s['std']:.3f} "
            f"min {s['min']:+.2f} max {s['max']:+.2f} "
            f"|s|>=0.99 {s['decided_share'] * 100:.1f}% "
            f"|s|<=0.1 {s['close_share'] * 100:.1f}%")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("patterns", nargs="+", help="生成元ごとの glob パターン")
    ap.add_argument("--max-depth", type=int, default=None,
                    help="深さがこれ以下のレコードだけを集計する")
    ap.add_argument("--max-abs-s", type=float, default=None,
                    help="|s| がこれ以上のレコードを除外する (train_network.py と同じ)")
    ap.add_argument("--json", default=None, help="集計結果を JSON でも書き出す先")
    args = ap.parse_args()

    print("data_stats.py 2026-12-07 v3")
    if args.max_depth is not None:
        print(f"max-depth: {args.max_depth}")
    if args.max_abs_s is not None:
        print(f"max-abs-s: {args.max_abs_s}")
    sources = [summarize_source(p, args.max_depth, args.max_abs_s) for p in args.patterns]

    # 生成元をまたぐ重なり: 局面ごとに「何個の生成元に現れたか」
    source_count = Counter()
    total_records = 0
    total_positions = Counter()
    for src in sources:
        total_records += src["records"]
        for pos in src["_positions"]:
            source_count[pos] += 1
        total_positions.update(src["_positions"])
    shared = sum(1 for c in source_count.values() if c >= 2)

    for src in sources:
        print(f"== {src['pattern']}")
        line = (f"files: {src['files']:,}  records: {src['records']:,}  "
                f"unique: {src['unique_positions']:,}  "
                f"duplicate rate: {src['duplicate_rate'] * 100:.1f}%")
        if args.max_abs_s is not None:
            line += f"  (filtered out: {src['filtered_out']:,})"
        print(line)
        print(f"depth: {src['depth_counts']}")
        print(f"unique by depth: {src['unique_by_depth']}")
        print(f"r: {src['r_counts']}")
        if src["st_counts"]:
            print(f"st: {src['st_counts']}")
        print(fmt_s(src["s"]))

    print("== overall")
    print(f"records: {total_records:,}  unique positions: {len(total_positions):,}  "
          f"positions in >=2 sources: {shared:,}")

    if args.json:
        out = {
            "sources": [{k: v for k, v in s.items() if k != "_positions"}
                        for s in sources],
            "overall": {
                "records": total_records,
                "unique_positions": len(total_positions),
                "positions_in_multiple_sources": shared,
            },
        }
        with open(args.json, "w") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print(f"wrote {args.json}")


if __name__ == "__main__":
    main()
