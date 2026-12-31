# po 別後悔の測定 (2026-12-21 v2: ONNX外部データ対応)
#
# 監査ラベル (Fairy 800k nodes, MultiPV=4) の局面に対して、エンジンの
# probe モード (UBFM 探索、epsilon=0) を po 別に回し、選んだ手の後悔を
# 計算する。素のネットの後悔 (audit_fairy.py) に対して、探索込みで
# 後悔がどう下がるか (後悔-po 曲線) を測るためのもの。
# 局面の抽出は fairy_equiv/measure.py と同じ (25 局面ごとに 1 つ = 600 局面)
# なので、Fairy のノード数-後悔曲線と直接並べられる。
#
# 使い方 (learn/ で実行):
#   python3 audit_po.py --engine ../ai/cpp_55shogi \
#       --model ../ai/model/best_single.onnx \
#       --labels fairy_labels_v2.jsonl [--po 10,30,50,100,200] \
#       [--sample-every 25] [--json audit_po_poolC.json]
#
# --model を省略すると、エンジンはカレントディレクトリで実行され、
# ./model/best_single.onnx を読む (通常の probe と同じ)。
# --model 指定時は一時ディレクトリに model/best_single.onnx の
# シンボリックリンクを作ってそこで実行する。
#
# 後悔の定義は audit_fairy.py v3 と同じ:
#   ES(cp) = tanh(0.5 * 0.00368208 * clip(cp, -5000, 5000))
#   後悔 = ES(最善手) - ES(選んだ手)、勝率ポイント (x50) で表示。
# 選んだ手が Fairy の MultiPV (上位4手) に無い場合は最下位ラインで
# 代用するので、後悔は下限値になる (audit_fairy.py と同じ扱い)。
#
# probe 出力は子局面 SFEN しか返さないため、指し手は親子 SFEN の差分から
# 復元する (gamelibs 不要)。復元ロジックは --selftest で検証できる:
# ラベルの最善手を局面に適用して子 SFEN を作り、差分復元が元の手を
# 返すかを全件確認する。
import argparse, json, math, os, subprocess, sys, tempfile

CP_SCALE = 0.00368208

def score_num(score):
    kind, v = score
    return float(v) if kind == "cp" else (100000.0 if v > 0 else -100000.0) - v

def win_es(cp):
    x = CP_SCALE * max(-5000.0, min(5000.0, cp))
    return math.tanh(0.5 * x)

# --- SFEN 差分から指し手 (Fairy 表記) を復元する ---
# Fairy 座標: ファイル a-e は SFEN 盤面の左から右、ランク 5-1 は上から下。
# (audit_fairy.py の sq_to_coord と一致。例: 左上のマスが a5、右下が e1。)

def parse_board(board_str):
    # 戻り値: 5x5 リスト (行=上から、列=左から)。要素は "+R" / "p" / None。
    rows = []
    for row_str in board_str.split("/"):
        row = []
        i = 0
        while i < len(row_str):
            c = row_str[i]
            if c.isdigit():
                row.extend([None] * int(c))
                i += 1
            elif c == "+":
                row.append("+" + row_str[i + 1])
                i += 2
            else:
                row.append(c)
                i += 1
        rows.append(row)
    return rows

def coord(r, c):
    return chr(ord("a") + c) + str(5 - r)

def move_from_diff(parent_sfen, child_sfen):
    """親子 SFEN の差分から Fairy 表記の指し手を復元する。失敗時は None。"""
    p_board = parse_board(parent_sfen.split()[0])
    c_board = parse_board(child_sfen.split()[0])
    diffs = []
    for r in range(5):
        for c in range(5):
            if p_board[r][c] != c_board[r][c]:
                diffs.append((r, c, p_board[r][c], c_board[r][c]))
    if len(diffs) == 1:
        # 打ち手: 空きマスに駒が現れる
        r, c, before, after = diffs[0]
        if before is None and after is not None and not after.startswith("+"):
            return f"{after.upper()}@{coord(r, c)}"
        return None
    if len(diffs) == 2:
        # 移動: 移動元は空になり、移動先が変わる
        src = [d for d in diffs if d[3] is None]
        dst = [d for d in diffs if d[3] is not None]
        if len(src) == 1 and len(dst) == 1:
            sr, sc, s_before, _ = src[0]
            dr, dc, d_before, d_after = dst[0]
            if s_before is None:
                return None
            mv = coord(sr, sc) + coord(dr, dc)
            # 成り: 移動先の駒に + が付き、移動元には無かった
            if d_after.startswith("+") and not s_before.startswith("+"):
                mv += "+"
            return mv
    return None

