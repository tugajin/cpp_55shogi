# 学習バグ切り分け診断 (55将棋用, 2026-12-14 v1)
# 蒸留モデルの誤差を「学習モード」と「推論モード」で比べ、
# BatchNorm の統計ずれが監査結果を悪くしていないかを確認する。
# あわせて BN 統計を再計算 (recalibration) した後の誤差も測る。
#
# 使い方 (learn/ で):
#   python3 -u check_train_bug.py --model out_distill_b10/best_single.h5 \
#       --data-glob 'pool_distill/*.json' --blocks 10 --channels 192
#
# 読み方:
#   - 推論モードの MSE が学習モードより大きく悪ければ BN 統計ずれが疑わしい。
#     再計算後に改善すれば確定。その場合は学習側の対策 (BN 統計の再計算を
#     保存前に行う、など) が効く。
#   - 両モードとも同程度に悪ければ、バグではなく学習不足・データ不足。
#   - 学習データでの MSE が小さいのに監査が悪い場合は、過学習か
#     監査局面との分布のずれ。
import argparse
import glob
import json
import random

import numpy as np
import torch

from game import State
from single_network import DN_INPUT_SHAPE, SingleNet


def load_sample(pattern, n, seed):
    records = []
    for path in sorted(glob.glob(pattern)):
        with open(path) as f:
            records.extend(json.load(f))
        if len(records) >= n * 4:
            break
    random.Random(seed).shuffle(records)
    return records[:n]


def make_features(records, feat_channels):
    file, rank, _ = DN_INPUT_SHAPE
    feats = np.empty((len(records), feat_channels, file, rank), dtype=np.float32)
    for i, rec in enumerate(records):
        state = State.from_sfen(rec["p"])
        feature = np.array(state.feature()).reshape(-1, file, rank)
        feats[i] = feature[:feat_channels]
    targets = np.array([float(rec["s"]) for rec in records], dtype=np.float32)
    return feats, targets


@torch.no_grad()
def mse(model, feats, targets, device, batch=256):
    model.eval()
    total = 0.0
    for i in range(0, len(feats), batch):
        x = torch.tensor(feats[i:i + batch]).to(device)
        out = torch.squeeze(model(x)).cpu().numpy()
        total += float(np.sum((out - targets[i:i + batch]) ** 2))
    return total / len(feats)


@torch.no_grad()
def mse_train_mode(model, feats, targets, device, batch=256):
    # 学習モード (バッチ統計使用)。BN の running 統計は更新しないよう
    # momentum を一時的に 0 にする。
    bns = [m for m in model.modules() if isinstance(m, torch.nn.BatchNorm2d)]
    saved = [bn.momentum for bn in bns]
    for bn in bns:
        bn.momentum = 0.0
    model.train()
    total = 0.0
    for i in range(0, len(feats), batch):
        x = torch.tensor(feats[i:i + batch]).to(device)
        out = torch.squeeze(model(x)).cpu().numpy()
        total += float(np.sum((out - targets[i:i + batch]) ** 2))
    for bn, mom in zip(bns, saved):
        bn.momentum = mom
    model.eval()
    return total / len(feats)


@torch.no_grad()
def recalibrate_bn(model, feats, device, batch=256):
    # BN の running 統計をリセットし、学習モードでデータを流して再計算する。
    bns = [m for m in model.modules() if isinstance(m, torch.nn.BatchNorm2d)]
    for bn in bns:
        bn.reset_running_stats()
        bn.momentum = None  # 累積平均
    model.train()
    for i in range(0, len(feats), batch):
        x = torch.tensor(feats[i:i + batch]).to(device)
        model(x)
    model.eval()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="best_single.h5 のパス")
    ap.add_argument("--data-glob", default="pool_distill/*.json")
    ap.add_argument("--blocks", type=int, default=10)
    ap.add_argument("--channels", type=int, default=192)
    ap.add_argument("--fcl", type=int, default=256)
    ap.add_argument("--feat-channels", type=int, default=42, choices=[42, 84])
    ap.add_argument("--n", type=int, default=20000, help="評価に使う局面数")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    print("check_train_bug.py 2026-12-14 v1")
    records = load_sample(args.data_glob, args.n, args.seed)
    print(f"records: {len(records):,}")
    feats, targets = make_features(records, args.feat_channels)
    print(f"target s: mean={targets.mean():.4f} std={targets.std():.4f} "
          f"mean|s|={np.abs(targets).mean():.4f}")

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = SingleNet(blocks=args.blocks, channels=args.channels, fcl=args.fcl,
                      in_channels=args.feat_channels)
    model.load_state_dict(torch.load(args.model, map_location="cpu", weights_only=True))
    model = model.to(device)

    print(f"MSE 推論モード           : {mse(model, feats, targets, device):.5f}")
    print(f"MSE 学習モード(バッチ統計): {mse_train_mode(model, feats, targets, device):.5f}")
    recalibrate_bn(model, feats, device)
    print(f"MSE BN再計算後の推論モード: {mse(model, feats, targets, device):.5f}")
    print(f"参考: s=0 と予測した場合の MSE: {float(np.mean(targets ** 2)):.5f}")


if __name__ == "__main__":
    main()
