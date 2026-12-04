# 最小の学習スクリプト (55将棋用, 2026-11-26 v1 / 2026-11-28 v2 / 2026-11-29 v3 / 2026-11-29 v4)
# data/selfplay_*.json のレコード {p: SFEN, s: 探索値, r: 結果, d: 深さ(任意)}
# を読み、どうぶつ版 train_arm.py と同じ損失
#   loss = lam * Σ(out - s)^2 + (1 - lam) * Σ(mask * (out - r)^2)
# で SingleNet を学習し、model/best_single.h5 と best_single.onnx を出す。
# 既定では引き分け局のレコード (r == 0) を除外する (どうぶつ側の
# 運用方針と同じ)。--include-drawn で含められる。
# 実験用の本格的なハーネス (シード管理・世代管理) は別途用意すること。
#
# v2 の変更点 (木学習対応):
#   --tree を付けると r == -99 (結果なし) のレコードを除外せずに読み、
#   そのレコードでは r 項をマスク (mask=0) して s のみを教師とする。
#   木学習 (USE_DESCENT=true) のデータは全レコードが r=-99 なので、
#   木データの学習には --tree が必須 (どうぶつ版 train_arm.py の
#   木学習 arm と同じ方式)。引き分け局の判定は結果が無いため
#   木データでは行えない (55 の自己対局では引き分けは発生していない)。
#
# v3 の変更点 (局面数を揃えた比較用):
#   --max-records N を付けると、読み込んだレコードを --seed (既定 0) で
#   シャッフルして先頭 N 件だけを使う。深さ制限あり/なしの比較で
#   学習局面数 (= 勾配ステップ数) を揃えるためのもの。サブサンプルは
#   元データの深さ分布をそのまま保つ。
#
# v4 の変更点 (アンカー混合):
#   --anchor-frac F (0 < F) を --max-depth と併用すると、深さ制限で
#   外れたレコードのうち |s| >= --anchor-min-abs-s (既定 0.99) の
#   「分かりきった局面」を、制限内レコード数の F 倍だけ抽出して混ぜる。
#   分かりきった局面を少量だけ保持して忘却を防げるかを見るための実験用。
#   抽出は --seed で決定的に行う。
#
# 使い方:
#   python3 train_network.py [--epochs 20] [--lam 0.5] [--init model/best_single.h5]
#                            [--blocks 3] [--channels 192] [--batch-size 256]
#                            [--max-depth N] [--data-glob 'data/selfplay_*.json']
#                            [--tree]
import argparse
import glob
import json
import os
import random
import time

import numpy as np
import torch
import torch.optim as optim
from torch.utils.data import DataLoader, Dataset

from game import State
from single_network import DN_INPUT_SHAPE, SingleNet


def load_records(pattern, include_drawn, max_depth, tree, anchor_min_abs_s=0.99):
    records = []
    anchor_pool = []
    for path in sorted(glob.glob(pattern)):
        with open(path) as f:
            data = json.load(f)
        for rec in data:
            r = rec.get("r", -99)
            if r == -99 and not tree:
                continue
            if not include_drawn and r == 0:
                continue
            # r_mask: 結果なし (r == -99) のレコードでは r 項を使わない
            r_mask = 0.0 if r == -99 else 1.0
            row = (rec["p"], float(rec["s"]), float(r), r_mask)
            if max_depth is not None and "d" in rec and rec["d"] > max_depth:
                # 深さ制限で外れるレコードのうち、分かりきった局面は
                # アンカー候補として別に溜める
                if abs(float(rec["s"])) >= anchor_min_abs_s:
                    anchor_pool.append(row)
                continue
            records.append(row)
    return records, anchor_pool