def apply_fairy_move(sfen, mv):
    """selftest 用: Fairy 表記の手を局面に適用して子盤面文字列を作る。"""
    board = parse_board(sfen.split()[0])
    turn = sfen.split()[1]
    def rc(sq):
        return 5 - int(sq[1]), ord(sq[0]) - ord("a")
    if "@" in mv:
        piece, sq = mv.split("@")
        r, c = rc(sq)
        board[r][c] = piece if turn == "b" else piece.lower()
    else:
        sr, sc = rc(mv[0:2])
        dr, dc = rc(mv[2:4])
        piece = board[sr][sc]
        board[sr][sc] = None
        if mv.endswith("+") and not piece.startswith("+"):
            piece = "+" + piece
        board[dr][dc] = piece
    rows = []
    for row in board:
        out = ""
        empty = 0
        for cell in row:
            if cell is None:
                empty += 1
            else:
                if empty:
                    out += str(empty); empty = 0
                out += cell
        if empty:
            out += str(empty)
        rows.append(out)
    return "/".join(rows) + " x - 1"

def selftest(labels):
    ok = 0; ng = []
    for rec in labels:
        child = apply_fairy_move(rec["sfen"], rec["best"])
        got = move_from_diff(rec["sfen"], child)
        if got == rec["best"]:
            ok += 1
        else:
            ng.append((rec["sfen"], rec["best"], got))
    print(f"selftest: {ok}/{len(labels)} ok")
    for sfen, want, got in ng[:10]:
        print(f"  NG {sfen} want={want} got={got}")
    return len(ng) == 0

def take_sfen(tokens, i):
    """tokens[i:] から SFEN 1 つ分を取り出し、(sfen, 次のindex) を返す。"""
    start = i
    i += 2  # 盤面、手番
    if tokens[i] != "-":
        i += 1  # 持ち駒
    if tokens[i] != "-":
        raise ValueError("SFEN format")
    i += 2  # "-"、手数
    return " ".join(tokens[start:i]), i

