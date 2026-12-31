# Fairy ラベルによるモデル監査 (2026-12-10 v3.2 / 2026-12-13 v3.3 利き特徴対応)
# v3.1: OrtModel が CUDAExecutionProvider を優先し、使えたプロバイダを
# 起動時に表示する。CUDA が無い環境では CPU に落ちる (従来どおり)。
# v3.2: 画面表示を日本語の指標名に変更 (計算と JSON のキーは不変)。
#
# 使い方 (learn/ で実行):
#   python3 audit_fairy.py --model model/best_single.h5 \
#       --labels fairy_labels_v2.jsonl [--cross fairy_labels_v2_cross.jsonl] \
#       [--json audit_gen1.json]
#   --model は .h5 (SingleNet state_dict) と .onnx の両対応 (拡張子で判別)。
#   ONNX は onnxruntime で CPU 推論する (gen0 は .onnx しか無いため)。
#
# モデルの生の値 (全合法手の子局面値) を Fairy の凍結ラベルと比較し、
# 最善手一致 / ほぼ最善手 / 上位4手 / 順序一致 / 形勢一致などを、
# 全体と層別 (評価帯・手数帯・手番) に出す。
# 設計: FAIRY_AUDIT_DESIGN.md
#
# v3 追加指標 (すべて既存の局面ごとデータからの集計で、追加コストなし。
# 優劣の判定は対局で行い、監査は次の一手の材料という位置づけ):
#   後悔        : 選んだ手で失った勝率 (ポイント)。Fairy の cp を
#                 Lichess 式 logistic (--cp-scale) で期待スコアに変換
#                 して測る。モデルの手が Fairy の MultiPV に無い場合は
#                 最下位ラインのスコアで代用するので、下限値になる。
#   大悪手率    : 勝率損失が 10 / 20 ポイント以上の手の割合。
#   順位相関    : Fairy 上位4手について、Fairy スコアとモデル値の
#                 Spearman 順位相関 (局面ごとに計算し平均)。兄弟局面の
#                 順序付けの質を見る (順序一致の連続版)。
#   値の偏り    : モデル root 値 - Fairy 期待スコアの平均 (符号付き)。
#   値の絶対誤差: その絶対値の平均。
#   値の傾き    : モデル値を Fairy 期待スコアに回帰した傾き。
#                 1 未満なら縮小 (自信過小)、1 超なら拡大。
# --cross 指定時は ALL の直後に stable only の行も出す (不安定ラベルは
# ノイズが大きいため、主たる読みは stable 側に置く)。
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

def win_es(cp, scale):
    # cp -> 期待スコア (-1..1)。Lichess 式 logistic の tanh 形。
    # mate 由来の巨大値は飽和させる (勝率の差としては消える)。
    x = scale * max(-5000.0, min(5000.0, cp))
    return float(np.tanh(0.5 * x))

def _ranks(xs):
    # 同点は平均順位
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            r[order[k]] = avg
        i = j + 1
    return r

def spearman(xs, ys):
    if len(xs) < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx = sum(rx) / len(rx); my = sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    if den == 0:
        return None
    return num / den

def eval_band(score):
    s = score_num(score)
    a = abs(s)
    if a <= 200: return "contested"
    if a <= 600: return "slight"
    if a <= 1500: return "advantage"
    return "decided"

PLY_BANDS = [(1, 10, "1-10手"), (11, 25, "11-25手"), (26, 40, "26-40手"),
             (41, 60, "41-60手"), (61, 90, "61-90手"), (91, 10**9, "91手以上")]

BAND_JA = {"contested": "接戦", "slight": "僅差",
           "advantage": "優勢", "decided": "決着"}
TURN_JA = {"sente": "先手", "gote": "後手"}

def ply_band(ply):
    for lo, hi, name in PLY_BANDS:
        if lo <= ply <= hi:
            return name
    return "ply?"

FEAT_CHANNELS = 42  # --feat-channels で 84 に切替 (利き特徴つきモデル用)

def feat_array(state):
    # train_network.py と同じ変換: feature() は84ch返るので先頭を使う
    return np.array(state.feature(), dtype=np.float32).reshape(84, 5, 5)[:FEAT_CHANNELS]


