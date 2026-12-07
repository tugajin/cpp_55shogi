#!/bin/sh
# setup_env.sh 2026-12-07 v3
# cpp_55shogi 学習環境を RunPod / Colab / Kaggle / ローカルに用意する。
# 設計 (2026-12-05 確定): torch は各環境のプリインストールを再利用し、
# 統一するのは「手順・検証・版本記録」だけ。ピン留めインストールは
# torch が無い/壊れている環境へのフォールバックとしてのみ使う。
# v3 の変更 (2026-12-07): onnxruntime-gpu を通常経路でも導入する。
# v1 では PINNED 時にしか入らず、通常経路の Pod で欠落したまま学習だけが
# 通ってしまい、エンジン実行時に対局で初めて露見した (実験12 Pod)。
# やること: (1) 環境の自動判定 (2) 版本の表示と env_record.txt への記録
#           (3) 小物依存 (pybind11, onnx, onnxruntime) の導入
#           (4) gamelibs のビルド (5) check_env.py による検証+ベンチ
# 配置場所: learn/ ディレクトリ (train_network.py と同じ場所)
#
# 使い方:
#   sh setup_env.sh            # 通常はこれだけ
#   PINNED=1 sh setup_env.sh   # torch 2.4.1+cu121 の導入を強制
#   CHECK=0  sh setup_env.sh   # 検証 (check_env.py) を省略
#   PYTHON=/path/to/python sh setup_env.sh  # Python を明示
#
# 触るファイル: gamelibs<拡張子>.so (ビルド成果物で上書き)、
# env_record.txt (版本記録で上書き)。PINNED=1 のサーバ型環境では
# ../cloud_venv に venv を作る。それ以外は削除・上書きしない。
set -eu

echo "setup_env.sh 2026-12-07 v3 (reuse-first cloud env setup)"

TORCH_VER="2.4.1"
TORCH_INDEX="https://download.pytorch.org/whl/cu121"
ONNX_VER="1.17.0"
ORT_VER="1.20.0"

LEARN_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$LEARN_DIR"
echo "learn dir: $LEARN_DIR"

# --- 1. 環境判定 -----------------------------------------------------------
ENV_NAME="local"
if [ -n "${KAGGLE_KERNEL_RUN_TYPE:-}" ] || [ -d /kaggle ]; then
    ENV_NAME="kaggle"
elif [ -n "${COLAB_GPU:-}" ] || [ -n "${COLAB_RELEASE_TAG:-}" ] || [ -d /content ]; then
    ENV_NAME="colab"
elif [ -n "${RUNPOD_POD_ID:-}" ]; then
    ENV_NAME="runpod"
fi
echo "detected env: $ENV_NAME"

PINNED="${PINNED:-0}"

# --- 2. Python の選択 -------------------------------------------------------
# ノートブック型 (colab/kaggle) ではカーネルと同じ system python を使う。
# サーバ型で PINNED=1 のときだけ venv を作る (再利用時は system python)。
if [ -n "${PYTHON:-}" ]; then
    PY="$PYTHON"
elif [ "$PINNED" = "1" ] && [ "$ENV_NAME" != "colab" ] && [ "$ENV_NAME" != "kaggle" ]; then
    VENV_DIR="${VENV_DIR:-$LEARN_DIR/../cloud_venv}"
    if [ ! -x "$VENV_DIR/bin/python" ]; then
        echo "creating venv: $VENV_DIR"
        python3 -m venv "$VENV_DIR"
    fi
    PY="$VENV_DIR/bin/python"
else
    PY="python3"
fi
echo "python: $PY"
"$PY" --version

# --- 3. torch の用意 (再利用が既定) -----------------------------------------
install_pinned() {
    echo "installing pinned torch==$TORCH_VER (cu121) ..."
    "$PY" -m pip install "torch==$TORCH_VER" --index-url "$TORCH_INDEX"
    "$PY" -m pip install "onnxruntime-gpu==$ORT_VER"
}

if [ "$PINNED" = "1" ]; then
    install_pinned
elif "$PY" -c "import torch" 2>/dev/null; then
    echo "reusing existing torch"
else
    echo "torch が見つからないため、フォールバックとしてピン留め版を入れます"
    install_pinned
fi

# 小物依存: pybind11 は gamelibs のビルドに必須。onnx は export 用
# (学習だけなら不要なので、失敗しても警告に留める)。
"$PY" -m pip install pybind11
if ! "$PY" -c "import onnx" 2>/dev/null; then
    "$PY" -m pip install "onnx==$ONNX_VER" || \
        echo "WARN: onnx install failed (export_onnx.py 用。学習だけなら不要)"