def run_probe(engine, model, sfen_path, po):
    """エンジンの probe を 1 回実行し、{親SFEN: 子SFEN} と mean_leaves を返す。"""
    if model:
        tmp = tempfile.mkdtemp(prefix="audit_po_")
        os.makedirs(os.path.join(tmp, "model"))
        os.symlink(os.path.abspath(model),
                   os.path.join(tmp, "model", "best_single.onnx"))
        # ONNX外部データ (best_single.onnx.data) がある場合は一緒にリンクする。
        # これが無いとエンジンが重みを読めない (2026-12-21 distill45で確認)。
        data = os.path.abspath(model) + ".data"
        if os.path.exists(data):
            os.symlink(data, os.path.join(tmp, "model",
                                          "best_single.onnx.data"))
        cwd = tmp
    else:
        cwd = None
    proc = subprocess.run(
        [os.path.abspath(engine), "probe", os.path.abspath(sfen_path), str(po)],
        cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout[-2000:] + proc.stderr[-2000:])
        raise RuntimeError(f"engine probe failed (po={po}, rc={proc.returncode})")
    children = {}
    mean_leaves = None
    for line in proc.stdout.splitlines():
        if line.startswith("PROBE "):
            # PROBE <親SFEN> <root_w> <子SFEN>
            # SFEN は "盤面 手番 [持ち駒] - 手数" で、持ち駒が無いと
            # 4 トークン、あると 5 トークンになる (ai/sfen.hpp out_sfen)。
            t = line.split()
            try:
                parent, i = take_sfen(t, 1)
                i += 1  # root_w を読み飛ばす
                child, i = take_sfen(t, i)
            except (IndexError, ValueError):
                continue
            children[parent] = child
        elif line.startswith("SEARCH_STATS"):
            for kv in line.split():
                if kv.startswith("mean_leaves="):
                    mean_leaves = float(kv.split("=", 1)[1])
    return children, mean_leaves

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default="./cpp_55shogi",
                    help="エンジンバイナリのパス")
    ap.add_argument("--model", default=None,
                    help="ONNX モデル (省略時は ./model/best_single.onnx)")
    ap.add_argument("--labels", required=True, help="監査ラベル jsonl")
    ap.add_argument("--po", default="10,30,50,100,200",
                    help="測る po のリスト (カンマ区切り)")
    ap.add_argument("--sample-every", type=int, default=25,
                    help="何局面ごとに 1 つ抽出するか (既定 25 = 600 局面)")
    ap.add_argument("--json", default=None, help="結果 JSON の出力先")
    ap.add_argument("--selftest", action="store_true",
                    help="指し手復元ロジックの検証だけ行う")
    args = ap.parse_args()

    labels = [json.loads(l) for l in open(args.labels) if l.strip()]
    if args.selftest:
        sys.exit(0 if selftest(labels) else 1)

    positions = [rec for i, rec in enumerate(labels)
                 if i % args.sample_every == 0]
    print(f"positions: {len(positions)} (sample-every={args.sample_every})",
          flush=True)

    with tempfile.NamedTemporaryFile("w", suffix=".sfen", delete=False) as f:
        for rec in positions:
            f.write(rec["sfen"] + "\n")
        sfen_path = f.name

    results = {}
    print(f"{'po':>5} {'mean_leaves':>11} {'後悔':>7} {'接戦の後悔':>10} "
          f"{'最善手一致':>10} {'大悪手率10':>10} {'大悪手率20':>10} {'n':>5}")
    for po in [int(x) for x in args.po.split(",") if x.strip()]:
        children, mean_leaves = run_probe(args.engine, args.model,
                                          sfen_path, po)
        total = 0.0; agree = 0; n = 0; unresolved = 0
        c_total = 0.0; c_n = 0
        b10 = 0; b20 = 0
        for rec in positions:
            child = children.get(rec["sfen"])
            if child is None:
                unresolved += 1
                continue
            mv = move_from_diff(rec["sfen"], child)
            if mv is None:
                unresolved += 1
                continue
            top = {}
            for l in rec["lines"]:
                if l["move"] not in top:
                    top[l["move"]] = score_num(l["score"])
            best_score = max(top.values())
            chosen = top.get(mv, min(top.values()))
            regret = max(0.0, 50.0 * (win_es(best_score) - win_es(chosen)))
            total += regret
            agree += 1 if mv == rec["best"] else 0
            b10 += 1 if regret >= 10 else 0
            b20 += 1 if regret >= 20 else 0
            n += 1
            if abs(best_score) <= 200:
                c_total += regret; c_n += 1
        r = {
            "po": po, "mean_leaves": mean_leaves, "n": n,
            "unresolved": unresolved,
            "regret": total / n if n else None,
            "regret_contested": c_total / c_n if c_n else None,
            "n_contested": c_n,
            "best_agree": agree / n if n else None,
            "blunder10": b10 / n if n else None,
            "blunder20": b20 / n if n else None,
        }
        results[str(po)] = r
        print(f"{po:>5} {mean_leaves if mean_leaves is not None else -1:>11.1f} "
              f"{r['regret']:>6.2f}pt {r['regret_contested']:>9.2f}pt "
              f"{r['best_agree']:>10.3f} {r['blunder10']:>10.3f} "
              f"{r['blunder20']:>10.3f} {n:>5}"
              + (f"  (unresolved {unresolved})" if unresolved else ""),
              flush=True)

    if args.json:
        out = {"engine": args.engine, "model": args.model,
               "labels": args.labels, "sample_every": args.sample_every,
               "results": results}
        with open(args.json, "w") as f:
            json.dump(out, f, indent=1, ensure_ascii=False)
        print(f"wrote {args.json}")

if __name__ == "__main__":
    main()
