#!/bin/sh
# gamelibs を Python 3.12 (venv) 向けにビルドする (2026-11-26 v1)。
# どうぶつ側 learn/make312.sh の 55 版。
# システムの Python 3.12 にはヘッダ (Python.h) が無く apt でも入れられないため、
# uv の standalone Python 3.12 のヘッダを借りてコンパイルする。
# 拡張モジュールは libpython にリンクしないので、実行時は venv の 3.12 でそのまま動く
# (同じ 3.12 系ならパッチ版違いのヘッダでビルドしても ABI は互換)。
# 前提: venv に pybind11 が入っていること (pip install pybind11)。
# 実行場所: learn/
set -e
cd "$(dirname "$0")"

VENV_PY=../venv/bin/python

# uv が無ければ venv に入れる
if [ ! -x ../venv/bin/uv ]; then
    "$VENV_PY" -m pip install uv
fi

# standalone Python 3.12 を取得し、そのヘッダ位置を特定する
# 注意: `uv python find` は有効化中の venv を返してしまうため、インストール先を直接探す
../venv/bin/uv python install 3.12
UV_BIN=$(ls -d ~/.local/share/uv/python/cpython-3.12.*/bin/python3.12 | sort -V | tail -n 1)
UV_ROOT=$(dirname "$(dirname "$UV_BIN")")
UV_INC="$UV_ROOT/include/python3.12"
echo "uv python: $UV_BIN"
ls "$UV_INC/Python.h"

PYBIND_INC=$("$VENV_PY" -c "import pybind11; print(pybind11.get_include())")
EXT_SUFFIX=$("$VENV_PY" -c "import sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'))")

# コンパイラ: 新しい g++ があれば -std=c++20、なければ既定の g++ で -std=c++2a
# (Ubuntu 20.04 の g++ 9 は -std=c++20 を知らない)
CXX=""
for c in g++-12 g++-11 g++-10; do
    if command -v "$c" >/dev/null 2>&1; then
        CXX=$c
        break
    fi
done
if [ -n "$CXX" ]; then
    STD="-std=c++20"
else
    CXX=g++
    STD="-std=c++2a"
fi

$CXX -O3 -Wall -shared $STD -fPIC -DNDEBUG \
    -I"$PYBIND_INC" -I"$UV_INC" \
    gamelibs.cpp -o "gamelibs$EXT_SUFFIX"

ls -l gamelibs*.so
