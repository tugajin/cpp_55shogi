# 駒得のみ評価器の Fairy 監査 (2026-11-28 v1)
#
# audit_fairy.py のモデルを「駒の価値の合計だけ」の評価器に差し替えた版。
# 目的: 監査の「床」の実測。ランダム初期化ネット (gen0) が A55=0.336 /
# B55=0.624 を出したのが、駒得と相関するだけの単純な評価で説明できる
# かどうかを確かめる。集計・層別は audit_fairy.py と完全に同一。
#
# 使い方:
#   python3 audit_material.py --labels fairy_labels_v2.jsonl \
#       [--cross fairy_labels_v2_cross.jsonl] [--json audit_material.json]
#
# 駒価値 (cp): 歩100 銀300 金320 角500 飛540、成り駒は と320 成銀320
# 馬560 龍580、玉は両軍1枚で相殺されるため 0。値は tanh(駒得差/500)。
#
# モデルの生の値 (全合法手の子局面値) を Fairy の凍結ラベルと比較し、
# A55 (最善手一致) / A55e (許容つき一致) / B55 (上位手の順序一致) /
# V55 (評価カテゴリ一致) を、全体と層別 (評価帯・手数帯・手番) に出す。
# 設計: FAIRY_AUDIT_DESIGN.md
import argparse, json, sys
from collections import defaultdict

import numpy as np
import torch

import gamelibs
import game
from single_network import SingleNet

# --- Move 整数 -> Fairy 表記 (ai/common.hpp のビット配置に基づく) ---
PIECE_LETTER = {1: "P", 2: "S", 3: "B", 4: "R", 5: "G", 6: "K"}

def sq_to_coord(sq):
    # Fairy はチェス式座標: ファイルが文字 (SFEN の左端= file5 側が 'a')、
    # ランクが数字 (SFEN の下端= 1段目側が '1')。USI 式と取り違えないこと。
    # 検証: bridge_test.py で Fairy の PV と全件照合済み (2026-11-27)。
    f = chr(ord("a") + ((sq - 10) & 7))
    r = 5 - ((sq - 10) >> 3)
    return f"{f}{r}"

def move_to_fairy(m):
    if (m >> 12) & 1:  # 打ち手
        piece = (m >> 6) & 0xF
        return f"{PIECE_LETTER[piece]}@{sq_to_coord(m & 0x3F)}"
    s = sq_to_coord((m >> 6) & 0x3F) + sq_to_coord(m & 0x3F)
    if (m >> 13) & 1:
        s += "+"
    return s

def score_num(score):
    kind, v = score
    if kind == "cp":
        return float(v)
    return (100000.0 if v > 0 else -100000.0) - v

def eval_band(score):
    s = score_num(score)
    a = abs(s)
    if a <= 200: return "contested"
    if a <= 600: return "slight"
    if a <= 1500: return "advantage"
    return "decided"

PLY_BANDS = [(1, 10, "ply1-10"), (11, 25, "ply11-25"), (26, 40, "ply26-40"),
             (41, 60, "ply41-60"), (61, 90, "ply61-90"), (91, 10**9, "ply91+")]

def ply_band(ply):
    for lo, hi, name in PLY_BANDS:
        if lo <= ply <= hi:
            return name
    return "ply?"

def feat_array(state):
    # train_network.py と同じ変換: feature() を (channel, file, rank) に
    return np.array(state.feature(), dtype=np.float32).reshape(42, 5, 5)


