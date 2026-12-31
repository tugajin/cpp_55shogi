# 最小の学習スクリプト (55将棋用, 2026-11-26 v1 / 2026-11-28 v2 / 2026-11-29 v3 / 2026-11-29 v4 / 2026-12-04 v5 / 2026-12-05 v6 / 2026-12-12 v7 / 2026-12-13 v8)
# data/selfplay_*.json のレコード {p: SFEN, s: 探索値, r: 結果, d: 深さ(任意)}
# を読み、どうぶつ版 train_arm.py と同じ損失
#   loss = lam * Σ(out - s)^2 + (1 - lam) * Σ(mask * (out - r)^2)
# で SingleNet を学習し、model/best_single.h5 と best_single.onnx を出す。
# 既定では引き分け局のレコード (r == 0) を除外する (どうぶつ側の
# 運用方針と同じ)。--include-drawn で含められる。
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
# v5 の変更点 (再現性と学習量の統一):
#   --seed を学習全体のシードに拡張した。Python random / NumPy /
#   PyTorch / CUDA の乱数と DataLoader のシャッフルを --seed で固定
#   する (v4 までは抽出専用で、初期重みと学習順序は実行ごとに変わって
#   いた)。アンカー抽出・間引きは従来どおり seed 由来の専用 Random を
#   使うので、抽出結果は v4 と変わらない。
#   --max-steps N を追加: エポック数ではなく最適化ステップ数で学習を
#   打ち切れる。データ件数の異なる条件同士で学習量 (更新回数) を
#   厳密に揃えるためのもの。未指定なら従来どおりエポック数が支配する。
#   なお CUDA の一部の演算はシードを固定してもビット単位では
#   非決定的なことがある (完全な再現までは保証しない)。
#
# v6 の変更点 (値フィルタ, 値フィルタ実験用):
#   --max-abs-s X を追加: |s| >= X のレコードを学習対象から外す
#   (境界は含まない: 残るのは |s| < X のレコードだけ)。深さ制限とは
#   独立に効くので、--max-depth と併用すれば「深さ≤1 かつ |s|<X」、
#   深さ制限なしで使えば「全深さ かつ |s|<X」になる。値フィルタで
#   外れたレコードはアンカー候補にも入れない (決着局面を混ぜ戻さ
#   ないため)。外れた件数は読み込み時に dropped by max-abs-s と
#   して表示する。未指定なら v5 と同じ読み込み結果になる。
#
# v7 の変更点 (大規模プールでのメモリ対策):
#   acc4 プール (865万件) で num_workers=16 の DataLoader が
#   ワーカーごとにデータセットを複製してメモリを圧迫し、PC が
#   フリーズした (2026-12-12)。対策として、レコードをタプルの
#   リストではなく SFEN の連結バイト列 + NumPy 配列で保持し
#   (ワーカー間で共有され複製が起きにくい)、--num-workers で
#   ワーカー数を指定できるようにした (既定 4)。
#
# v8 の変更点 (利き特徴):
#   --feat-channels 84 で利き特徴つき84ch入力で学習する (既定42)。
#   gamelibs の feature() は常に84ch返し、先頭42chが従来特徴。
#   42ch学習では先頭42chだけを使うので、同じ gamelibs で両条件を
#   学習でき、差は利き特徴の有無だけになる。
#
# 使い方:
#   python3 train_network.py [--epochs 20] [--lam 0.5] [--init model/best_single.h5]
#                            [--blocks 3] [--channels 192] [--batch-size 256]
#                            [--max-depth N] [--data-glob 'data/selfplay_*.json']
#                            [--tree] [--seed 0] [--max-steps N]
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


def set_seed(seed):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def load_records(pattern, include_drawn, max_depth, tree, anchor_min_abs_s=0.99,
                 max_abs_s=None):
    records = []
    anchor_pool = []
    n_value_dropped = 0
    for path in sorted(glob.glob(pattern)):
        with open(path) as f:
            data = json.load(f)
        for rec in data:
            r = rec.get("r", -99)
            if r == -99 and not tree:
                continue
            if not include_drawn and r == 0:
                continue
            # 値フィルタ: |s| >= max_abs_s は決着側として丸ごと外す
            # (アンカー候補にも入れない)
            if max_abs_s is not None and abs(float(rec["s"])) >= max_abs_s:
                n_value_dropped += 1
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
    return records, anchor_pool, n_value_dropped


