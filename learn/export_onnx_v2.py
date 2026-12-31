# ONNX 再書き出し (2026-12-21 v2)
#
# train_network.py の書き出しは新しい torch で dynamo exporter が既定になり、
# dynamic_axes が効かず reshape が batch=1 に固定されることがある
# (distill45 で確認: 入力 {77,200,5,5} を {1,5000} に reshape しようとして
# エンジンが落ちた)。ここでは旧 exporter (dynamo=False) を明示し、
# batch=1 と batch=8 の両方で torch との一致を検証する。
#
# 使い方 (learn/ で実行):
#   python3 export_onnx_v2.py --h5 model_distill45/best_single.h5 \
#       --out model_distill45/best_single_dyn.onnx \
#       --blocks 10 --channels 192 --in-channels 42
import argparse, sys, types

sys.modules.setdefault("game", types.ModuleType("game"))

import numpy as np
import torch

from single_network import SingleNet


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--h5", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--blocks", type=int, default=10)
    ap.add_argument("--channels", type=int, default=192)
    ap.add_argument("--in-channels", type=int, default=42)
    args = ap.parse_args()

    model = SingleNet(blocks=args.blocks, channels=args.channels,
                      in_channels=args.in_channels)
    state = torch.load(args.h5, map_location="cpu", weights_only=True)
    model.load_state_dict(state)
    model.eval()

    dummy = torch.zeros(1, args.in_channels, 5, 5, dtype=torch.float32)
    kwargs = dict(export_params=True, opset_version=17,
                  do_constant_folding=True, input_names=["input"],
                  output_names=["value"],
                  dynamic_axes={"input": {0: "batch"},
                                "value": {0: "batch"}})
    try:
        torch.onnx.export(model, dummy, args.out, dynamo=False, **kwargs)
    except TypeError:
        # dynamo 引数が無い古い torch では旧 exporter が既定
        torch.onnx.export(model, dummy, args.out, **kwargs)
    print(f"exported: {args.out}")

    import onnxruntime as ort
    rng = np.random.default_rng(0)
    for n in (1, 8, 77):
        test = rng.integers(0, 2, size=(n, args.in_channels, 5, 5)
                            ).astype(np.float32)
        with torch.no_grad():
            ref = model(torch.from_numpy(test)).numpy()
        sess = ort.InferenceSession(args.out,
                                    providers=["CPUExecutionProvider"])
        out = sess.run(None, {"input": test})[0]
        diff = float(np.max(np.abs(out - ref)))
        print(f"batch={n}: out shape={out.shape} max|diff|={diff:.3e}")
        assert out.shape == (n, 1) and diff < 1e-5
    print("OK: dynamic batch verified")


if __name__ == "__main__":
    main()
