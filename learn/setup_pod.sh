#!/bin/sh
# setup_pod.sh 2026-12-07 v3
# RunPod Pod の全復旧を1回で済ませるスクリプト (2026-12-05 の実地手順を固定化)。
# 学習環境の用意 (setup_env.sh) に加えて、エンジン (./cpp_55shogi) が要る
# ONNX Runtime ライブラリの配置と CUDA EP の有効化まで行う。
#
# 配置場所: learn/ ディレクトリ (setup_env.sh と同じ場所)。
# 前提: プロジェクト一式が Volume disk 上 (例: /workspace) にあり、
#       learn/ の1つ上がプロジェクトルートであること。
#
# v3 の変更 (2026-12-07, 実験12 Pod での欠落を受けて):
#   - 前提として setup_env.sh v3 が onnxruntime-gpu を Python パッケージ
#     として導入する (v2 までは通常経路で入らず、エンジン実行時に露見した)
#   - (3) の .so の取り出し元を、導入済みパッケージの capi に変更
#     (パッケージが無い場合だけ従来の wheel 取得にフォールバック)
#   - (4) の CUDA EP 依存は、torch の依存として site-packages に入っている
#     nvidia-* を優先する (実験12 Pod で "GPU end" を確認した実構成)。
#     無い場合だけ --target で ort_pylibs に入れる
#   - (6) の env_gpu.sh に capi ディレクトリも含める
#
# やること:
#   (1) GPU の事前確認 — CUDA が使えないホスト (V100 等の Volta 世代 +
#       ドライバ 550 系では torch 2.8/cu129 が Error 803 で落ちる) を、
#       重い作業の前に弾く
#   (2) setup_env.sh の実行 (torch 再利用・gamelibs ビルド・検証。
#       onnxruntime-gpu の導入もここで済む)
#   (3) ONNX Runtime 1.20.0 のライブラリを導入済みパッケージの capi から
#       取り出し、<ルート>/onnxruntime-1.20.0/lib に配置 (Volume 側に置く
#       ので Pod を止めても残る)
#   (4) CUDA EP の依存 (nvidia-*-cu12) の場所を決める
#       (site-packages 優先、無ければ <ルート>/ort_pylibs に --target 導入)
#   (5) エンジンの RUNPATH (/home/tugajin/onnxruntime-1.20.0) へ
#       シンボリックリンクを張る (/home は container disk で消えるため、
#       再開のたびに張り直しが要る。本スクリプトの再実行で済む)
#   (6) LD_LIBRARY_PATH を設定する env_gpu.sh を learn/ に生成
#   (7) エンジンの起動確認 (モデルがあれば隔離ディレクトリで実行し、
#       "GPU end" が出るかを見る)
#
# 使い方:
#   sh setup_pod.sh          # 通常はこれだけ (冪等。再実行で復旧)
#   FORCE=1 sh setup_pod.sh  # CUDA が無くても止まらずに続ける (非推奨)
#
# Pod を stop して再開した後は、container disk 側 (pip の小物・/home の
# リンク) が消えているので、本スクリプトを再実行すれば復旧する。
# Volume 側の実体 (onnxruntime-1.20.0/, ort_pylibs/) は残っているため、
# ダウンロードは走らず速い。
set -eu

echo "setup_pod.sh 2026-12-07 v3 (RunPod full restore: learn env + engine GPU EP)"

ORT_VER="1.20.0"
LEARN_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
WS_ROOT=$(CDPATH= cd -- "$LEARN_DIR/.." && pwd)
cd "$LEARN_DIR"
echo "learn dir: $LEARN_DIR"
echo "project root: $WS_ROOT"

ORT_DIR="$WS_ROOT/onnxruntime-1.20.0"
ORT_LIB="$ORT_DIR/lib"
PYLIBS="$WS_ROOT/ort_pylibs"
LINK_DIR="/home/tugajin"

# --- 1. GPU の事前確認 ------------------------------------------------------
if command -v nvidia-smi >/dev/null 2>&1; then
    nvidia-smi --query-gpu=name,driver_version --format=csv,noheader || true
