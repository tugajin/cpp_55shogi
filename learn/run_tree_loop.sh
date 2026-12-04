#!/usr/bin/env bash
# run_tree_loop.sh 2026-11-30 v1 / 2026-11-30 v2 / 2026-11-30 v3 / 2026-11-30 v4 / 2026-11-30 v5 / 2026-12-01 v6 / 2026-12-02 v7
# 木学習 (深さ<=1) の世代ループ:
#   教師差し替え -> 自己対局生成 -> 学習 -> Fairy監査 -> 前世代との対局 -> 判定
# を繰り返す。対局の decisive_rate_a が THRESHOLD 未満なら前進なしとして止まる。
#
# v2 の変更点: 世代数の上限を撤廃。基準未満で止まるか、手動で
# Ctrl-C するまで無限に世代を重ねる。
#
# v3 の変更点: sh (dash) で起動された場合に bash で自動再実行する
# ガードを追加 (pipefail は dash では使えないため)。
#
# v4 の変更点: BLOCKS / CHANNELS をスクリプト先頭で指定できるようにし、
# 学習と監査の両方へ渡す (ネットワークを大きくする場合はここを変える)。
# 教師 (生成側) は従来モデルのままでよい — 大きい生徒はランダム初期化で
# 学習し、2世代目以降は大きいモデル同士で回る。
#
# v5 の変更点: PO を 10 -> 50 に変更 (生成・対局とも)。po10 では合法手の
# 約半分しか探索で裏付けられないため、教師ラベルの質を上げる。
#
# v6 の変更点: BLOCKS=10 を既定にし、PO は 30 に設定 (po の伸びは鈍く、
# ブロック10では学習が固定費として重いため)。教師名のサフィックス
# (model_tree6_b10 の _b10 など) を許容するようにした — 世代番号は
# 数字部分から取る。
#
# v7 の変更点: PO を 30 -> 50 に戻す。tree7 (教師 tree6_b10, po30) は
# 監査横ばい・対局 0.490 で停滞したため、ラベルの深さを po50 に戻して
# 同じ教師から再生成する。
#
# 使い方 (learn/ ディレクトリで、venv を有効化してから):
#   ./run_tree_loop.sh [開始モデルdir]
#   例: ./run_tree_loop.sh model_tree
#       -> model_tree を教師に model_tree2, model_tree3, ... と続ける
#
# 前提:
#   - ./cpp_55shogi は USE_DESCENT=true でビルド済み (PARAMS で自動確認する)
#   - train_network.py は --tree 対応版 (v2 以降)
#   - fairy_labels_v2.jsonl / fairy_labels_v2_cross.jsonl が learn/ にある
#
# このスクリプトが書き換えるもの:
#   - model/best_single.onnx (教師スロット) を世代ごとに上書きする
#   - 生成直後の data/ を data_tree{N}/ へ移動する (既存の data/ がある場合は
#     触らずに異常終了する)
#   - model_tree{N}/, audit_tree{N}.json, logs_tree_loop/ を新規作成する
#   既存の model_tree{N} / data_tree{N} がある世代は上書きせず異常終了する。

# sh (dash) で起動された場合は bash で再実行する (この行は POSIX 互換に保つこと)
if [ -z "${BASH_VERSION:-}" ]; then exec bash "$0" "$@"; fi

set -u
set -o pipefail

VERSION="run_tree_loop.sh 2026-12-02 v7 (tree-learning generation loop, depth<=1, unlimited generations, blocks=10, po=50)"
GAMES=2000
PO=50
MATCH_GAMES=200
EPOCHS=20
THRESHOLD=0.57
BLOCKS=10
CHANNELS=192

TEACHER="${1:-model_tree}"

echo "$VERSION"
echo "settings: teacher=$TEACHER generations=unlimited games=$GAMES po=$PO epochs=$EPOCHS match_games=$MATCH_GAMES threshold=$THRESHOLD blocks=$BLOCKS channels=$CHANNELS"

cd "$(dirname "$0")"

# --- 事前確認 ---
[ -x ./cpp_55shogi ] || { echo "ERROR: ./cpp_55shogi がありません"; exit 1; }
[ -f "$TEACHER/best_single.onnx" ] || { echo "ERROR: $TEACHER/best_single.onnx がありません"; exit 1; }
[ -f train_network.py ] || { echo "ERROR: train_network.py がありません"; exit 1; }
[ -f audit_fairy.py ] || { echo "ERROR: audit_fairy.py がありません"; exit 1; }
[ -f fairy_labels_v2.jsonl ] || { echo "ERROR: fairy_labels_v2.jsonl がありません"; exit 1; }
if [ -d data ] && ls data/selfplay_*.json >/dev/null 2>&1; then
  echo "ERROR: 既存の data/ に selfplay ファイルがあります。退避してから実行してください"
  exit 1