class SfenDataset(Dataset):
    # rows は (p, s, r, r_mask) のタプル列。保持形式はメモリ節約のため
    # SFEN 連結バイト列 + オフセット配列 + float32 配列に変換する。
    def __init__(self, rows, feat_channels=42):
        self.feat_channels = feat_channels
        blob = bytearray()
        offsets = np.empty(len(rows) + 1, dtype=np.int64)
        self.s_arr = np.empty(len(rows), dtype=np.float32)
        self.r_arr = np.empty(len(rows), dtype=np.float32)
        self.mask_arr = np.empty(len(rows), dtype=np.float32)
        for i, (p, s, r, r_mask) in enumerate(rows):
            offsets[i] = len(blob)
            blob += p.encode()
            self.s_arr[i] = s
            self.r_arr[i] = r
            self.mask_arr[i] = r_mask
        offsets[len(rows)] = len(blob)
        self.blob = bytes(blob)
        self.offsets = offsets

    def __getitem__(self, index):
        p = self.blob[self.offsets[index]:self.offsets[index + 1]].decode()
        state = State.from_sfen(p)
        file, rank, _ = DN_INPUT_SHAPE
        # feature() は84ch (利きつき)。先頭 feat_channels ch を使う
        feature = np.array(state.feature()).reshape(84, file, rank)
        feature = feature[:self.feat_channels]
        return feature, self.s_arr[index], self.r_arr[index], self.mask_arr[index]

    def __len__(self):
        return len(self.s_arr)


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
    ap.add_argument("--max-steps", type=int, default=None,
                    help="最適化ステップ数の上限 (データ件数の異なる条件で学習量を揃える用)")
    ap.add_argument("--anchor-frac", type=float, default=0.0,
                    help="深さ制限で外れた分かりきった局面を、制限内件数のこの割合だけ混ぜる")
    ap.add_argument("--anchor-min-abs-s", type=float, default=0.99,
                    help="アンカーとみなす |s| の下限")
    ap.add_argument("--max-abs-s", type=float, default=None,
                    help="この値以上の |s| のレコードを外す (残るのは |s| < この値)")
    ap.add_argument("--seed", type=int, default=0,
                    help="学習全体のシード (初期化・シャッフル・抽出)")
    ap.add_argument("--tree", action="store_true",
                    help="木学習モード: r=-99 のレコードを残し r 項をマスクする")
    ap.add_argument("--feat-channels", type=int, default=42, choices=[42, 84],
                    help="入力チャネル数 (42=従来, 84=利き特徴つき)")
    ap.add_argument("--num-workers", type=int, default=4,
                    help="DataLoader のワーカー数 (大規模プールでは増やしすぎるとメモリを圧迫する)")
    ap.add_argument("--data-glob", default="data/selfplay_*.json")
    ap.add_argument("--out-dir", default="model")
    args = ap.parse_args()

    print("train_network.py 2026-12-13 v8 (attack features, --feat-channels)")
    set_seed(args.seed)
    print(f"seed: {args.seed}")
    print(f"max-depth: {args.max_depth}  max-abs-s: {args.max_abs_s}  feat-channels: {args.feat_channels}")
    records, anchor_pool, n_value_dropped = load_records(
        args.data_glob, args.include_drawn, args.max_depth, args.tree,
        args.anchor_min_abs_s, args.max_abs_s)
    print(f"records: {len(records):,}")
    if args.max_abs_s is not None:
        print(f"dropped by max-abs-s (|s|>={args.max_abs_s}): {n_value_dropped:,}")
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
    model = SingleNet(blocks=args.blocks, channels=args.channels, fcl=args.fcl,
                      in_channels=args.feat_channels)
    if args.init:
        model.load_state_dict(torch.load(args.init, map_location="cpu", weights_only=True))
        print(f"init from {args.init}")
    model = model.to(device)
    optimizer = optim.AdamW(model.parameters(), lr=args.lr, weight_decay=args.weight_decay)

    dl_generator = torch.Generator()
    dl_generator.manual_seed(args.seed)
    dataset = SfenDataset(records, feat_channels=args.feat_channels)
    del records
    dataloader = DataLoader(dataset, batch_size=args.batch_size,
                            shuffle=True, generator=dl_generator,
                            num_workers=args.num_workers,
                            persistent_workers=args.num_workers > 0)
    start = time.time()
    avg_loss = None
    steps = 0
    stop = False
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
            steps += 1
            sum_loss += loss.item()
            sum_num += 1
            if args.max_steps is not None and steps >= args.max_steps:
                stop = True
                break
        avg_loss = sum_loss / max(sum_num, 1)
        print(f"epoch:{epoch} avg loss:{avg_loss:.4f} steps:{steps} sec:{int(time.time() - start)}")
        if stop:
            print(f"max-steps reached: {steps}")
            break
    print(f"total steps: {steps}")

    os.makedirs(args.out_dir, exist_ok=True)
    h5 = os.path.join(args.out_dir, "best_single.h5")
    torch.save(model.state_dict(), h5)
    print(f"saved: {h5}")

    # ONNX へも書き出す (C++ 側の入力契約: input (N,feat_channels,5,5) -> value (N,1))
    model_cpu = model.to("cpu")
    model_cpu.eval()
    dummy = torch.zeros(1, args.feat_channels, DN_INPUT_SHAPE[0], DN_INPUT_SHAPE[1],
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