class MaterialModel:
    # 特徴量チャンネル (ai/nn.hpp): 0-9 自分の盤上 (歩,銀,金,角,飛,玉,
    # と,成銀,馬,龍)、10-19 相手の盤上、20-29 自分の持ち駒 (歩,銀,金,角,飛)
    # × (1枚目, 2枚目) の全面プレーン、30-39 相手の持ち駒。
    BV = np.array([100, 300, 320, 500, 540, 0, 320, 320, 560, 580],
                  dtype=np.float64)
    HV = np.array([100, 300, 320, 500, 540], dtype=np.float64)
    SCALE = 500.0

    def to(self, *a, **k):
        return self

    def eval(self):
        return self

    def material_cp(self, a):
        # a: (N,42,5,5) float64。手番側視点の駒得差 (cp) を返す
        n = a.shape[0]
        board_me = a[:, 0:10].sum(axis=(2, 3))
        board_op = a[:, 10:20].sum(axis=(2, 3))
        hand_me = a[:, 20:30].reshape(n, 5, 2, 25).mean(axis=3).sum(axis=2)
        hand_op = a[:, 30:40].reshape(n, 5, 2, 25).mean(axis=3).sum(axis=2)
        return ((board_me - board_op) @ self.BV
                + (hand_me - hand_op) @ self.HV)

    def __call__(self, x):
        a = x.detach().cpu().numpy().astype(np.float64)
        v = np.tanh(self.material_cp(a) / self.SCALE).astype(np.float32)
        return torch.from_numpy(v.reshape(-1, 1))