fi

# 開始モデルの世代番号 (model_tree -> 1, model_tree2 -> 2,
# model_tree6_b10 -> 6: 最初の数字を取るのでサフィックス可)
if [[ "$TEACHER" =~ tree([0-9]+) ]]; then
  IDX="${BASH_REMATCH[1]}"
else
  IDX=1
fi

LOGDIR="logs_tree_loop"
mkdir -p "$LOGDIR"
SUMMARY="$LOGDIR/summary.txt"

while true; do
  NEXT=$((IDX + 1))
  OUT="model_tree${NEXT}"
  DATA="data_tree${NEXT}"
  echo "=================================================="
  echo "generation: $TEACHER -> $OUT"

  if [ -e "$OUT" ] || [ -e "$DATA" ]; then
    echo "ERROR: $OUT または $DATA が既にあります。上書きしないため終了します"
    exit 1
  fi

  # --- 教師差し替え ---
  cp "$TEACHER/best_single.onnx" model/best_single.onnx || { echo "ERROR: 教師のコピーに失敗"; exit 1; }

  # --- 生成 ---
  ./cpp_55shogi "$GAMES" "$PO" 2>&1 | tee "$LOGDIR/gen${NEXT}_selfplay.log"
  if ! grep -m1 '^PARAMS' "$LOGDIR/gen${NEXT}_selfplay.log" | grep -q 'use_descent=1'; then
    echo "ERROR: PARAMS に use_descent=1 がありません (ビルドを確認してください)。終了します"
    exit 1
  fi
  if ! ls data/selfplay_*.json >/dev/null 2>&1; then
    echo "ERROR: data/ に selfplay ファイルが生成されていません。終了します"
    exit 1
  fi
  mv data "$DATA" || { echo "ERROR: data の移動に失敗"; exit 1; }
  NREC=$(ls "$DATA"/selfplay_*.json | wc -l)
  echo "generated: $DATA ($NREC files)"

  # --- 学習 ---
  python3 train_network.py --tree --max-depth 1 --epochs "$EPOCHS" \
    --blocks "$BLOCKS" --channels "$CHANNELS" \
    --data-glob "$DATA/selfplay_*.json" --out-dir "$OUT" 2>&1 | tee "$LOGDIR/gen${NEXT}_train.log"
  if [ ! -f "$OUT/best_single.onnx" ]; then
    echo "ERROR: $OUT/best_single.onnx が作られていません。終了します"
    exit 1
  fi
  grep -m1 '^records:' "$LOGDIR/gen${NEXT}_train.log" || true

  # --- 監査 ---
  python3 audit_fairy.py --model "$OUT/best_single.h5" \
    --blocks "$BLOCKS" --channels "$CHANNELS" \
    --labels fairy_labels_v2.jsonl --cross fairy_labels_v2_cross.jsonl \
    --json "audit_tree${NEXT}.json" 2>&1 | tee "$LOGDIR/gen${NEXT}_audit.log"
  ALLLINE=$(grep -m1 '^ALL' "$LOGDIR/gen${NEXT}_audit.log" || echo "ALL (取得失敗)")

  # --- 対局 (相手は前世代 = 今回の教師) ---
  ./cpp_55shogi match "$OUT/best_single.onnx" "$TEACHER/best_single.onnx" "$MATCH_GAMES" "$PO" \
    2>&1 | tee "$LOGDIR/gen${NEXT}_match.log"
  RATE=$(grep -m1 '^MATCH_RESULT ' "$LOGDIR/gen${NEXT}_match.log" | sed -E 's/.*decisive_rate_a=([0-9.]+).*/\1/')
  if [ -z "$RATE" ]; then
    echo "ERROR: MATCH_RESULT から勝率を取れませんでした。終了します"
    exit 1
  fi

  echo "gen $NEXT ($OUT vs $TEACHER): decisive_rate_a=$RATE" | tee -a "$SUMMARY"
  echo "  $ALLLINE" | tee -a "$SUMMARY"

  # --- 判定 ---
  PASS=$(awk -v r="$RATE" -v t="$THRESHOLD" 'BEGIN{print (r >= t) ? 1 : 0}')
  if [ "$PASS" != "1" ]; then
    echo "勝率 $RATE が基準 $THRESHOLD 未満のため、ループを止めます (教師は $TEACHER のまま)"
    break
  fi
  TEACHER="$OUT"
  IDX=$NEXT
done

echo "=================================================="
echo "loop done. summary: $SUMMARY"
cat "$SUMMARY"