fi
CUDA_OK=$(python3 -c "import torch; print(1 if torch.cuda.is_available() else 0)" 2>/dev/null || echo 0)
if [ "$CUDA_OK" != "1" ]; then
    echo "ERROR: torch から CUDA が見えません。" >&2
    echo "V100 などの Volta 世代ホスト (ドライバ 550 系) では、テンプレートの" >&2
    echo "torch 2.8.0+cu129 が Error 803 で初期化に失敗します (実測済み)。" >&2
    echo "Pod を作り直し、Ampere 以降 (RTX 30xx / A4000 等) を選んでください。" >&2
    echo "どうしてもこのホストで続ける場合は FORCE=1 を付けて再実行してください。" >&2
    [ "${FORCE:-0}" = "1" ] || exit 1
    echo "WARN: FORCE=1 のため続行します"
fi

# --- 2. 学習環境 (onnxruntime-gpu の導入を含む) ------------------------------
sh "$LEARN_DIR/setup_env.sh"

# 導入済み onnxruntime パッケージの capi ディレクトリ (無ければ空)。
CAPI=$(python3 -c "import onnxruntime, os; print(os.path.join(os.path.dirname(onnxruntime.__file__), 'capi'))" 2>/dev/null || true)
echo "onnxruntime capi: ${CAPI:-not installed}"

# --- 3. ONNX Runtime ライブラリの配置 ---------------------------------------
mkdir -p "$ORT_LIB"
if [ ! -f "$ORT_LIB/libonnxruntime.so.$ORT_VER" ]; then
    if [ -n "$CAPI" ] && [ -f "$CAPI/libonnxruntime.so.$ORT_VER" ]; then
        echo "copying ORT libs from installed package: $CAPI"
        cp "$CAPI/libonnxruntime.so.$ORT_VER" \
           "$CAPI/libonnxruntime_providers_shared.so" \
           "$CAPI/libonnxruntime_providers_cuda.so" \
           "$ORT_LIB/"
    else
        echo "onnxruntime パッケージが無いため wheel を取得します ..."
        DL=/tmp/ortdl
        rm -rf "$DL"; mkdir -p "$DL"
        python3 -m pip download "onnxruntime-gpu==$ORT_VER" --no-deps -d "$DL"
        WHL=$(ls "$DL"/onnxruntime_gpu-*.whl | head -1)
        python3 -m zipfile -e "$WHL" "$DL/wheel"
        cp "$DL/wheel/onnxruntime/capi/libonnxruntime.so.$ORT_VER" \
           "$DL/wheel/onnxruntime/capi/libonnxruntime_providers_shared.so" \
           "$DL/wheel/onnxruntime/capi/libonnxruntime_providers_cuda.so" \
           "$ORT_LIB/"
    fi
    echo "placed ORT libs in $ORT_LIB"
else
    echo "ORT libs already present: $ORT_LIB"
fi
ln -sf "libonnxruntime.so.$ORT_VER" "$ORT_LIB/libonnxruntime.so.1"
ln -sf "libonnxruntime.so.1" "$ORT_LIB/libonnxruntime.so"

# --- 4. CUDA EP の依存ライブラリ --------------------------------------------
# torch の依存として site-packages に nvidia-* (cuDNN 等) が入っているのが
# 通常。その場合はそれを使う (実験12 Pod で GPU end を確認した構成)。
SITE_NV=$(python3 -c "
import glob, os, sysconfig
sp = sysconfig.get_paths().get('purelib', '')
dirs = sorted(glob.glob(os.path.join(sp, 'nvidia', '*', 'lib'))) if sp else []
print(':'.join(dirs))
" 2>/dev/null || true)
PYLIBS_NV="$PYLIBS/nvidia/cudnn/lib:$PYLIBS/nvidia/cublas/lib:$PYLIBS/nvidia/cuda_runtime/lib:$PYLIBS/nvidia/cufft/lib:$PYLIBS/nvidia/curand/lib:$PYLIBS/nvidia/cuda_nvrtc/lib:$PYLIBS/nvidia/nvjitlink/lib"
case "$SITE_NV" in
    *cudnn*)
        NV_PATHS="$SITE_NV"
        echo "nvidia libs: site-packages のものを使います"
        ;;
    *)
        if [ ! -d "$PYLIBS/nvidia/cudnn" ]; then
            echo "installing nvidia *-cu12 libs into $PYLIBS ..."
            python3 -m pip install --target="$PYLIBS" \
                nvidia-cudnn-cu12 nvidia-cublas-cu12 nvidia-cuda-runtime-cu12 \
                nvidia-cufft-cu12 nvidia-curand-cu12 nvidia-cuda-nvrtc-cu12 \
                nvidia-nvjitlink-cu12
        else
            echo "nvidia cu12 libs already present: $PYLIBS"
        fi
        NV_PATHS="$PYLIBS_NV"
        ;;
