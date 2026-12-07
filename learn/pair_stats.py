# 対局ログのペア単位集計スクリプト (55将棋用, 2026-12-07 v1)
# match モードの MATCH_GAME 行を、先手後手を入れ替えた 2 局のペアを
# 単位として集計する。実験11の振り返り (2026-12-07) で、通常の
# 二項 SE はペア内の相関を無視して不確実性を過小評価すると判明した
# ため、勝率とその標準誤差はペアスコア (A の得点: 勝ち 1 / 分け 0.5 /
# 負け 0 の 2 局合計) の分布から出す。局単位の集計も照合用に併記する。
#
# 使い方:
#   python3 pair_stats.py match_log.txt [--json out.json]
# MATCH_GAME 行を含むファイル (match の標準出力や tee したログ) を渡す。
import argparse
import json
import math
import re
import sys

LINE_RE = re.compile(
    r"MATCH_GAME pair=(\d+) start=(.*?) a_color=(sente|gote) "
    r"result=([ABD]) ply=(\d+)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log", help="MATCH_GAME 行を含む対局ログ")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    print("pair_stats.py 2026-12-07 v1")
    pairs = {}
    n_games = 0
    a_win = a_win_sente = a_win_gote = 0
    b_win = draw = 0
    with open(args.log) as f:
        for line in f:
            m = LINE_RE.search(line)
            if not m:
                continue
            pair = int(m.group(1))
            a_color = m.group(3)
            result = m.group(4)
            n_games += 1
            score = {"A": 1.0, "D": 0.5, "B": 0.0}[result]
            pairs.setdefault(pair, []).append(score)
            if result == "A":
                a_win += 1
                if a_color == "sente":
                    a_win_sente += 1
                else:
                    a_win_gote += 1
            elif result == "B":
                b_win += 1
            else:
                draw += 1
    if n_games == 0:
        print("MATCH_GAME 行が見つかりません")
        sys.exit(1)

    complete = {p: s for p, s in pairs.items() if len(s) == 2}
    incomplete = len(pairs) - len(complete)
    pair_scores = [sum(s) for s in complete.values()]
    n_pairs = len(pair_scores)
    print(f"games: {n_games}  A wins: {a_win} (sente {a_win_sente} / gote {a_win_gote})  "
          f"B wins: {b_win}  draws: {draw}")
    game_rate = (a_win + 0.5 * draw) / n_games
    print(f"game-level A rate: {game_rate:.3f}")
    if incomplete:
        print(f"不完全なペア (1局のみ): {incomplete} — ペア集計からは除外")

    result = {"games": n_games, "a_win": a_win, "b_win": b_win, "draw": draw,
              "game_rate": game_rate}
    if n_pairs:
        dist = {}
        for s in pair_scores:
            dist[s] = dist.get(s, 0) + 1
        mean_pair = sum(pair_scores) / n_pairs        # 0..2
        var = sum((s - mean_pair) ** 2 for s in pair_scores) / max(1, n_pairs - 1)
        se_rate = math.sqrt(var) / math.sqrt(n_pairs) / 2.0
        pair_rate = mean_pair / 2.0
        print(f"pairs: {n_pairs}  score distribution: "
              + "  ".join(f"{k:.1f}:{v}" for k, v in sorted(dist.items())))
        print(f"pair-level A rate: {pair_rate:.3f} +- {se_rate:.3f} (SE, pair unit)")
        if 0.0 < pair_rate < 1.0:
            elo = 400.0 * math.log10(pair_rate / (1.0 - pair_rate))
            print(f"Elo (A - B, pair rate): {elo:+.0f}  "
                  f"rate CI approx: [{max(0.0, pair_rate - 2 * se_rate):.3f}, "
                  f"{min(1.0, pair_rate + 2 * se_rate):.3f}]")
        result.update({"pairs": n_pairs, "pair_rate": pair_rate,
                       "pair_se": se_rate,
                       "pair_score_dist": {str(k): v for k, v in sorted(dist.items())}})

    if args.json:
        with open(args.json, "w") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
        print(f"wrote {args.json}")


if __name__ == "__main__":
    main()