class SfenDataset(Dataset):
    def __init__(self, rows):
        self.rows = rows

    def __getitem__(self, index):
        p, s, r, r_mask = self.rows[index]
        state = State.from_sfen(p)
        file, rank, channel = DN_INPUT_SHAPE
        feature = np.array(state.feature()).reshape(channel, file, rank)
        return feature, s, r, r_mask

    def __len__(self):
        return len(self.rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--lam", type=float, default=0.5)
    ap.add_argument("--init", default=None, help="初期化に使う state_dict (なければランダム初期化)")
    ap.add_argument("--blocks", type=int, default=3)
    ap.add_argument("--channels", type=int, default=192)
    ap.add_argument("--fcl", type=int, default=256)
    ap.add_argument("--batch-size", type=int, default=256)
    ap.add_argument("--lr", type=float, default=0.0001)
    ap.add_argument("--weight-decay", type=float, default=0.00001)
    ap.add_argument("--include-drawn", action="store_true")
    ap.add_argument("--max-depth", type=int, default=None)
    ap.add_argument("--max-records", type=int, default=None,
                    help="読み込み後にこの件数まで間引く (局面数を揃えた比較用)")
    ap.add_argument("--anchor-frac", type=float, default=0.0,
                    help="深さ制限で外れた分かりきった局面を、制限内件数のこの割合だけ混ぜる")
    ap.add_argument("--anchor-min-abs-s", type=float, default=0.99,
                    help="アンカーとみなす |s| の下限")
    ap.add_argument("--seed", type=int, default=0,
                    help="--max-records / --anchor-frac の抽出用シード")
    ap.add_argument("--tree", action="store_true",
                    help="木学習モード: r=-99 のレコードを残し r 項をマスクする")
    ap.add_argument("--data-glob", default="data/selfplay_*.json")
    ap.add_argument("--out-dir", default="model")
    args = ap.parse_args()

    print("train_network.py 2026-11-29 v4 (--tree + --max-records + --anchor-frac)")
    records, anchor_pool = load_records(args.data_glob, args.include_drawn,
                                        args.max_depth, args.tree,
                                        args.anchor_min_abs_s)
    print(f"records: {len(records):,}")
    if args.anchor_frac > 0:
        n_anchor = min(int(len(records) * args.anchor_frac), len(anchor_pool))
        anchors = random.Random(args.seed + 1).sample(anchor_pool, n_anchor)
        records = records + anchors
        random.Random(args.seed + 2).shuffle(records)
        print(f"anchors: added {n_anchor:,} decided positions "
              f"(|s|>={args.anchor_min_abs_s}, pool {len(anchor_pool):,}) "
              f"-> total {len(records):,}")
    if args.max_records is not None and len(records) > args.max_records:
        random.Random(args.seed).shuffle(records)
        records = records[:args.max_records]
        print(f"subsampled to {len(records):,} records (seed={args.seed})")
    if not records:
        raise SystemExit("no records to train on")

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = SingleNet(blocks=args.blocks, channels=args.channels, fcl=args.fcl)
    if args.init:
        model.load_state_dict(torch.load(args.init, map_location="cpu", weights_only=True))
        print(f"init from {args.init}")
    model = model.to(device)
    optimizer = optim.AdamW(model.parameters(), lr=args.lr, weight_decay=args.weight_decay)

    dataloader = DataLoader(SfenDataset(records), batch_size=args.batch_size, shuffle=True)
    start = time.time()
    avg_loss = None
    for epoch in range(args.epochs):
        sum_loss = 0.0
        sum_num = 0
        for x, y_s, y_r, r_mask in dataloader:
            model.train()
            x = x.float().to(device)
            y_s = y_s.float().to(device)
            y_r = y_r.float().to(device)
            r_mask = r_mask.float().to(device)
            optimizer.zero_grad()
            outputs = torch.squeeze(model(x))
            loss = (args.lam * torch.sum((outputs - y_s) ** 2)
                    + (1 - args.lam) * torch.sum(r_mask * (outputs - y_r) ** 2))
            loss.backward()
            optimizer.step()
            sum_loss += loss.item()
            sum_num += 1
        avg_loss = sum_loss / max(sum_num, 1)
        print(f"epoch:{epoch} avg loss:{avg_loss:.4f} sec:{int(time.time() - start)}")

    os.makedirs(args.out_dir, exist_ok=True)
    h5 = os.path.join(args.out_dir, "best_single.h5")
    torch.save(model.state_dict(), h5)
    print(f"saved: {h5}")

    # ONNX へも書き出す (C++ 側の入力契約: input (N,42,5,5) -> value (N,1))
    model_cpu = model.to("cpu")
    model_cpu.eval()
    dummy = torch.zeros(1, DN_INPUT_SHAPE[2], DN_INPUT_SHAPE[0], DN_INPUT_SHAPE[1],
                        dtype=torch.float32)
    onnx_path = os.path.join(args.out_dir, "best_single.onnx")
    torch.onnx.export(
        model_cpu, dummy, onnx_path, export_params=True, opset_version=17,
        do_constant_folding=True, input_names=["input"], output_names=["value"],
        dynamic_axes={"input": {0: "batch"}, "value": {0: "batch"}},
    )
    print(f"saved: {onnx_path}")


if __name__ == "__main__":
    main()
