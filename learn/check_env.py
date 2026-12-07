# check_env.py 2026-12-07 v3
# cpp_55shogi 学習環境の自己検証 + 簡易ベンチマーク。
# 検証: torch/CUDA の版本記録、gamelibs (平手の合法手=14、特徴量 42x5x5、
#       SFEN 往復)、SingleNet (blocks=10, channels=192) の前向き計算、
#       onnxruntime の有無とプロバイダ (v3 で追加。v1 では検査しておらず、
#       欠落したまま学習だけ通って対局で露見したため)。
# ベンチ: (A) ネットの fwd+bwd だけの samples/sec (GPU 側の天井)
#         (B) SFEN->特徴量変換の samples/sec (CPU 側の天井)
#       実学習は DataLoader (num_workers=0) で A と B を直列に通るため、
#       実効の上限は 1/(1/A + 1/B) と表示する。
# 使い方: python3 -u check_env.py [--bench-steps 20] [--batch-size 256]
import argparse
import sys
import time

VERSION = "check_env.py 2026-12-07 v3"
print(VERSION, flush=True)

EXPECTED_LEGAL = 14            # 平手の合法手 (2026-11-26 に実機で確認済み)
EXPECTED_FEATURE = (42, 5, 5)  # (channel, file, rank)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench-steps", type=int, default=20)
    ap.add_argument("--batch-size", type=int, default=256)
    args = ap.parse_args()

    import numpy as np
    import torch

    print(f"python: {sys.version.split()[0]}")
    print(f"torch: {torch.__version__} | torch CUDA: {torch.version.cuda}")
    cuda = torch.cuda.is_available()
    if cuda:
        name = torch.cuda.get_device_name(0)
        cap = torch.cuda.get_device_capability(0)
        print(f"GPU: {name} (sm_{cap[0]}{cap[1]})")
        device = torch.device("cuda")
    else:
        print("WARN: CUDA が使えません。CPU で検証だけ続行します (ベンチは参考値)")
        device = torch.device("cpu")

    # --- gamelibs / game.py の検証 ---
    from game import State, gen_sfen_list
    state = State()
    n_legal = len(state.legal_actions())
    assert n_legal == EXPECTED_LEGAL, f"legal moves {n_legal} != {EXPECTED_LEGAL}"
    sfen0 = state.sfen()
    rt = State.from_sfen(sfen0).sfen()
    assert rt == sfen0, f"SFEN roundtrip mismatch: {sfen0} -> {rt}"
    from single_network import DN_INPUT_SHAPE
    file, rank, channel = DN_INPUT_SHAPE
    feat = np.array(state.feature()).reshape(channel, file, rank)
    assert feat.shape == EXPECTED_FEATURE, f"feature shape {feat.shape} != {EXPECTED_FEATURE}"
    print(f"game: legal={n_legal} feature={feat.shape} sfen roundtrip OK ({sfen0})")

    # --- SingleNet の前向き計算 ---
    from single_network import SingleNet
    torch.manual_seed(0)
    net = SingleNet(blocks=10, channels=192).to(device)
    net.eval()
    with torch.no_grad():
        out = net(torch.zeros(2, channel, file, rank, device=device))
    assert out.shape == (2, 1), f"out shape {out.shape}"
    assert float(out.abs().max()) <= 1.0, "tanh output out of range"
    print("SingleNet(blocks=10, channels=192): out (2, 1) OK")

    # --- onnxruntime の確認 (エンジンの .so 供給源 + Python 側推論) ---
    # 学習だけなら無くても通るので、欠落は WARN に留める。ただし Pod で
    # エンジン (自己対局・対局) を使う場合は必須。
    try:
        import onnxruntime as ort
        providers = ort.get_available_providers()
        print(f"onnxruntime: {ort.__version__} providers={providers}")
        if cuda and "CUDAExecutionProvider" not in providers:
            print("WARN: CUDAExecutionProvider がありません "
                  "(onnxruntime-gpu 版が入っているか確認)")
    except ImportError:
        print("WARN: onnxruntime が入っていません "
              "(エンジン実行に必要。setup_env.sh v3 以降で導入されます)")

    # --- ベンチ A: ネット fwd+bwd (GPU 側の天井) ---
    net.train()
    opt = torch.optim.AdamW(net.parameters(), lr=1e-4, weight_decay=1e-5)
    x = torch.randn(args.batch_size, channel, file, rank, device=device)
    target = torch.zeros(args.batch_size, 1, device=device)
    steps = args.bench_steps if cuda else min(3, args.bench_steps)
    for _ in range(3):  # warmup
        opt.zero_grad()
        loss = (net(x) - target).pow(2).mean()
        loss.backward()
        opt.step()
    if cuda:
        torch.cuda.synchronize()
    t0 = time.perf_counter()
    for _ in range(steps):
        opt.zero_grad()
        loss = (net(x) - target).pow(2).mean()
        loss.backward()
        opt.step()
    if cuda:
        torch.cuda.synchronize()
    dt = time.perf_counter() - t0
    gpu_sps = steps * args.batch_size / dt
    print(f"bench A (net fwd+bwd, batch={args.batch_size}): {gpu_sps:,.0f} samples/sec")

    # --- ベンチ B: SFEN -> 特徴量 (CPU 側の天井) ---
    sfens = gen_sfen_list(300, seed=0)
    reps = 3
    t0 = time.perf_counter()
    for _ in range(reps):
        for s in sfens:
            st = State.from_sfen(s)
            np.array(st.feature()).reshape(channel, file, rank)
    dt = time.perf_counter() - t0
    feat_sps = reps * len(sfens) / dt
    print(f"bench B (SFEN->feature, single thread): {feat_sps:,.0f} samples/sec")

    eff = 1.0 / (1.0 / gpu_sps + 1.0 / feat_sps)
    print(f"実効上限の目安 (A,B 直列, num_workers=0): {eff:,.0f} samples/sec")
    print("比較用: 手元 (GTX 1050 Ti) の実学習は約 860 samples/sec (実験11 A腕)")
    print("CHECK PASS", flush=True)


if __name__ == "__main__":
    main()
