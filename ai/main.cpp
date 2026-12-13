#include "game.hpp"
#include "sfen.hpp"
#include "movelist.hpp"
#include "movelegal.hpp"
#include "util.hpp"
#include "attack.hpp"
#include "matesearch.hpp"
#include "hash.hpp"
#include "nn.hpp"
#include "countreward.hpp"
#include "reviewbuffer.hpp"
#include "model.hpp"
#include "ubfm.hpp"
#include "selfplay.hpp"

// 2026-11-26 v1 (55将棋移植): どうぶつ版 main.cpp (2026-11-25 時点) の
// CLI 構成を移植。モード: selfplay (既定) / probe / dump / match / test。
// test は従来の検証スイート (test_gen / test_mate / test_attack / test_gen3)。
// 2026-12-10 実験14: 展開打ち切り (ubfm::g_expansion_cutoff) を末尾の
// 任意引数で受け取る。selfplay: <games> [po] [cutoff] /
// probe: <file> [po] [cutoff] / dump: <file> [po] [out] [cutoff]。
// match には付けない (対局は常時打ち切りなし)。

TeeStream Tee;

int g_piece_color_piece[COLOR_SIZE][PIECE_END];

Square g_delta_inc_line[DELTA_NB];
ColorPiece g_delta_flag_all[DELTA_NB];
ColorPiece g_delta_flag_slider[DELTA_NB];

namespace hash {
Key g_hash_pos[COLOR_SIZE][PIECE_END][SQ_END];
Key g_hash_hand[COLOR_SIZE][PIECE_END][3];
}

namespace ubfm {
UBFMSearcherGlobal g_searcher_global;
}
namespace selfplay {
SelfPlayWorker g_selfplay_worker[SelfPlayWorker::NUM];
int g_thread_counter;
SelfPlayInfo g_selfplay_info;
int g_selfplay_po = 100;
std::vector<ProbeItem> g_probe_items;
int g_probe_po = 100;
std::vector<DumpItem> g_dump_items;
int g_dump_po = 10;
MatchInfo g_match_info;
std::atomic<int> g_match_pair_counter = 0;
int g_match_pairs = 0;
int g_match_po = 100;
std::string g_match_name_a;
std::string g_match_name_b;
std::atomic<long long> g_search_leaf_total = 0;
std::atomic<long long> g_search_call_total = 0;
}
namespace review {
ReviewBuffer g_review_buffer;
}
namespace model {
GPUModel g_gpu_model[GPUModel::GPU_NUM];
BatchPredictor g_batch_predictor;
}
int main(int argc, char **argv){
    auto num = 999999999;
    int selfplay_po = 100;
    std::string mode = "selfplay";
    std::string probe_sfen;
    int probe_po = 100;
    std::string dump_sfen;
    int dump_po = 10;
    std::string dump_out = "dump_trees.txt";
    std::string match_a;
    std::string match_b;
    int match_games = 0;
    int match_po = 100;
    double expansion_cutoff = 0.0;
    if (argc > 1) {
        std::string arg1(argv[1]);
        if (arg1 == "test") {
            mode = "test";
        } else if (arg1 == "probe") {
            mode = "probe";
            if (argc > 2) {
                probe_sfen = std::string(argv[2]);
            }
            if (argc > 3) {
                probe_po = std::stoi(argv[3]);
            }
            if (argc > 4) {
                expansion_cutoff = std::stod(argv[4]);
            }
        } else if (arg1 == "dump") {
            mode = "dump";
            if (argc > 2) {
                dump_sfen = std::string(argv[2]);
            }
            if (argc > 3) {
                dump_po = std::stoi(argv[3]);
            }
            if (argc > 4) {
                dump_out = std::string(argv[4]);
            }
            if (argc > 5) {
                expansion_cutoff = std::stod(argv[5]);
            }
        } else if (arg1 == "match") {
            mode = "match";
            if (argc > 2) {
                match_a = std::string(argv[2]);
            }
            if (argc > 3) {
                match_b = std::string(argv[3]);
            }
            if (argc > 4) {
                match_games = std::stoi(argv[4]);
            }
            if (argc > 5) {
                match_po = std::stoi(argv[5]);
            }
        } else {
            num = std::stoi(arg1);
            if (argc > 2) {
                selfplay_po = std::stoi(argv[2]);
            }
            if (argc > 3) {
                expansion_cutoff = std::stod(argv[3]);
            }
        }
    }
    ubfm::g_expansion_cutoff = expansion_cutoff;
    check_mode();
    attack::init();
    hash::init();
    if (mode == "test") {
        game::test_draw();
        selfplay::test_draw_uec();
        gen::test_gen();
        mate::test_mate();
        attack::test_attack();
        gen::test_gen3();
        return 0;
    }
    if (mode == "match") {
        if (match_a.empty() || match_b.empty() || match_games < 2) {
            Tee<<"usage: cpp_55shogi match <model_a.onnx> <model_b.onnx> <games> [po_num]\n";
            return 1;
        }
        selfplay::g_match_name_a = match_a;
        selfplay::g_match_name_b = match_b;
        model::g_gpu_model[0].load_model(0, match_a);
        model::g_gpu_model[1].load_model(1, match_b);
    } else {
        model::g_gpu_model[0].load_model(0);
    }

    if (mode == "probe") {
        if (probe_sfen.empty()) {
            Tee<<"usage: cpp_55shogi probe <sfen_file> [po_num] [cutoff]\n";
            return 1;
        }
        selfplay::execute_probe(probe_sfen, probe_po);
    } else if (mode == "dump") {
        if (dump_sfen.empty()) {
            Tee<<"usage: cpp_55shogi dump <sfen_file> [po_num] [out_file] [cutoff]\n";
            return 1;
        }
        selfplay::execute_dump(dump_sfen, dump_po, dump_out);
    } else if (mode == "match") {
        selfplay::execute_match(match_games, match_po);
    } else {
        selfplay::execute_selfplay(num, selfplay_po);
    }
    return 0;
}