fi
# onnxruntime は Python 側の推論に加え、エンジン (cpp_55shogi) が使う
# libonnxruntime.so の供給源でもある (setup_pod.sh が capi から取り出す)。
# 学習だけなら不要なので失敗時は警告に留めるが、check_env.py が
# 有無とプロバイダを表示するので、欠落したまま気付かないことはない。
if ! "$PY" -c "import onnxruntime" 2>/dev/null; then
    "$PY" -m pip install "onnxruntime-gpu==$ORT_VER" || \
        echo "WARN: onnxruntime-gpu install failed (エンジン実行に必要)"
fi

# --- 4. 版本の記録 ----------------------------------------------------------
# 学習ログの先頭にこの出力を残すこと。env_record.txt にも書く。
{
    echo "env_record (setup_env.sh 2026-12-07 v3)"
    echo "env: $ENV_NAME"
    "$PY" -c "
import sys, torch
print('python:', sys.version.split()[0])
print('torch:', torch.__version__)
print('torch cuda:', torch.version.cuda)
print('cuda available:', torch.cuda.is_available())
if torch.cuda.is_available():
    print('gpu:', torch.cuda.get_device_name(0))
    c = torch.cuda.get_device_capability(0)
    print('capability: sm_%d%d' % (c[0], c[1]))
import numpy
print('numpy:', numpy.__version__)
try:
    import onnxruntime
    print('onnxruntime:', onnxruntime.__version__)
except Exception:
    print('onnxruntime: not installed')
"
} | tee "$LEARN_DIR/env_record.txt"

# --- 5. gamelibs のビルド ---------------------------------------------------
# 前提: このスクリプトはプロジェクトの learn/ に置くこと。
# gamelibs.cpp は ../ai/common.hpp を include するので、隣に ai/ が必要。
if [ ! -f "$LEARN_DIR/gamelibs.cpp" ] || [ ! -f "$LEARN_DIR/../ai/common.hpp" ]; then
    echo "ERROR: gamelibs.cpp または ../ai/common.hpp が見つかりません。" >&2
    echo "setup_env.sh は cpp_55shogi の learn/ ディレクトリに置いて実行してください。" >&2
    exit 1
fi
# make.sh と同じ方針: 新しい g++ があれば -std=c++20、なければ -std=c++2a。
# 拡張子と include は実行中の Python 自身から取る。
CXX=""
for c in g++-13 g++-12 g++-11 g++-10; do
    if command -v "$c" >/dev/null 2>&1; then CXX=$c; break; fi
done
if [ -n "$CXX" ]; then STD="-std=c++20"; else CXX="g++"; STD="-std=c++2a"; fi

SUFFIX=$("$PY" -c 'import sysconfig; print(sysconfig.get_config_var("EXT_SUFFIX"))')
OUT="gamelibs$SUFFIX"
echo "building $OUT with $CXX $STD ..."
# -DNDEBUG は必須: ai/common.hpp の `#elif NDEBUG` が、-D なしの素の g++
# では util.hpp の空マクロ展開で `#elif` だけになりエラーになる
# (make312.sh も -DNDEBUG を付けている)。
if ! "$CXX" -O3 -Wall -shared $STD -fPIC -DNDEBUG \
        $("$PY" -m pybind11 --includes) \
        gamelibs.cpp -o "$OUT"; then
    echo "ERROR: gamelibs のビルドに失敗しました。" >&2
    echo "Python.h が無い環境では、ヘッダ付きの Python を使うか、" >&2
    echo "ローカルの make312.sh 方式 (uv standalone のヘッダを借りる) が必要です。" >&2
    exit 1
fi
ls -l "$OUT"

# --- 6. 検証 ----------------------------------------------------------------
if [ "${CHECK:-1}" = "1" ] && [ -f "$LEARN_DIR/check_env.py" ]; then
    echo "running check_env.py ..."
    "$PY" -u "$LEARN_DIR/check_env.py"
else
    echo "check skipped (CHECK=0 or check_env.py not found)"
fi

echo "setup_env.sh done: env=$ENV_NAME python=$PY pinned=$PINNED"
echo "学習の実行例: $PY -u train_network.py --tree --epochs 20 --blocks 10 --channels 192 --data-glob '<data>/selfplay_*.json' --out-dir <out>"