esac

# --- 5. RUNPATH へのリンク ----------------------------------------------------
# エンジンは /home/tugajin/onnxruntime-1.20.0/lib を RUNPATH に焼き込んでいる。
mkdir -p "$LINK_DIR"
if [ -e "$LINK_DIR/onnxruntime-1.20.0" ] && [ ! -L "$LINK_DIR/onnxruntime-1.20.0" ]; then
    echo "note: $LINK_DIR/onnxruntime-1.20.0 は実ディレクトリのためリンクしません"
else
    ln -sfn "$ORT_DIR" "$LINK_DIR/onnxruntime-1.20.0"
    echo "linked: $LINK_DIR/onnxruntime-1.20.0 -> $ORT_DIR"
fi

# --- 6. env_gpu.sh の生成 -----------------------------------------------------
# 実験12 Pod で "GPU end" を確認した組み合わせ: ORT の .so 置き場 +
# パッケージの capi + nvidia-* の lib 群。
ENG_PATH="$ORT_LIB"
if [ -n "$CAPI" ]; then ENG_PATH="$ENG_PATH:$CAPI"; fi
ENG_PATH="$ENG_PATH:$NV_PATHS"
{
    echo "# env_gpu.sh — setup_pod.sh 2026-12-07 v3 が生成。エンジン実行前に source する。"
    echo "LD_LIBRARY_PATH=\"$ENG_PATH\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}\""
    echo "export LD_LIBRARY_PATH"
} > "$LEARN_DIR/env_gpu.sh"
echo "wrote: $LEARN_DIR/env_gpu.sh"

# --- 7. エンジンの起動確認 ----------------------------------------------------
if [ -f "$LEARN_DIR/cpp_55shogi" ]; then
    chmod +x "$LEARN_DIR/cpp_55shogi" || true
    echo "--- ldd (onnxruntime) ---"
    ldd "$LEARN_DIR/cpp_55shogi" 2>/dev/null | grep onnxruntime || \
        echo "WARN: libonnxruntime が解決できていません"
    if [ -f "$LEARN_DIR/model/best_single.onnx" ]; then
        echo "--- engine EP check (isolated dir, 0 games) ---"
        T=/tmp/engtest
        rm -rf "$T"; mkdir -p "$T/model"
        cp "$LEARN_DIR/model/best_single.onnx" "$T/model/"
        OUT=$(cd "$T" && LD_LIBRARY_PATH="$ENG_PATH" timeout 20 "$LEARN_DIR/cpp_55shogi" 0 50 2>&1 | head -6 || true)
        echo "$OUT"
        if echo "$OUT" | grep -q "GPU end"; then
            echo "ENGINE OK: CUDA EP で推論します"
        elif echo "$OUT" | grep -q "CPU end"; then
            echo "WARN: CPU EP にフォールバックしています (LD_LIBRARY_PATH を確認)"
        else
            echo "note: EP の判定行が見えませんでした (上の出力を確認してください)"
        fi
    else
        echo "note: model/best_single.onnx が無いため EP 確認は省略しました"
    fi
else
    echo "note: ./cpp_55shogi が無いためエンジン確認は省略しました"
fi

echo "setup_pod.sh done."
echo "学習: python3 -u train_network.py ..."
echo "ループ: . ./env_gpu.sh してから ./run_tree_loop.sh <教師dir>"
