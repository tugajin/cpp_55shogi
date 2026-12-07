# probe 出力 2 本の比較スクリプト (55将棋用, 2026-12-07 v1)
# ラベル品質プローブ用: 同じ局面リストに対する浅い探索 (po50) と
# 深い探索 (po500) の probe 出力を比べ、教師ラベルが探索量でどれだけ
# 動くかを測る。あわせて、展開カットオフ (|w| >= 0.7 の未解決ノードを
# 展開しない案) の安全性として、|w50| が 0.7-0.9 にある局面が
# po500 で崩れる (符号反転 / |w| < 0.5 への低下) 割合を見る。
#
# probe 出力の形式: "PROBE <局面SFEN> <root_w> <最善手の子SFEN>"
# SFEN は空白を含むため、root_w は「小数点を持つトークン」で特定する。
#
# 使い方:
#   python3 compare_probe.py probe_po50.txt probe_po500.txt [--json out.json]
import argparse
import json
import re
import sys

FLOAT_RE = re.compile(r"^-?\d+\.\d+$")
BANDS = [(0.0, 0.3), (0.3, 0.5), (0.5, 0.7), (0.7, 0.9), (0.9, 2.0)]


def load_probe(path):
    out = {}
    with open(path) as f:
        for line in f:
            if not line.startswith("PROBE "):
                continue
            tokens = line.split()
            wi = None
            for i, tok in enumerate(tokens):
                if FLOAT_RE.match(tok):
                    wi = i
                    break
            if wi is None or wi < 2 or wi + 1 >= len(tokens):
                continue
            sfen = " ".join(tokens[1:wi])
            w = float(tokens[wi])
            child = " ".join(tokens[wi + 1:])
            out[sfen] = (w, child)
    return out


def band_of(abs_w):
    for lo, hi in BANDS:
        if lo <= abs_w < hi:
            return f"{lo:.1f}-{hi:.1f}" if hi < 2.0 else ">=0.9"
    return ">=0.9"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("shallow", help="浅い探索 (po50) の probe 出力")
    ap.add_argument("deep", help="深い探索 (po500) の probe 出力")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    print("compare_probe.py 2026-12-07 v1")
    a = load_probe(args.shallow)
    b = load_probe(args.deep)
    common = [s for s in a if s in b]
    print(f"shallow: {len(a):,}  deep: {len(b):,}  common: {len(common):,}")
    if not common:
        print("共通局面がありません")
        sys.exit(1)

    rows = {}
    n_agree = 0
    abs_dw = []
    n_flip = 0
    for s in common:
        w50, c50 = a[s]
        w500, c500 = b[s]
        agree = c50 == c500
        flip = (w50 > 0) != (w500 > 0) and w50 != 0 and w500 != 0
        n_agree += agree
        n_flip += flip
        abs_dw.append(abs(w500 - w50))
        band = band_of(abs(w500))
        r = rows.setdefault(band, {"n": 0, "agree": 0, "flip": 0, "abs_dw": []})
        r["n"] += 1
        r["agree"] += agree
        r["flip"] += flip
        r["abs_dw"].append(abs(w500 - w50))

    print(f"最善手一致 (子SFEN一致): {n_agree / len(common) * 100:.1f}%  "
          f"符号反転: {n_flip / len(common) * 100:.1f}%  "
          f"平均 |Δw|: {sum(abs_dw) / len(abs_dw):.3f}")
    print(f"{'|w500| 帯':>10} {'n':>6} {'最善手一致':>10} {'符号反転':>8} {'平均|Δw|':>9}")
    summary = {}
    for lo, hi in BANDS:
        label = f"{lo:.1f}-{hi:.1f}" if hi < 2.0 else ">=0.9"
        r = rows.get(label)
        if not r:
            continue
        line = (f"{label:>10} {r['n']:>6,} {r['agree'] / r['n'] * 100:>9.1f}% "
                f"{r['flip'] / r['n'] * 100:>7.1f}% "
                f"{sum(r['abs_dw']) / r['n']:>9.3f}")
        print(line)
        summary[label] = {"n": r["n"], "agree_rate": r["agree"] / r["n"],
                          "flip_rate": r["flip"] / r["n"],
                          "mean_abs_dw": sum(r["abs_dw"]) / r["n"]}

    # 展開カットオフの安全性: |w50| >= 0.7 の局面が po500 でどうなるか
    print("== collapse check (|w50| 基準)")
    collapse = {}
    for lo, label in ((0.7, "0.7-0.9"), (0.9, ">=0.9")):
        sel = [(a[s][0], b[s][0]) for s in common
               if lo <= abs(a[s][0]) < (0.9 if lo == 0.7 else 2.0)]
        if not sel:
            continue
        n = len(sel)
        n_collapse = sum(1 for w50, w500 in sel if abs(w500) < 0.5)
        n_flip = sum(1 for w50, w500 in sel
                     if (w50 > 0) != (w500 > 0) and w500 != 0)
        n_hold = sum(1 for w50, w500 in sel if abs(w500) >= 0.7)
        print(f"|w50| {label}: n={n:,}  |w500|<0.5 に低下 {n_collapse / n * 100:.1f}%  "
              f"符号反転 {n_flip / n * 100:.1f}%  |w500|>=0.7 を維持 {n_hold / n * 100:.1f}%")
        collapse[label] = {"n": n, "collapse_rate": n_collapse / n,
                           "flip_rate": n_flip / n, "hold_rate": n_hold / n}

    if args.json:
        with open(args.json, "w") as f:
            json.dump({"common": len(common),
                       "agree_rate": n_agree / len(common),
                       "bands": summary, "collapse": collapse},
                      f, ensure_ascii=False, indent=1)
        print(f"wrote {args.json}")


if __name__ == "__main__":
    main()