class Acc:
    def __init__(self):
        self.n = 0; self.a = 0; self.ae = 0; self.in_top4 = 0
        self.b_pairs = 0; self.b_ok = 0.0; self.v = 0
    def add(self, r):
        self.n += 1
        self.a += r["a"]; self.ae += r["ae"]; self.in_top4 += r["in_top4"]
        self.b_pairs += r["b_pairs"]; self.b_ok += r["b_ok"]; self.v += r["v"]
    def line(self, name):
        if self.n == 0:
            return f"{name:<22} n=0"
        b = f"{self.b_ok/self.b_pairs:.3f} ({self.b_pairs})" if self.b_pairs else "-"
        return (f"{name:<22} n={self.n:<6} A55={self.a/self.n:.3f} "
                f"A55e={self.ae/self.n:.3f} top4={self.in_top4/self.n:.3f} "
                f"B55={b} V55={self.v/self.n:.3f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="material-only",
                    help="表示用ラベルのみ (評価器は駒得のみで固定)")
    ap.add_argument("--labels", required=True, help="本ラベル jsonl")
    ap.add_argument("--cross", default=None, help="照合ラベル jsonl (不安定印用)")
    ap.add_argument("--json", default=None, help="結果 JSON の出力先")
    ap.add_argument("--batch", type=int, default=1024)
    ap.add_argument("--value-threshold", type=float, default=0.2,
                    help="V55 のモデル側カテゴリ閾値")
    ap.add_argument("--device", default=None)
    args = ap.parse_args()

    device = args.device or ("cuda" if torch.cuda.is_available() else "cpu")
    labels = [json.loads(l) for l in open(args.labels) if l.strip()]
    cross_best = {}
    if args.cross:
        for l in open(args.cross):
            if l.strip():
                r = json.loads(l)
                cross_best[r["sfen"]] = r["best"]

    model = MaterialModel()
    device = "cpu"

    # 全局面の root と全子局面の特徴を集める
    positions = []   # dict: label record, root idx, [(fairy_move, child idx)]
    feats = []
    skipped = 0
    for i, rec in enumerate(labels):
        state = game.State.from_sfen(rec["sfen"])
        actions = state.legal_actions()
        if len(actions) == 0:
            skipped += 1
            continue
        root_idx = len(feats)
        feats.append(feat_array(state))
        children = []
        for i in range(len(actions)):
            act = actions[i]
            mv = gamelibs.move_to_val(act)
            child = state.next(act)
            children.append((move_to_fairy(mv), len(feats)))
            feats.append(feat_array(child))
        positions.append({"rec": rec, "root": root_idx, "children": children})
        if (i + 1) % 2000 == 0:
            print(f"features: {i+1}/{len(labels)}", flush=True)
    print(f"positions: {len(positions)} (skipped {skipped}), "
          f"features: {len(feats)}", flush=True)

    values = np.empty(len(feats), dtype=np.float64)
    with torch.no_grad():
        for s in range(0, len(feats), args.batch):
            x = torch.from_numpy(np.stack(feats[s:s + args.batch])).to(device)
            values[s:s + args.batch] = model(x).cpu().numpy().ravel()

    results = []
    for p in positions:
        rec = p["rec"]
        lines = rec["lines"]
        top = []  # (move, score_num) を Fairy 順位順、move で重複除去
        seen_mv = set()
        for ln in lines:
            if ln["move"] not in seen_mv:
                seen_mv.add(ln["move"])
                top.append((ln["move"], score_num(ln["score"])))
        best = rec["best"]
        best_score = score_num(lines[0]["score"]) if lines else 0.0

        child_vals = [(mv, -values[idx]) for mv, idx in p["children"]]
        argmax_mv, _ = max(child_vals, key=lambda t: t[1])
        model_val = dict(child_vals)

        a = 1 if argmax_mv == best else 0
        in_top4 = 1 if argmax_mv in [m for m, _ in top[:4]] else 0
        ae = a
        if not ae:
            for mv, sc in top[:4]:
                if mv == argmax_mv and sc >= best_score - 50:
                    ae = 1
                    break
        b_pairs = 0; b_ok = 0.0
        tt = top[:4]
        for i in range(len(tt)):
            for j in range(i + 1, len(tt)):
                mi, mj = tt[i][0], tt[j][0]
                if mi not in model_val or mj not in model_val:
                    continue
                if tt[i][1] == tt[j][1]:
                    continue
                b_pairs += 1
                d = model_val[mi] - model_val[mj]
                if d > 0: b_ok += 1.0
                elif d == 0: b_ok += 0.5
        v_root = values[p["root"]]
        lab_cat = 1 if best_score > 200 else (-1 if best_score < -200 else 0)
        mod_cat = (1 if v_root > args.value_threshold
                   else (-1 if v_root < -args.value_threshold else 0))
        results.append({
            "sfen": rec["sfen"], "a": a, "ae": ae, "in_top4": in_top4,
            "b_pairs": b_pairs, "b_ok": b_ok, "v": 1 if lab_cat == mod_cat else 0,
            "band": eval_band(lines[0]["score"]) if lines else "decided",
            "ply_band": ply_band(rec.get("ply") or 0),
            "turn": "sente" if " b " in rec["sfen"] else "gote",
            "unstable": (rec["sfen"] in cross_best
                         and cross_best[rec["sfen"]] != best),
        })

    def aggregate(rs, title):
        acc = Acc()
        for r in rs: acc.add(r)
        print(acc.line(title))
        return acc

    print(f"model: {args.model}  labels: {args.labels}  device: {device}")
    overall = aggregate(results, "ALL")
    print("-- eval band --")
    for b in ["contested", "slight", "advantage", "decided"]:
        aggregate([r for r in results if r["band"] == b], b)
    print("-- ply band --")
    for _, _, name in PLY_BANDS:
        aggregate([r for r in results if r["ply_band"] == name], name)
    print("-- turn --")
    for t in ["sente", "gote"]:
        aggregate([r for r in results if r["turn"] == t], t)
    if args.cross:
        un = [r for r in results if r["unstable"]]
        st = [r for r in results if not r["unstable"]]
        print(f"-- stability (unstable: {len(un)}) --")
        aggregate(st, "stable only")
        aggregate(un, "unstable only")

    if args.json:
        def pack(acc):
            return {"n": acc.n,
                    "A55": acc.a / acc.n if acc.n else None,
                    "A55e": acc.ae / acc.n if acc.n else None,
                    "top4": acc.in_top4 / acc.n if acc.n else None,
                    "B55": acc.b_ok / acc.b_pairs if acc.b_pairs else None,
                    "B55_pairs": acc.b_pairs,
                    "V55": acc.v / acc.n if acc.n else None}
        out = {"model": args.model, "labels": args.labels,
               "overall": pack(overall)}
        with open(args.json, "w") as f:
            json.dump(out, f, indent=1)
        print(f"wrote {args.json}")


if __name__ == "__main__":
    main()
