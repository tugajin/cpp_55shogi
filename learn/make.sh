#!/bin/sh
# gamelibs (pybind11) のビルド (2026-11-26 v2)
# - pybind11 は venv に入っている前提 (なければ: pip install pybind11)
# - 拡張子は実行中の python 自身から取る (python3-config が別系統の
#   Python を指して .so 名がずれる事故を避ける)
# - コンパイラは新しい g++ があればそれを使い、なければ既定の g++ で
#   -std=c++2a に落とす (Ubuntu 20.04 の g++ 9 は -std=c++20 を知らない)
set -e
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
SUFFIX=$(python3 -c 'import sysconfig; print(sysconfig.get_config_var("EXT_SUFFIX"))')
$CXX -O3 -Wall -shared $STD -fPIC $(python3 -m pybind11 --includes) gamelibs.cpp -o "gamelibs$SUFFIX"