class Acc:
    def __init__(self):
        self.n = 0; self.a = 0; self.ae = 0; self.in_top4 = 0
        self.b_pairs = 0; self.b_ok = 0.0; self.v = 0
        self.regret = 0.0; self.bl10 = 0; self.bl20 = 0
        self.spr = 0.0; self.spr_n = 0
        self.verr = 0.0; self.vabs = 0.0
        self.sv = 0.0; self.se = 0.0; self.svv = 0.0; self.sve = 0.0
    def add(self, r):
        self.n += 1
        self.a += r["a"]; self.ae += r["ae"]; self.in_top4 += r["in_top4"]
        self.b_pairs += r["b_pairs"]; self.b_ok += r["b_ok"]; self.v += r["v"]
        self.regret += r["regret"]
        self.bl10 += r["bl10"]; self.bl20 += r["bl20"]
        if r["spear"] is not None:
            self.spr += r["spear"]; self.spr_n += 1
        self.verr += r["verr"]; self.vabs += r["vabs"]
        self.sv += r["v_root"]; self.se += r["es"]
        self.svv += r["es"] * r["es"]; self.sve += r["es"] * r["v_root"]
    def slope(self):
        if self.n < 2:
            return None
        den = self.n * self.svv - self.se * self.se
        if den == 0:
            return None
        return (self.n * self.sve - self.se * self.sv) / den
    def line(self, name):
        if self.n == 0:
            return f"{name} 局面数=0"
        b = (f"{self.b_ok/self.b_pairs:.3f} ({self.b_pairs}ペア)"
             if self.b_pairs else "-")
        spr = (f"{self.spr/self.spr_n:.3f} ({self.spr_n}件)"
               if self.spr_n else "-")
        sl = self.slope()
        sls = f"{sl:.3f}" if sl is not None else "-"
        return (f"{name} 局面数={self.n} "
                f"最善手一致={self.a/self.n:.3f} "
                f"ほぼ最善手={self.ae/self.n:.3f} "
                f"上位4手={self.in_top4/self.n:.3f} "
                f"順序一致={b} 形勢一致={self.v/self.n:.3f} "
                f"後悔={50*self.regret/self.n:.2f}pt "
                f"大悪手率(10pt以上)={self.bl10/self.n:.3f} "
                f"大悪手率(20pt以上)={self.bl20/self.n:.3f} "
                f"順位相関={spr} "
                f"値の偏り={self.verr/self.n:+.3f} "
                f"値の絶対誤差={self.vabs/self.n:.3f} "
                f"値の傾き={sls}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True,
                    help="SingleNet state_dict (.h5) または ONNX (.onnx)")
    ap.add_argument("--labels", required=True, help="本ラベル jsonl")
    ap.add_argument("--cross", default=None, help="照合ラベル jsonl (不安定印用)")
    ap.add_argument("--json", default=None, help="結果 JSON の出力先")
    ap.add_argument("--batch", type=int, default=1024)
    ap.add_argument("--value-threshold", type=float, default=0.2,
                    help="V55 のモデル側カテゴリ閾値")
    ap.add_argument("--cp-scale", type=float, default=0.00368208,
                    help="cp -> 勝率変換の logistic 係数 (Lichess 式)")
    ap.add_argument("--device", default=None)
    ap.add_argument("--feat-channels", type=int, default=42, choices=[42, 84],
                    help="入力チャネル数 (42=従来, 84=利き特徴つき。.onnx では形状から自動判定)")
    ap.add_argument("--blocks", type=int, default=3,
                    help="SingleNet のブロック数 (.h5 読込時、学習時と一致させる)")
    ap.add_argument("--channels", type=int, default=192)
    ap.add_argument("--fcl", type=int, default=256)
    args = ap.parse_args()
    global FEAT_CHANNELS
    FEAT_CHANNELS = args.feat_channels

    device = args.device or ("cuda" if torch.cuda.is_available() else "cpu")
    labels = [json.loads(l) for l in open(args.labels) if l.strip()]
    cross_best = {}
    if args.cross:
        for l in open(args.cross):
            if l.strip():
                r = json.loads(l)
                cross_best[r["sfen"]] = r["best"]

    if args.model.endswith(".onnx"):
        import onnxruntime as ort

        class OrtModel:
            def __init__(self, path):
                self.sess = ort.InferenceSession(
                    path, providers=["CUDAExecutionProvider",
                                     "CPUExecutionProvider"])
                print(f"ONNXプロバイダ: {self.sess.get_providers()}",
                      flush=True)
                self.iname = self.sess.get_inputs()[0].name
                # 入力チャネル数 (42 or 84) を ONNX 形状から自動判定
                global FEAT_CHANNELS
                shape = self.sess.get_inputs()[0].shape
                if len(shape) == 4 and isinstance(shape[1], int):
                    FEAT_CHANNELS = shape[1]
                print(f"入力チャネル数: {FEAT_CHANNELS}", flush=True)

            def to(self, *a, **k):
                return self

            def eval(self):
                return self

            def __call__(self, x):
                y = self.sess.run(
                    None, {self.iname: x.detach().cpu().numpy()})[0]
                return torch.from_numpy(y)

        model = OrtModel(args.model)
        device = "cpu"
    else:
        model = SingleNet(blocks=args.blocks, channels=args.channels,
                          in_channels=args.feat_channels,
                          fcl=args.fcl)
        model.load_state_dict(torch.load(args.model, map_location="cpu",
                                         weights_only=True))
        model.to(device).eval()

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
            print(f"特徴量: {i+1}/{len(labels)}", flush=True)
    print(f"局面数: {len(positions)} (スキップ {skipped}), "
          f"特徴量: {len(feats)}", flush=True)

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

        # --- v3 追加指標 ---
        top_score = dict(top)
        es_best = win_es(best_score, args.cp_scale)
        if argmax_mv in top_score:
            chosen_score = top_score[argmax_mv]
        elif top:
            chosen_score = min(sc for _, sc in top)  # 下限としての代用
        else:
            chosen_score = best_score
        regret = max(0.0, es_best - win_es(chosen_score, args.cp_scale))
        regret_pt = 50.0 * regret
        spr_moves = [(sc, model_val[mv]) for mv, sc in tt if mv in model_val]
        spr = spearman([x for x, _ in spr_moves], [y for _, y in spr_moves])
        verr = float(v_root) - es_best

        results.append({
            "sfen": rec["sfen"], "a": a, "ae": ae, "in_top4": in_top4,
            "b_pairs": b_pairs, "b_ok": b_ok, "v": 1 if lab_cat == mod_cat else 0,
            "regret": regret, "bl10": 1 if regret_pt >= 10 else 0,
            "bl20": 1 if regret_pt >= 20 else 0, "spear": spr,
            "verr": verr, "vabs": abs(verr),
            "v_root": float(v_root), "es": es_best,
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

    print(f"モデル: {args.model}  ラベル: {args.labels}  デバイス: {device}")
    overall = aggregate(results, "全体")
    if args.cross:
        aggregate([r for r in results if not r["unstable"]],
                  "全体 (安定のみ)")
    print("-- 評価帯域 --")
    for b in ["contested", "slight", "advantage", "decided"]:
        aggregate([r for r in results if r["band"] == b], BAND_JA[b])
    print("-- 手数帯域 --")
    for _, _, name in PLY_BANDS:
        aggregate([r for r in results if r["ply_band"] == name], name)
    print("-- 手番 --")
    for t in ["sente", "gote"]:
        aggregate([r for r in results if r["turn"] == t], TURN_JA[t])
    if args.cross:
        un = [r for r in results if r["unstable"]]
        st = [r for r in results if not r["unstable"]]
        print(f"-- ラベルの安定性 (不安定: {len(un)}件) --")
        aggregate(st, "安定のみ")
        aggregate(un, "不安定のみ")

    if args.json:
        def pack(acc):
            return {"n": acc.n,
                    "A55": acc.a / acc.n if acc.n else None,
                    "A55e": acc.ae / acc.n if acc.n else None,
                    "top4": acc.in_top4 / acc.n if acc.n else None,
                    "B55": acc.b_ok / acc.b_pairs if acc.b_pairs else None,
                    "B55_pairs": acc.b_pairs,
                    "V55": acc.v / acc.n if acc.n else None,
                    "RGT_pt": 50 * acc.regret / acc.n if acc.n else None,
                    "B10": acc.bl10 / acc.n if acc.n else None,
                    "B20": acc.bl20 / acc.n if acc.n else None,
                    "SPR": acc.spr / acc.spr_n if acc.spr_n else None,
                    "SPR_n": acc.spr_n,
                    "Vbias": acc.verr / acc.n if acc.n else None,
                    "Vmae": acc.vabs / acc.n if acc.n else None,
                    "Vslope": acc.slope()}
        def pack_rs(rs):
            acc = Acc()
            for r in rs: acc.add(r)
            return pack(acc)
        out = {"model": args.model, "labels": args.labels,
               "overall": pack(overall),
               "bands": {b: pack_rs([r for r in results if r["band"] == b])
                         for b in ["contested", "slight", "advantage",
                                   "decided"]}}
        if args.cross:
            out["stability"] = {
                "stable": pack_rs([r for r in results if not r["unstable"]]),
                "unstable": pack_rs([r for r in results if r["unstable"]])}
        with open(args.json, "w") as f:
            json.dump(out, f, indent=1)
        print(f"{args.json} を出力しました")


if __name__ == "__main__":
    main()
