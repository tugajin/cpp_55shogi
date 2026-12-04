#ifndef __NN_HPP__
#define __NN_HPP__
#include "game.hpp"
#include "attack.hpp"
#include "sfen.hpp"
#include "common.hpp"
#include <vector>
namespace nn {
// 2026-11-26 v3 (55将棋移植): 特徴量は手番側視点で統一する。
// どうぶつ版 (42ch) との違い:
//  - 利き特徴 (Attacker) は 55 側 attack.hpp に実装がないため入れない。
//    必要になれば Attacker を実装して追加する。
//  - どうぶつ版は「黒の駒はそのまま、白の駒は反転」という駒色ごとの
//    写像だったが、55 では盤全体を手番側視点にそろえる (後手番なら
//    全駒を反転マスに置く) ため、色が違っても同じ形は同じ特徴になる。
// 視点の統一は Position::rotate() では行わない (v2 までは使っていた)。
// rotate() は Position 全体を再構築するため、葉の評価のたびに呼ぶには
// 重い。代わりにマスの座標変換 (invert_sq) だけで等価な特徴を作る。
// 旧実装との同値性はランダム局面での全数比較で検証済み。
// 持ち駒の符号化はどうぶつ版と同じ累積2プレーン方式:
//   持ち駒は各種最大2枚になる。各駒種は両軍1枚ずつ (合計2枚) しか
//   存在しないが、自分の駒を取られ→打たれ→取り返す等で相手の駒と
//   合わせて2枚とも自分の持ち駒になりうる。v1 では「1枚まで」と
//   誤って二値プレーンにしたが、ランダム対局5局以内に2枚持ちが
//   3回出現するほど普通の事象であり、v2 で修正した。
// チャンネル構成 (42ch):
//   0- 9: 自分の盤上の駒 (歩,銀,金,角,飛,玉,と,成銀,馬,龍)
//  10-19: 相手の盤上の駒 (同順)
//  20-29: 自分の持ち駒 (歩,銀,金,角,飛) × (1枚目, 2枚目) ※全面1/0
//         2枚持ちのときは両プレーンとも1 (どうぶつ版 CALC_FEAT_HAND と同じ)
//  30-39: 相手の持ち駒 (同順)
//  40: 自玉が王手されている (全面1/0)
//  41: 敵玉に王手がかかっている (全面1/0)
constexpr inline int FEAT_SIZE = 42;
typedef std::vector<std::vector<int>> Feature;
typedef double NNScore;

inline NNScore to_nnscore(const float sc) {
    auto score = static_cast<int>(sc * 10000);
    if (score >= 10000) {
        score = 9999;
    } else if (score <= -10000) {
        score = -9999;
    }
    return static_cast<NNScore>(static_cast<double>(score) / 10000.0);
}

Feature feature(const game::Position &pos) {
    // 手番側視点に統一: 後手番なら全駒を反転マス (invert_sq) に置く。
    // rotate() した局面から作る特徴と等価だが、Position の再構築はしない。
    const auto me = pos.turn();
    const auto opp = change_turn(me);
    const bool flip = (me == WHITE);
    Feature feat(FEAT_SIZE, std::vector<int>(SQUARE_SIZE, 0));

    static constexpr Piece BOARD_PIECES[10] = {
        PAWN, SILVER, GOLD, BISHOP, ROOK, KING,
        PPAWN, PSILVER, PBISHOP, PROOK
    };
    static constexpr Piece HAND_PIECES[5] = {
        PAWN, SILVER, GOLD, BISHOP, ROOK
    };

    REP(i, 10) {
        const auto piece = BOARD_PIECES[i];
        REP(j, pos.piece_list_size(me, piece)) {
            const auto sq = pos.piece_list(me, piece, j);
            feat[i][sq_to_index(flip ? invert_sq(sq) : sq)] = 1;
        }
        REP(j, pos.piece_list_size(opp, piece)) {
            const auto sq = pos.piece_list(opp, piece, j);
            feat[10 + i][sq_to_index(flip ? invert_sq(sq) : sq)] = 1;
        }
    }
    REP(i, 5) {
        const auto piece = HAND_PIECES[i];
        // 累積符号化: 1枚なら1枚目プレーンのみ、2枚なら両プレーンを立てる
        const auto n_me = num_piece(pos.hand(me), piece);
        if (n_me >= 1) {
            REP(s, SQUARE_SIZE) {
                feat[20 + 2 * i][s] = 1;
            }
        }
        if (n_me >= 2) {
            REP(s, SQUARE_SIZE) {
                feat[20 + 2 * i + 1][s] = 1;
            }
        }
        const auto n_opp = num_piece(pos.hand(opp), piece);
        if (n_opp >= 1) {
            REP(s, SQUARE_SIZE) {
                feat[30 + 2 * i][s] = 1;
            }
        }
        if (n_opp >= 2) {
            REP(s, SQUARE_SIZE) {
                feat[30 + 2 * i + 1][s] = 1;
            }
        }
    }
    // 王手 (me = 手番側)
    if (attack::is_attacked(pos, pos.king_sq(me), opp)) {
        REP(s, SQUARE_SIZE) {
            feat[40][s] = 1;
        }
    }
    if (attack::is_attacked(pos, pos.king_sq(opp), me)) {
        REP(s, SQUARE_SIZE) {
            feat[41][s] = 1;
        }
    }
    return feat;
}

void test_nn() {
    auto pos = sfen::hirate();
    Feature f = feature(pos);
    REP(i, FEAT_SIZE) {
        Tee<<"index:"<<i<<std::endl;
        REP(rank, RANK_SIZE) {
            REP(file, FILE_SIZE) {
                const auto sq = file + rank * FILE_SIZE;
                Tee<<f[i][sq];
            }
            Tee<<"\n";
        }
    }
}

}
#endif
