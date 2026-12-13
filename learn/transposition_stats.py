# transposition_stats.py (55将棋用, 2026-12-08 v2)
# 実験13用: 学習レコード集合について、同一局面内のラベル (s) のばらつきを測る。
# C-mean (同一局面のラベルを加重平均に置き換える診断腕) の採否判断材料。
#
# グルーピングは2通り:
#   - exact: SFEN 文字列そのもの
#   - key:   局面キー (SFEN 先頭3トークン: 盤面・手番・持ち駒)
#     手数表記は特徴量に入らないため、学習入力が同一になるのは key の方。
#     exact では同一入力の重複を取りこぼす。
#
# 出力する指標:
#   - 重複グループの割合、2回以上出現するグループが全レコードに占める割合
#   - グループ内分散 V_x の中央値・90/95パーセンタイル (グループ等重み)
#   - 出現回数別の平均 V_x
#   - 範囲 R_x (最大-最小) の中央値・90パーセンタイル
#   - 分散分解: 全ラベル分散のうちグループ内分散 (レコード重み付き) が占める割合
#   - C-mean 化で変わるラベル差 |s - μ_x| の分布 (平均・90パーセンタイル)
#
# 使い方:
#   python3 transposition_stats.py 'data_xxx/selfplay_*.json' [--json out.json]
import argparse
import glob
import json
import sys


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


def quantile(sorted_vals, q):
    if not sorted_vals:
        return float("nan")
    i = min(len(sorted_vals) - 1, int(q * len(sorted_vals)))
    return sorted_vals[i]


def analyze(recs, keyfn, label):
    groups = {}
    for r in recs:
        groups.setdefault(keyfn(r["p"]), []).append(float(r["s"]))
    n = len(recs)
    dup_groups = {k: v for k, v in groups.items() if len(v) >= 2}
    n_dup_records = sum(len(v) for v in dup_groups.values())
    all_s = [float(r["s"]) for r in recs]
    mean_all = sum(all_s) / n
    var_total = sum((x - mean_all) ** 2 for x in all_s) / n

    vs = []
    rs = []
    by_count = {}
    within_ss = 0.0
    label_change = []
    for k, v in dup_groups.items():
        m = sum(v) / len(v)
        var = sum((x - m) ** 2 for x in v) / len(v)
        vs.append(var)
        rs.append(max(v) - min(v))
        by_count.setdefault(len(v), []).append(var)
        within_ss += sum((x - m) ** 2 for x in v)
        label_change.extend(abs(x - m) for x in v)
    vs.sort()
    rs.sort()
    label_change.sort()
    out = {
        "grouping": label,
        "records": n,
        "unique_groups": len(groups),
        "dup_groups": len(dup_groups),
        "dup_record_share": n_dup_records / n if n else 0,
        "var_total": var_total,
        "within_var_record_weighted": within_ss / n if n else 0,
        "within_share_of_total_var": (within_ss / n / var_total) if var_total else 0,
        "Vx_median": quantile(vs, 0.5),
        "Vx_p90": quantile(vs, 0.9),
        "Vx_p95": quantile(vs, 0.95),
        "Rx_median": quantile(rs, 0.5),
        "Rx_p90": quantile(rs, 0.9),
        "label_change_mean": (sum(label_change) / len(label_change)) if label_change else 0,
        "label_change_p90": quantile(label_change, 0.9),
        "Vx_by_count": {str(c): sum(v) / len(v) for c, v in sorted(by_count.items())},
    }
    print(f"== grouping: {label}")
    print(f"records {n:,}  groups {len(groups):,}  dup groups {len(dup_groups):,}  "
          f"dup records share {out['dup_record_share'] * 100:.1f}%")
    print(f"total var {var_total:.4f}  within (record-weighted) "
          f"{out['within_var_record_weighted']:.4f}  "
          f"share {out['within_share_of_total_var'] * 100:.1f}%")
    print(f"Vx median {out['Vx_median']:.4f}  p90 {out['Vx_p90']:.4f}  p95 {out['Vx_p95']:.4f}  "
          f"Rx median {out['Rx_median']:.3f}  p90 {out['Rx_p90']:.3f}")
    print(f"C-mean label change: mean {out['label_change_mean']:.4f}  "
          f"p90 {out['label_change_p90']:.4f}")
    print(f"Vx by count: {out['Vx_by_count']}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("patterns", nargs="+")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    print("transposition_stats.py 2026-12-08 v2")
    recs = load_records(args.patterns)
    if not recs:
        print("レコードがありません")
        sys.exit(1)
    res = {
        "exact": analyze(recs, lambda p: p, "exact SFEN"),
        "key": analyze(recs, position_key, "position key"),
    }
    if args.json:
        with open(args.json, "w") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        print(f"wrote {args.json}")


if __name__ == "__main__":
    main()
