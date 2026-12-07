// gamelibs (55将棋用 pybind11 バインディング) 2026-11-26 v1
// どうぶつ版 gamelibs.cpp から移植。55 には hash::from_hash がないため、
// 局面の生成は SFEN 経由 (from_sfen / hirate) にし、同一性も SFEN 文字列
// (out_sfen) で扱う。hash_key は重複判定用に残すが 32bit の Zobrist で
// ある点に注意 (衝突しうる)。
#include <pybind11/pybind11.h>
#include <pybind11/stl.h> // vector用
#include "../ai/common.hpp"
#include "../ai/game.hpp"
#include "../ai/sfen.hpp"
#include "../ai/movelegal.hpp"
#include "../ai/hash.hpp"
#include "../ai/nn.hpp"
#include "../ai/matesearch.hpp"

namespace py = pybind11;

TeeStream Tee;
int g_piece_color_piece[COLOR_SIZE][PIECE_END];

Square g_delta_inc_line[DELTA_NB];
ColorPiece g_delta_flag_all[DELTA_NB];
ColorPiece g_delta_flag_slider[DELTA_NB];

namespace hash {
Key g_hash_pos[COLOR_SIZE][PIECE_END][SQ_END];
Key g_hash_hand[COLOR_SIZE][PIECE_END][3];
}

PYBIND11_MODULE(gamelibs, m) {

    m.doc() = "gamelibs made by pybind11";

    attack::init();
    hash::init();

    py::enum_<Color>(m, "Color", py::arithmetic())
        .value("BLACK", Color::BLACK)
        .value("WHITE", Color::WHITE);

    py::enum_<Move>(m, "Move", py::arithmetic())
        .value("MOVE_NONE", Move::MOVE_NONE);

    m.def("val_to_move",[](int m){
        return Move(m);
    });

    m.def("move_to_val",[](Move x){
        return static_cast<int>(x);
    });

    m.def("hirate", &sfen::hirate);
    m.def("from_sfen", [](const std::string &s) {
        return sfen::sfen(s);
    });
    m.def("out_sfen", &sfen::out_sfen);

    m.def("hash_key", &hash::hash_key);
    m.def("legal_moves", &gen::legal_moves);
    m.def("feature", &nn::feature);
    m.def("in_checked",&attack::in_checked);

    m.def("mate_search", &mate::mate_search);
    m.def("mated_search", &mate::mated_search);

    py::class_<movelist::MoveList>(m, "MoveList")
        .def(py::init<>())
        .def("init", &movelist::MoveList::init)
        .def("add", &movelist::MoveList::add)
        .def("len", &movelist::MoveList::len)
        .def("__str__", &movelist::MoveList::str)
        .def("__getitem__", &movelist::MoveList::operator[]);

    py::class_<game::Position>(m, "Position")
        .def("turn", &game::Position::turn)
        // 2026-12-06 修正 (履歴リファクタ Step 1 対応): 子局面の prev_ は
        // 親の C++ オブジェクトを指すため、子が生きている間は親の
        // Python オブジェクトを保持する (keep_alive<0, 1>)。これが
        // ないと game.py の state = state.next(...) 型のループで親が
        // 解放され、is_draw のチェーン走査が解放済みメモリを読む。
        .def("next",&game::Position::next, py::keep_alive<0, 1>())
        .def("__str__",&game::Position::str)
        .def("is_win",&game::Position::is_win)
        .def("is_draw",[](const game::Position &p){ return p.is_draw(); })
        .def("is_draw_n",[](const game::Position &p, const int n){ return p.is_draw(n); })
        .def("is_draw_short",&game::Position::is_draw_short)
        .def("is_lose",&game::Position::is_lose)
        .def("is_done",&game::Position::is_done)
        .def("ply",&game::Position::ply)
        .def("rotate",&game::Position::rotate)
        .def("mirror",&game::Position::mirror);

}
