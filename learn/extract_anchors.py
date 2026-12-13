# extract_anchors.py (55将棋用, 2026-12-08 v3)
# v2: ユニーク化のキーを「局面キー (SFEN の先頭3トークン: 盤面・手番・
# 持ち駒)」に変更。SFEN の手数表記は対局の手数で変わり、パーサも復元
# しないため、同一局面でも文字列が一致しない場合がある。probe/dump の
# 入力としては手数は無意味なので、局面キーでまとめる方が正しい。
# 代表 SFEN は最初に現れたものを保持し、異表記の件数も数える。
# 実験13用: 既存の自己対局データからアンカー候補を抽出する。
#   条件: 深さ0 (d == 0) かつ 旧 |s| < 閾値 (既定 0.5)
#   - ユニーク化は SFEN で行い、出現回数と旧 s の統計を保持する
#   - グループ (対局ファイル) 単位で B の補正関数用の fit/valid 分割を付ける
#     (SFEN単位の分割は相関が漏れるため、ファイル単位の決定的ハッシュで分ける)
#   - 膝測定用サンプル (既定 2000) とパイロット用 (既定 100) の SFEN リストも出す
#     パイロットは膝サンプルの先頭から取る (同じ母集団で揃える)
#
# 使い方:
#   python3 extract_anchors.py 'data_tree7_po30/selfplay_*.json' \
#       'data_tree7/selfplay_*.json' 'data_acc2/selfplay_*.json' \
#       --out-dir anchors_out [--max-abs-s 0.5] [--knee 2000] [--pilot 100] [--seed 0]
# 出力 (out-dir):
#   anchors.jsonl   1行1アンカー: {p, n_occ, n_qual, s_mean, s_first, turn, groups, split}
#   anchors_all.txt probe/dump 用 SFEN リスト (全アンカー)
#   knee_sfen.txt   膝測定用サンプル
#   pilot_sfen.txt  パイロット用 (膝サンプルの先頭)
#   anchors_stats.json 集計
import argparse
import glob
import hashlib
import json
import os
import random
import sys


def load_records(path):
    with open(path) as f:
        head = f.read(1)
        f.seek(0)
        if head == "[":
            return json.load(f)
        return [json.loads(line) for line in f if line.strip()]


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


def split_of(group, valid_mod=5):
    h = int(hashlib.md5(group.encode()).hexdigest(), 16)
    return "valid" if h % valid_mod == 0 else "fit"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("patterns", nargs="+", help="データファイルの glob (複数可)")
    ap.add_argument("--out-dir", default="anchors_out")
    ap.add_argument("--max-abs-s", type=float, default=0.5)
    ap.add_argument("--knee", type=int, default=2000)
    ap.add_argument("--pilot", type=int, default=100)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    print("extract_anchors.py 2026-12-08 v3")
    files = []
    for pat in args.patterns:
        files.extend(sorted(glob.glob(pat)))
    if not files:
        print("ファイルが見つかりません")
        sys.exit(1)
    print(f"files: {len(files):,}")

    anchors = {}
    n_rec = 0
    n_d0 = 0
    n_qual = 0
    for path in files:
        group = os.path.basename(path)
        try:
            recs = load_records(path)
        except Exception as e:
            print(f"skip {path}: {e}")
            continue
        for rec in recs:
            n_rec += 1
            if rec.get("d") != 0:
                continue
            n_d0 += 1
            s = rec.get("s")
            p = rec.get("p")
            if s is None or p is None or abs(s) >= args.max_abs_s:
                continue
            n_qual += 1
            key = position_key(p)
            a = anchors.get(key)
            if a is None:
                toks = p.split()
                a = {"p": p, "n_occ": 0, "s_sum": 0.0, "s_first": s,
                     "turn": toks[1] if len(toks) > 1 else "?",
                     "groups": set(), "variants": set()}
                anchors[key] = a
            a["n_occ"] += 1
            a["s_sum"] += s
            a["groups"].add(group)
            a["variants"].add(p)

    uniq = sorted(anchors.values(), key=lambda a: a["p"])
    print(f"records: {n_rec:,}  depth0: {n_d0:,}  qualifying records: {n_qual:,}  "
          f"unique anchors: {len(uniq):,}")

    os.makedirs(args.out_dir, exist_ok=True)
    n_sente = sum(1 for a in uniq if a["turn"] == "b")
    n_gote = sum(1 for a in uniq if a["turn"] == "w")
    split_counts = {"fit": 0, "valid": 0}
    with open(os.path.join(args.out_dir, "anchors.jsonl"), "w") as f:
        for a in uniq:
            groups = sorted(a["groups"])
            # アンカーの分割は、それを含むグループの多数決ではなく
            # 最初のグループで決める (決定的にするため)
            sp = split_of(groups[0])
            split_counts[sp] += 1
            f.write(json.dumps({
                "p": a["p"], "n_occ": a["n_occ"],
                "n_variants": len(a["variants"]),
                "s_mean": a["s_sum"] / a["n_occ"], "s_first": a["s_first"],
                "turn": a["turn"], "groups": groups, "split": sp,
            }, ensure_ascii=False) + "\n")
    with open(os.path.join(args.out_dir, "anchors_all.txt"), "w") as f:
        for a in uniq:
            f.write(a["p"] + "\n")

    rng = random.Random(args.seed)
    shuffled = [a["p"] for a in uniq]
    rng.shuffle(shuffled)
    knee = shuffled[:args.knee]
    pilot = knee[:args.pilot]
    with open(os.path.join(args.out_dir, "knee_sfen.txt"), "w") as f:
        f.write("\n".join(knee) + "\n")
    with open(os.path.join(args.out_dir, "pilot_sfen.txt"), "w") as f:
        f.write("\n".join(pilot) + "\n")

    stats = {"files": len(files), "records": n_rec, "depth0": n_d0,
             "qualifying_records": n_qual, "unique_anchors": len(uniq),
             "max_abs_s": args.max_abs_s, "sente": n_sente, "gote": n_gote,
             "split": split_counts, "knee": len(knee), "pilot": len(pilot),
             "seed": args.seed}
    with open(os.path.join(args.out_dir, "anchors_stats.json"), "w") as f:
        json.dump(stats, f, ensure_ascii=False, indent=1)
    print(f"sente(b): {n_sente:,}  gote(w): {n_gote:,}  split: {split_counts}")
    print(f"wrote {args.out_dir}/anchors.jsonl, anchors_all.txt, "
          f"knee_sfen.txt ({len(knee)}), pilot_sfen.txt ({len(pilot)}), anchors_stats.json")


if __name__ == "__main__":
    main()
