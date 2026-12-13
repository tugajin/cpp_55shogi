# knee_compare.py (55将棋用, 2026-12-08 v1)
# 実験13 膝測定用: 同じ局面リストに対する複数 po の probe 出力を、
# 最も深い po (参照) と比べて、ラベルが探索量でどこまで動くか・
# どこで頭打ちになるかを測る。参照は「正解」ではなく参照値。
#
# 使い方:
#   python3 knee_compare.py --ref probe_po500.txt \
#       --probe 50=probe_po50.txt --probe 100=probe_po100.txt \
#       --probe 200=probe_po200.txt \
#       [--old anchors.jsonl] [--time 50=123.4] [--json knee.json]
#   --old を渡すと旧ラベル (anchors.jsonl の s_mean) と各 po の分布差
#   (相関・符号一致率・MAE・平均) も出す (B の補正関数の材料)。
#   --time は po=秒 で実時間を渡すと 1局面あたりも併記する。
import argparse
import json
import math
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
            out[sfen] = (float(tokens[wi]), " ".join(tokens[wi + 1:]))
    return out


def corr(xs, ys):
    n = len(xs)
    if n < 2:
        return float("nan")
    mx = sum(xs) / n
    my = sum(ys) / n
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx == 0 or vy == 0:
        return float("nan")
    return cov / math.sqrt(vx * vy)


def stats_vs_ref(a, b):
    common = [s for s in a if s in b]
    if not common:
        return None
    agree = sum(1 for s in common if a[s][1] == b[s][1])
    flips = sum(1 for s in common
                if a[s][0] != 0 and b[s][0] != 0
                and (a[s][0] > 0) != (b[s][0] > 0))
    sign_agree = sum(1 for s in common
                     if (a[s][0] > 0) == (b[s][0] > 0))
    dw = [abs(a[s][0] - b[s][0]) for s in common]
    sq = [(a[s][0] - b[s][0]) ** 2 for s in common]
    bands = {}
    for lo, hi in BANDS:
        sel = [s for s in common if lo <= abs(b[s][0]) < hi]
        if not sel:
            continue
        label = f"{lo:.1f}-{hi:.1f}" if hi < 2.0 else ">=0.9"
        bands[label] = {
            "n": len(sel),
            "agree_rate": sum(1 for s in sel if a[s][1] == b[s][1]) / len(sel),
            "flip_rate": sum(1 for s in sel
                             if a[s][0] != 0 and b[s][0] != 0
                             and (a[s][0] > 0) != (b[s][0] > 0)) / len(sel),
            "mean_abs_dw": sum(abs(a[s][0] - b[s][0]) for s in sel) / len(sel),
        }
    return {"n": len(common), "agree_rate": agree / len(common),
            "flip_rate": flips / len(common),
            "sign_agree_rate": sign_agree / len(common),
            "mean_abs_dw": sum(dw) / len(dw),
            "mse": sum(sq) / len(sq),
            "corr": corr([a[s][0] for s in common], [b[s][0] for s in common]),
            "bands": bands}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", required=True, help="参照 (最も深い po) の probe 出力")
    ap.add_argument("--probe", action="append", default=[],
                    help="po=ファイル (複数可)")
    ap.add_argument("--old", default=None, help="anchors.jsonl (旧ラベルとの比較)")
    ap.add_argument("--time", action="append", default=[], help="po=秒")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    print("knee_compare.py 2026-12-08 v1")
    ref = load_probe(args.ref)
    print(f"ref: {len(ref):,} positions")
    times = {}
    for t in args.time:
        k, v = t.split("=", 1)
        times[int(k)] = float(v)

    result = {"ref_positions": len(ref), "vs_ref": {}}
    probes = {}
    for spec in args.probe:
        k, path = spec.split("=", 1)
        po = int(k)
        probes[po] = load_probe(path)
        st = stats_vs_ref(probes[po], ref)
        if st is None:
            print(f"po{po}: 共通局面なし")
            continue
        result["vs_ref"][po] = st
        tmsg = ""
        if po in times:
            tmsg = f"  time {times[po]:.1f}s ({times[po] / st['n'] * 1000:.0f} ms/pos)"
        print(f"po{po}: n={st['n']:,} 最善手一致 {st['agree_rate'] * 100:.1f}%  "
              f"符号反転 {st['flip_rate'] * 100:.1f}%  符号一致 {st['sign_agree_rate'] * 100:.1f}%  "
              f"平均|Δw| {st['mean_abs_dw']:.3f}  MSE {st['mse']:.4f}  "
              f"相関 {st['corr']:.3f}{tmsg}")
        for label, b in st["bands"].items():
            print(f"    |w_ref| {label:>7}: n={b['n']:>5,} 一致 {b['agree_rate'] * 100:5.1f}%  "
                  f"反転 {b['flip_rate'] * 100:5.1f}%  |Δw| {b['mean_abs_dw']:.3f}")

    if args.old:
        old = {}
        with open(args.old) as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    old[r["p"]] = r["s_mean"]
        print(f"old labels: {len(old):,}")
        result["old"] = {}
        targets = {"old": old}
        for po, d in probes.items():
            targets[f"po{po}"] = {s: v[0] for s, v in d.items()}
        base = [s for s in old if s in ref]
        if base:
            xs = [old[s] for s in base]
            ys = [ref[s][0] for s in base]
            sa = sum(1 for x, y in zip(xs, ys) if (x > 0) == (y > 0)) / len(base)
            mae = sum(abs(x - y) for x, y in zip(xs, ys)) / len(base)
            print(f"old vs ref: n={len(base):,} 相関 {corr(xs, ys):.3f}  "
                  f"符号一致 {sa * 100:.1f}%  MAE {mae:.3f}  "
                  f"平均 old {sum(xs) / len(xs):+.3f} / ref {sum(ys) / len(ys):+.3f}  "
                  f"平均|old| {sum(abs(x) for x in xs) / len(xs):.3f} / "
                  f"|ref| {sum(abs(y) for y in ys) / len(ys):.3f}")
            result["old"] = {"n": len(base), "corr_vs_ref": corr(xs, ys),
                             "sign_agree_vs_ref": sa, "mae_vs_ref": mae}

    if args.json:
        with open(args.json, "w") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
        print(f"wrote {args.json}")


if __name__ == "__main__":
    main()
