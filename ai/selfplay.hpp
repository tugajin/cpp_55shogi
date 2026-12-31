#ifndef __SELFPLAY_HPP__
#define __SELFPLAY_HPP__

#include <vector>
#include <utility>
#include <thread>
#include <atomic>
#include <chrono>
#include <algorithm>
#include <fstream>
#include <sstream>
#include <filesystem>
#include "nlohmann/json.hpp"
#include "util.hpp"
#include "common.hpp"
#include "game.hpp"
#include "sfen.hpp"
#include "ubfm.hpp"
#include "nn.hpp"
#include "matesearch.hpp"

#define DEBUG_OUT 0
// 2026-11-28 v2: 木学習 (B1) 実験のため USE_DESCENT を true に変更。
// 探索木の全ノードをレコード化する (r は -99 のまま = 結果なし。
// 学習側は train_network.py --tree で r 項をマスクして s のみを教師とする、
// どうぶつ版 train_arm.py の木学習 arm と同じ方式)。
static constexpr bool USE_DESCENT = true;

namespace selfplay {

using json = nlohmann::json;

// 2026-11-26 v1 (55将棋移植): どうぶつ版 selfplay.hpp (2026-11-25 時点、
// match モード含む) から移植。どうぶつ版との主な差分:
//  - 局面の同一性を完全ハッシュ (Key) から SFEN 文字列に変更。
//    55 の Zobrist ハッシュは 32bit で逆引き (from_hash) もないため、
//    学習レコードの "p" は SFEN、probe/dump の入力も SFEN リストにする。
//  - 終局判定を UEC ルールに合わせる: 千日手は先手の負け (400手の
//    打ち切り is_draw_short のみ引き分け)。王手の連続による千日手
//    (王手千日手) は、2026-12-06 の履歴リファクタ (Step 3) で
//    Position の prev_ チェーンから判定できるようになり、かけた側の
//    負けとして区別する (game_result_uec / gote_perpetual_check)。
//  - ランダム開始局面は、駒のランダム配置ではなく平手からランダムに
//    4〜20 手指した局面にする。
//  - 共謀数 (CN) の分岐は持ってこない (実験ライン終了済み)。


// sfen::out_sfen は "sfen " 接頭辞を付け、sfen::sfen は接頭辞付き文字列を
// 静かに誤読する (空の盤になる)。レコードや入出力では接頭辞のない
// 素の SFEN を使うこと。
inline std::string sfen_str(const game::Position &pos) {
    auto s = sfen::out_sfen(pos);
    if (s.rfind("sfen ", 0) == 0) { s.erase(0, 5); }
    return s;
}
inline std::string strip_sfen_prefix(std::string s) {
    if (s.rfind("sfen ", 0) == 0) { s.erase(0, 5); }
    return s;
}

class ReplayBuffer {
public:
    ReplayBuffer() {
        this->info = {};
    }
    void open() {
        this->info.clear();
        std::filesystem::create_directory("data");
        // ファイル名の衝突防止 (どうぶつ版 2026-11-21 の修正をそのまま採用)
        static std::atomic<int> file_counter{0};
        auto base = "./data/selfplay_" + timestamp() + "_" + to_string(my_rand(9999))
            + "_" + to_string(file_counter++);
        this->tmp_path = base + ".tmp";
        this->final_path = base + ".json";
        this->ofs.open(this->tmp_path);
    }
    void close() {
        this->ofs.close();
        std::filesystem::rename(this->tmp_path, this->final_path);
        this->info.clear();
    }
    // レコード形式 (2026-12-07 で "st" を追加):
    //   "p": SFEN, "s": 探索値 w, "r": 結果 (木学習では -99 でマスク),
    //   "d": 探索木の深さ (push_back_with_depth のみ),
    //   "st": 記録時点のノードの証明状態 (ubfm::NodeState の値。
    //         1 = 証明勝ち / 2 = 証明負け / 0 = 引き分け /
    //         -1 = 未解決。手番側視点)
    // 値フィルタ (|s| の閾値) では証明由来を識別できないことが
    // 2026-12-07 の照合で判明したため、由来を明示的に残す。
    void push_back(const std::string &sfen_str, const nn::NNScore sc, const int state) {
        info.push_back({{"p", sfen_str},{"s", sc},{"r", -99},{"st", state}});
    }
    // 木レコード用: 探索の根からの深さ "d" を付ける (B1 対照実験用)。
    void push_back_with_depth(const std::string &sfen_str, const nn::NNScore sc, const int depth, const int state) {
        info.push_back({{"p", sfen_str},{"s", sc},{"r", -99},{"d", depth},{"st", state}});
    }
    // result は「最初のレコードの手番側から見た結果」を渡すこと。
    // レコードは指し手順に並び手番が交互に入れ替わる前提で、符号を
    // 反転しながら割り当てる。呼び出し側 (selfplay) が開始局面の
    // 手番に合わせて先手視点の結果を変換する責任を持つ。
    // (2026-11-28 修正: ランダム開始で後手番のとき全レコードの r が
    //  反転するバグがあった。開始手番を固定してから渡すようにした。)
    void overwrite_result(double result) {
        if (USE_DESCENT) { return; }
        for(auto &item :this->info) {
            item["r"] = result;
            result *= -1;
        }
    }
    void write_data() {
        this->ofs<<this->info.dump();
    }
private:
    json info;
    std::ofstream ofs;
    std::string tmp_path;
    std::string final_path;
};

class DescentSearcherLocal ;

// 2026-12-06 追加 (履歴リファクタ Step 2): 対局の局面列の保持。
// Position の prev_ チェーンは「next() を呼んだ局面が子の寿命より
// 長生きすること」を要求するため、対局の進行は固定長配列のスロットに
// 保持し、next() は常に格納済みスロットに対して呼ぶ。
// 自己代入 (pos = pos.next(m)) は prev_ の自己ループになるため使わない。
// ワーカーごとに 1 つ持つ (512 スロット × 約 3 KB ≒ 1.6 MB、ヒープ側)。
struct GameLine {
    static constexpr int MAX_PLY = 512;  // 400 手打ち切り + ランダム進行の余裕
    game::Position slots[MAX_PLY];
    int start = 0;  // 開始局面のスロット
    int cur = 0;    // 現在のスロット
    game::Position &current() { return this->slots[this->cur]; }
    const game::Position &current() const { return this->slots[this->cur]; }
    void reset() { this->start = 0; this->cur = 0; }
    void advance(const Move move) {
        this->slots[this->cur + 1] = this->slots[this->cur].next(move);
        ++this->cur;
    }
};

class SelfPlayWorker : public ubfm::UBFMSearcherGlobal {
public:
#if DEBUG_OUT
    static constexpr int NUM = 1;
#else
    static constexpr int NUM = 12;
#endif
    void run_descent();
    void run_probe();
    void run_dump();
    void run_match();
    void join();
    void init();
    void init_match();
private:
    std::vector<DescentSearcherLocal> worker;
};

// 探索方式 (2026-12-15 PUCT 追加):
//  UBFM = 従来の Descent (ミニマックス backup + ガウスノイズ降下)。
//  PUCT = PUCT 選択 + 平均 backup。現モデルは価値のみで方策がないため
//         事前分布は一様 (方策なし PUCT)。方策ヘッドを付けたら
//         ubfm::Node::prior に方策確率を入れるだけで本物の PUCT になる。
//  展開時の推論は UBFM と同じ「全子局面を一括評価」で、po の意味
//  (葉の展開回数) と推論回数の構造を揃えてある。差は選択と backup だけ。
enum class SearchKind { UBFM, PUCT, DESCENT };
inline const char *search_kind_name(const SearchKind kind) {
    return (kind == SearchKind::PUCT) ? "puct" : (kind == SearchKind::DESCENT) ? "descent" : "ubfm";
}
inline bool parse_search_kind(const std::string &s, SearchKind &kind) {
    if (s == "ubfm") { kind = SearchKind::UBFM; return true; }
    if (s == "puct") { kind = SearchKind::PUCT; return true; }
    if (s == "descent") { kind = SearchKind::DESCENT; return true; }
    return false;
}

class DescentSearcherLocal : public ubfm::UBFMSearcherLocal {
public:
    DescentSearcherLocal(const int id, const int gpu_id, SelfPlayWorker * selfplay) :
    ubfm::UBFMSearcherLocal(id, gpu_id, selfplay) {
    }
    void run_descent();
    void run_probe();
    void run_dump();
    void run_match();
    void search_descent(const uint32 simulation_num);
    void search_puct(const uint32 simulation_num);
    void search_descent_batched(const uint32 simulation_num);
    SearchKind kind = SearchKind::UBFM;
    double c_puct = 1.0;
    void selfplay();
    ReplayBuffer replay_buffer;
    // Step 2: 対局の進行を保持するライン (自己対局・対局で共用)。
    GameLine game_line;
    // 対局（match）モードで相方のモデル用探索器。
    DescentSearcherLocal *match_partner = nullptr;
private:
    void evaluate_descent(ubfm::Node *node);
    void evaluate(ubfm::Node *node);
    Move execute_descent(game::Position &pos);
    void probe_loop();
    void dump_loop();
    void match_loop();
    // 対局1局分: line の開始スロットから両モデルが交互に指し、A 視点の結果
    // （+1 = A の勝ち / 0 = 引き分け / -1 = B の勝ち）と最終手数を返す。
    int play_match_game(GameLine &line, const bool a_is_sente,
                        int &ply_out);
    ubfm::Node *probe_search(game::Position &pos);
    ubfm::Node *choice_best_move_probe();
    ubfm::Node *choice_best_move_puct();
    ubfm::VLLeafInfo select_leaf_puct(ubfm::Node *root);
    void backup_puct(ubfm::VLLeafInfo &info);
    bool interrupt_descent(const uint32 current_num, const uint32 simulation_num) const;
    void add_replay_buffer(ubfm::Node *node, const int depth);
    void choice_best_move_e_greedy();
    void choice_best_move_count();
    void choice_best_move_ordinal();
    void choice_best_move_softmax();
    void choice_best_move_random();
    void choice_best_move_greedy();
    int po_num = 100;
};

class SelfPlayInfo {
private:
    std::atomic<int> num;
    int win_num;
    int lose_num;
    int draw_num;
    uint64 sum_ply;
    int num_limit;
    std::chrono::steady_clock::time_point start_time;
    Lockable lock;
public:
    void init() {
        win_num = lose_num = draw_num = 0;
        num = num_limit = 0;
        sum_ply = 0;
        start_time = std::chrono::steady_clock::now();
    }
    void inc(const int result, const int ply) {
        lock.lock();
        num++;
        sum_ply += ply;
        switch(result) {
            case 0:
                draw_num++;
                break;
            case 1:
                win_num++;
                break;
            case -1:
                lose_num++;
                break;
        }
        // 進捗表示 (2026-11-26 追加): 全体の 1/20 ごとに1行出す。
        // 局数の上限を超えた分 (ワーカーの進行中対局) でも節目では出す。
        if (num_limit > 0) {
            const int interval = std::max(1, num_limit / 20);
            if (num % interval == 0) {
                Tee<<this->progress_str();
            }
        }
        lock.unlock();
    }
    // 進捗の1行: PROGRESS [時刻] games=完了/上限 (pct%) elapsed=経過s
    // speed=局/時 eta=残り見込みs win/lose/draw avg_ply
    std::string progress_str() {
        const auto done = this->sum_num();
        const auto elapsed = static_cast<long>(
            std::chrono::duration_cast<std::chrono::seconds>(
                std::chrono::steady_clock::now() - this->start_time).count());
        const auto pct = (num_limit > 0) ? (done * 100 / num_limit) : 0;
        const auto speed = (elapsed > 0) ? (done * 3600.0 / elapsed) : 0.0;
        long eta = 0;
        if (done > 0 && elapsed > 0 && done < num_limit) {
            eta = static_cast<long>((num_limit - done) * elapsed / done);
        }
        std::string ret = "PROGRESS [" + timestamp() + "] games=" + to_string(done) + "/" + to_string(num_limit)
            + " (" + to_string(pct) + "%)"
            + " elapsed=" + to_string(static_cast<int>(elapsed)) + "s"
            + " speed=" + to_string(speed) + "/h"
            + " eta=" + to_string(static_cast<int>(eta)) + "s"
            + " win:" + to_string(win_num)
            + " lose:" + to_string(lose_num)
            + " draw:" + to_string(draw_num)
            + " avg_ply:" + to_string(this->avg_ply())
            + "\n";
        return ret;
    }
    double win_rate() const {
        double rate = (double(win_num) + (double(draw_num)/2)) / (double(win_num) + double(lose_num) + double(draw_num));
        return rate;
    }
    int sum_num() const {
        return win_num + lose_num + draw_num;
    }
    double avg_ply() const {
        return double(sum_ply)/double(this->sum_num());
    }
    std::string str() {
        std::string ret = "------------selfplay info [" + timestamp() + "]------------\n";
        const auto rate = this->win_rate();
        ret += "win:" + to_string(win_num)
            + " lose:" + to_string(lose_num)
            + " draw:" + to_string(draw_num)
            + " sum:" + to_string(this->sum_num())
            + " rate:" + to_string(rate)
            + " avg_ply:" + to_string(this->avg_ply());
        ret += "\n";
        return ret;
    }
    void set_limit(const int n) {
        num_limit = n;
    }
    bool is_end() const {
        return num >= num_limit;
    }
    void dump() const {
        std::ofstream ofs( "selfplay_result.csv", std::ios::out);
        ofs<<"win_num,lose_num,draw_num,avg_ply,percent,loss,ans\n";
        ofs<<this->win_num<<","
           <<this->lose_num<<","
           <<this->draw_num<<","
           <<this->avg_ply()<<","
           <<this->win_rate()<<","
           <<""<<","
           <<""<<"\n"
           ;
    }
};

extern SelfPlayWorker g_selfplay_worker[SelfPlayWorker::NUM];
extern int g_thread_counter;
extern SelfPlayInfo g_selfplay_info;
// 自己対局1手あたりの探索回数。既定は 100 で、コマンドライン第2引数
// (cpp_55shogi <games> [po]) で変更できる。
extern int g_selfplay_po;
extern SearchKind g_selfplay_kind;

// 探索予算の実績集計: search_descent が処理した葉数を全ワーカー合算で数える。
extern std::atomic<long long> g_search_leaf_total;
extern std::atomic<long long> g_search_call_total;
// Descent 版の降下回数と、そのうち終局・証明に到達した回数。
extern std::atomic<long long> g_descent_path_total;
extern std::atomic<long long> g_descent_terminal_total;

// probe モード（学習なしの探索測定）:
// 固定局面リスト (SFEN) に対して生成時と同じ探索を ε=0 で回し、
// root 値と選択した子局面の SFEN を返す。
struct ProbeItem {
    std::string sfen;
    double root_w = 0.0;
    std::string child_sfen;
    int ok = 0;
};
extern std::vector<ProbeItem> g_probe_items;
extern int g_probe_po;
extern SearchKind g_probe_kind;
extern double g_probe_c_puct;
void execute_probe(const std::string &sfen_path, const int po_num,
                   const SearchKind kind = SearchKind::UBFM,
                   const double c_puct = 1.0);

// dump モード（予算の蒸留用）:
// 固定局面リスト (SFEN) に対して浅い探索を回し、探索木そのものを
// テキストで書き出す。木のテキスト化では SFEN の空白を '_' に置換する
// (1ノード1行の形式を保つため)。ノードの値 (w) の backup 規則は
// ubfm.hpp の update_node そのもの: 未解決ノードに負け確定の子があれば
// 「子の並びで最初の」負け確定の子が優先される (最速の証明とは限らない)。
struct DumpItem {
    std::string sfen;
    std::string text;
    int ok = 0;
};
extern std::vector<DumpItem> g_dump_items;
extern int g_dump_po;
void execute_dump(const std::string &sfen_path, const int po_num,
                  const std::string &out_path);

// 対局（match）モード:
// 2つのモデル A（スロット0）/ B（スロット1）を対戦させ、棋力を直接測る。
// 開始局面はペア単位で共有し、ペア内では先後を入れ替えて2局指す。
// 偶数ペアは平手、奇数ペアはランダム進行局面から。
// 指し手は probe と同じ決定的選択（ε=0）。終局は UEC ルール
// (千日手 = 先手負け、400手打ち切り = 引き分け)。
// 集計の見出しは勝敗のみの A 勝率（decisive rate）。
struct MatchInfo {
    Lockable lock;
    int games = 0;
    int total = 0;
    std::chrono::steady_clock::time_point start_time;
    int a_win = 0;
    int b_win = 0;
    int draw = 0;
    int a_win_sente = 0;
    int b_win_sente = 0;
    int draw_sente = 0;
    int a_win_gote = 0;
    int b_win_gote = 0;
    int draw_gote = 0;
    std::vector<std::string> lines;
    void init() {
        games = a_win = b_win = draw = 0;
        total = 0;
        start_time = std::chrono::steady_clock::now();
        a_win_sente = b_win_sente = draw_sente = 0;
        a_win_gote = b_win_gote = draw_gote = 0;
        lines.clear();
    }
    // 進捗の1行: MATCH_PROGRESS [時刻] games=完了/総数 (pct%) elapsed=経過s
    // speed=局/時 eta=残り見込みs a_win/b_win/draw decisive_rate_a (途中経過)
    std::string progress_str() {
        const auto elapsed = static_cast<long>(
            std::chrono::duration_cast<std::chrono::seconds>(
                std::chrono::steady_clock::now() - this->start_time).count());
        const auto pct = (total > 0) ? (games * 100 / total) : 0;
        const auto speed = (elapsed > 0) ? (games * 3600.0 / elapsed) : 0.0;
        long eta = 0;
        if (games > 0 && elapsed > 0 && games < total) {
            eta = static_cast<long>((total - games) * elapsed / games);
        }
        const auto decisive = a_win + b_win;
        const auto decisive_rate = decisive > 0
            ? static_cast<double>(a_win) / decisive : 0.0;
        std::ostringstream oss;
        oss<<"MATCH_PROGRESS ["<<timestamp()<<"]"
           <<" games="<<games<<"/"<<total
           <<" ("<<pct<<"%)"
           <<" elapsed="<<elapsed<<"s"
           <<" speed="<<speed<<"/h"
           <<" eta="<<eta<<"s"
           <<" a_win="<<a_win
           <<" b_win="<<b_win
           <<" draw="<<draw
           <<" decisive_rate_a="<<std::fixed<<std::setprecision(4)<<decisive_rate
           <<"\n";
        return oss.str();
    }
    void add(const int pair, const std::string &start_sfen, const bool a_is_sente,
             const int result, const int ply) {
        lock.lock();
        games++;
        if (result > 0) { a_win++; if (a_is_sente) a_win_sente++; else a_win_gote++; }
        else if (result < 0) { b_win++; if (a_is_sente) b_win_sente++; else b_win_gote++; }
        else { draw++; if (a_is_sente) draw_sente++; else draw_gote++; }
        std::ostringstream oss;
        oss<<"MATCH_GAME pair="<<pair
           <<" start="<<start_sfen
           <<" a_color="<<(a_is_sente ? "sente" : "gote")
           <<" result="<<(result > 0 ? "A" : (result < 0 ? "B" : "D"))
           <<" ply="<<ply;
        lines.push_back(oss.str());
        // 進捗表示 (2026-11-27 追加): 全体の 1/20 ごとに1行出す。
        // MATCH_GAME は終了後にまとめて出力されるため、途中経過はこの行で見る。
        if (total > 0) {
            const int interval = std::max(1, total / 20);
            if (games % interval == 0) {
                Tee<<this->progress_str();
            }
        }
        lock.unlock();
    }
};
extern MatchInfo g_match_info;
extern std::atomic<int> g_match_pair_counter;
extern int g_match_pairs;
extern int g_match_po;
extern std::string g_match_name_a;
extern std::string g_match_name_b;
extern SearchKind g_match_kind_a;
extern SearchKind g_match_kind_b;
extern double g_match_c_puct;
void execute_match(const int num_games, const int po_num,
                   const SearchKind kind_a = SearchKind::UBFM,
                   const SearchKind kind_b = SearchKind::UBFM,
                   const double c_puct = 1.0);

// ランダム開始局面: 平手からランダムに指して作る (どうぶつ版の
// 駒ランダム配置の代替)。途中で終局した場合は作り直す。
// Step 2: 進行は GameLine のスロットに書き込む (局面を戻り値で返すと
// prev_ チェーンの親が一時オブジェクトになって宙に浮くため)。
// 成功時は line.start == line.cur が開始局面のスロットになっている。
void generate_random_position(GameLine &line) {
    while (1) {
        line.reset();
        line.slots[0] = sfen::hirate();
        const auto plies = 4 + my_rand(17);  // 4〜20 手
        auto failed = false;
        REP(i, plies) {
            auto &pos = line.current();
            if (pos.is_lose() || pos.is_draw()) {
                failed = true;
                break;
            }
            movelist::MoveList ml;
            gen::legal_moves(pos, ml);
            if (ml.len() == 0) {
                failed = true;
                break;
            }
            line.advance(ml[my_rand(ml.len())]);
        }
        if (failed) {
            continue;
        }
        if (line.current().is_lose() || line.current().is_draw()) {
            continue;
        }
        line.start = line.cur;
        return;
    }
}

// 千日手の周期区間で「後手が王手をかけ続けたか」を判定する
// (2026-12-06 追加、履歴リファクタ Step 3)。
// 成立局面から prev_ を辿り、3 回目の過去出現までの区間が周期。
// 局面 A を作った手は A の手番の反対側の手であり、その手が王手
// だったかどうかは attack::in_checked(A) と等しい (A で手番側が
// 王手されている = 直前の手が王手)。
// 戻り値: 後手の手が全て王手で、かつ先手の手に王手でないものが
// ある場合に true (後手の王手千日手 → 後手の負け)。
// 先手の手も全て王手の場合は false に倒す (実例未確認、計画 §3.4)。
inline bool gote_perpetual_check(const game::Position &pos) {
    const auto curr_key = pos.key();
    auto occurrences = 0;
    auto cycle_len = -1;
    auto dist = 0;
    for (const game::Position *p = &pos; p != nullptr; p = p->prev(), ++dist) {
        if (dist >= 4 && (dist % 2 == 0) && p->key() == curr_key) {
            if (++occurrences >= 3) {
                cycle_len = dist;
                break;
            }
        }
    }
    if (cycle_len < 0) {
        return false;  // 千日手ではない (通常は到達しない)
    }
    auto gote_all_check = true;
    auto sente_all_check = true;
    dist = 0;
    for (const game::Position *p = &pos; dist < cycle_len; p = p->prev(), ++dist) {
        const bool check = attack::in_checked(*p);
        if (p->turn() == BLACK) {
            // p を作ったのは後手の手
            gote_all_check = gote_all_check && check;
        } else {
            // p を作ったのは先手の手
            sente_all_check = sente_all_check && check;
        }
    }
    return gote_all_check && !sente_all_check;
}

// 終局判定 (UEC ルール): 戻り値は先手視点の結果
// (+1 = 先手勝ち / 0 = 引き分け / -1 = 先手負け)、終局でなければ 99。
// 詰み (手番側に合法手なし) を最優先し、次に 400 手打ち切り (引き分け)、
// 最後に千日手を判定する。千日手は原則先手負けだが、後手が王手を
// かけ続けた場合は後手の負け (王手千日手、Step 3 で区別を追加)。
inline int game_result_uec(game::Position &pos) {
    if (pos.is_lose()) {
        return (pos.turn() == BLACK) ? -1 : 1;
    }
    if (pos.is_draw()) {
        if (pos.is_draw_short()) {
            return 0;
        }
        if (gote_perpetual_check(pos)) {
            return 1;  // 後手の王手千日手は後手の負け
        }
        return -1;  // 先手の王手千日手・通常の千日手は先手負け
    }
    return 99;
}

// 2026-12-06 追加 (履歴リファクタ Step 3): 王手千日手の台本テスト。
// (a) 後手の王手千日手 → +1、(b) 先手の王手千日手 → -1、
// (c) 王手と非王手が混ざる周期 → -1 を確認する。
// ASSERT に依存せず失敗時は理由を表示して終了する (test_draw と同じ方針)。
void test_draw_uec() {
    auto check = [](const bool cond, const char *what) {
        if (!cond) {
            Tee<<"test_draw_uec FAILED: "<<what<<std::endl;
            std::exit(EXIT_FAILURE);
        }
    };
    // 台本: 開始 SFEN と 4 手周期を 3 周期指し、ply=8 では未成立 (99)、
    // ply=12 で expect を返すことを確認する。
    auto run_script = [&](const char *sfen_str_, const Move cycle[4],
                          const int expect, const char *name) {
        game::Position line[13];
        line[0] = sfen::sfen(sfen_str_);
        REP(p, 12) {
            line[p + 1] = line[p].next(cycle[p % 4]);
            if (p + 1 == 8) {
                check(game_result_uec(line[p + 1]) == 99, name);
            }
        }
        check(line[12].is_draw(), name);
        check(game_result_uec(line[12]) == expect, name);
    };
    {
        // (a) 後手飛 (3,1) が先手玉 (3,3) に王手をかけ続け、先手玉は
        // (3,3)<->(2,3) を往復、後手飛は (3,1)<->(2,1) を往復する。
        const Move cycle[4] = {
            move(SQ_33, SQ_23), move(SQ_31, SQ_21),
            move(SQ_23, SQ_33), move(SQ_21, SQ_31),
        };
        run_script("2r2/5/2K2/5/4k b - 1", cycle, 1,
                   "gote perpetual check -> sente wins");
    }
    {
        // (b) (a) の色替え: 先手飛 (3,5) が後手玉 (3,3) に王手を
        // かけ続ける。先手の負け。
        const Move cycle[4] = {
            move(SQ_33, SQ_23), move(SQ_35, SQ_25),
            move(SQ_23, SQ_33), move(SQ_25, SQ_35),
        };
        run_script("K4/5/2k2/5/2R2 w - 1", cycle, -1,
                   "sente perpetual check -> sente loses");
    }
    {
        // (c) 後手の手が王手 (飛 (1,1)->(3,1)) と非王手 ((3,1)->(1,1))
        // の両方を含む周期。通常の千日手として先手負け。
        const Move cycle[4] = {
            move(SQ_33, SQ_23), move(SQ_31, SQ_11),
            move(SQ_23, SQ_33), move(SQ_11, SQ_31),
        };
        run_script("2r2/5/2K2/5/4k b - 1", cycle, -1,
                   "mixed cycle -> sente loses");
    }
    Tee<<"test_draw_uec: OK (gote perpetual +1 / sente perpetual -1 / mixed -1)\n";
}

// 実行時の探索パラメータを1行で標準出力する（Tee 経由で log.log にも残る）。
inline void print_search_stats(const char *mode) {
    const auto calls = g_search_call_total.exchange(0);
    const auto leaves = g_search_leaf_total.exchange(0);
    const auto descents = g_descent_path_total.exchange(0);
    const auto terminal_descents = g_descent_terminal_total.exchange(0);
    Tee<<"SEARCH_STATS mode="<<mode
       <<" searches="<<calls
       <<" leaves="<<leaves
       <<" mean_leaves="<<(calls > 0 ? static_cast<double>(leaves) / static_cast<double>(calls) : 0.0)
       <<" descents="<<descents
       <<" terminal_descents="<<terminal_descents
       <<"\n";
}

void print_search_params(const int num) {
    Tee<<"PARAMS"
       <<" games="<<num
       <<" workers="<<SelfPlayWorker::NUM
       <<" use_descent="<<(USE_DESCENT ? 1 : 0)
       <<" batch_predict="<<(ubfm::g_use_batch_predict ? 1 : 0)
       <<" po_num="<<g_selfplay_po
       <<" kind="<<search_kind_name(g_selfplay_kind)
       <<" version=2026-12-25descent2"
       <<" budget=exact"
       <<" epsilon=0.1"          // choice_best_move_e_greedy の rand_double() < 0.1
       <<" random_start=0.5"     // selfplay() の rand_double() < 0.5（ランダム進行局面 / 平手）
       <<" random_plies=4..20"   // generate_random_position
       <<" vl_batch=8"           // ubfm::UBFMSearcherLocal::VL_BATCH_SIZE
       <<" vl_weight=0.5"        // ubfm::UBFMSearcherLocal::VL_WEIGHT
       <<" vl_noise_sigma=0.2"   // ubfm.hpp next_child_vl の rand_gaussian(0, 0.2)
       <<" mate_depth=5"         // ubfm.hpp predict の mate_search(pos, 5)
       <<" mated_depth=4"        // 同 mated_search(pos, 4)
       <<" feat_size="<<nn::FEAT_SIZE
       <<" score_win=0.9999-ply/2000"
       <<" draw_rule=rep:sente_lose,perp:checker_lose,ply400:draw"
       <<"\n";
}

void execute_selfplay(const int num, const int po_num,
                      const SearchKind kind = SearchKind::UBFM) {
    g_selfplay_po = po_num;
    g_selfplay_kind = kind;
    g_thread_counter = 0;
    g_selfplay_info.init();
    g_selfplay_info.set_limit(num);

    ubfm::g_use_batch_predict = true;
    print_search_params(num);
    model::g_batch_predictor.start(0, 128, 1000);

    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].init();
    }
    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].run_descent();
    }
    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].join();
    }

    model::g_batch_predictor.stop();
    ubfm::g_use_batch_predict = false;

    Tee<<g_selfplay_info.str();
    print_search_stats("selfplay");
}

void SelfPlayWorker::run_probe() {
    ASSERT(this->worker.size() > 0);
    this->worker[0].run_probe();
}

void DescentSearcherLocal::run_probe() {
    this->thread = new std::thread([this]() {
        this->probe_loop();
    });
}

void DescentSearcherLocal::probe_loop() {
    for (auto idx = static_cast<size_t>(this->thread_id);
         idx < g_probe_items.size();
         idx += SelfPlayWorker::NUM) {
        auto &item = g_probe_items[idx];
        auto pos = sfen::sfen(item.sfen);
        this->global->clear_tree();
        this->po_num = g_probe_po;
        this->kind = g_probe_kind;
        this->c_puct = g_probe_c_puct;
        auto child = this->probe_search(pos);
        if (child == nullptr) {
            item.ok = 0;
            continue;
        }
        item.root_w = this->root_node()->w;
        item.child_sfen = sfen_str(child->pos);
        item.ok = 1;
    }
}

ubfm::Node *DescentSearcherLocal::probe_search(game::Position &pos) {
    this->root_node()->pos = pos;
    if (this->kind == SearchKind::PUCT) {
        this->search_puct(this->po_num);
    } else if (this->kind == SearchKind::DESCENT) {
        this->search_descent_batched(this->po_num);
    } else {
        this->search_descent(this->po_num);
    }
    if (this->root_node()->child_len == 0) {
        return nullptr;
    }
    if (this->kind == SearchKind::PUCT) {
        return this->choice_best_move_puct();
    }
    return this->choice_best_move_probe();
}

ubfm::Node *DescentSearcherLocal::choice_best_move_probe() {
    // ε グリーディから探索的な要素 (10% ランダムと微小乱数) を除いた
    // 決定的 argmax。probe は「探索が本番で選ぶ手」を測る。
    std::vector<nn::NNScore> scores;
    REP(i, this->root_node()->child_len) {
        scores.push_back(nn::NNScore(0.0));
    }
    REP(i, this->root_node()->child_len) {
        auto child = this->root_node()->child(i);
        if (child->is_resolved()) {
            if (child->is_lose()) {
                REP(j, this->root_node()->child_len) {
                    scores[j] = nn::NNScore(0.0);
                }
                scores[i] = ubfm::score_win(0);
                break;
            } else if (child->is_draw()) {
                scores[i] = nn::NNScore(0.0);
            } else if (child->is_win()) {
                scores[i] = ubfm::score_lose(0);
            }
        } else {
            scores[i] = -child->w;
        }
    }
    auto iter = std::max_element(scores.begin(), scores.end());
    auto index = std::distance(scores.begin(), iter);
    auto child = this->root_node()->child(index);
    this->root_node()->best_move = child->parent_move;
    return child;
}

void execute_probe(const std::string &sfen_path, const int po_num,
                   const SearchKind kind, const double c_puct) {
    // 局面ファイル: 1行1局面 (SFEN)。空行と # 始まりは無視。
    std::ifstream ifs(sfen_path);
    if (!ifs) {
        Tee<<"probe: 局面ファイルを開けません: "<<sfen_path<<"\n";
        return;
    }
    g_probe_po = po_num;
    g_probe_kind = kind;
    g_probe_c_puct = c_puct;
    g_probe_items.clear();
    std::string line;
    while (std::getline(ifs, line)) {
        if (line.empty() || line[0] == '#') {
            continue;
        }
        ProbeItem item;
        item.sfen = strip_sfen_prefix(line);
        g_probe_items.push_back(item);
    }
    g_thread_counter = 0;

    ubfm::g_use_batch_predict = true;
    Tee<<"PROBE_PARAMS"
       <<" positions="<<g_probe_items.size()
       <<" workers="<<SelfPlayWorker::NUM
       <<" use_descent="<<(USE_DESCENT ? 1 : 0)
       <<" batch_predict=1"
       <<" po_num="<<g_probe_po
       <<" kind="<<search_kind_name(g_probe_kind)
       <<" version=2026-12-25descent2"
       <<" c_puct="<<g_probe_c_puct
       <<" budget=exact"
       <<" epsilon=0"
       <<"\n";
    model::g_batch_predictor.start(0, 128, 1000);

    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].init();
    }
    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].run_probe();
    }
    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].join();
    }

    model::g_batch_predictor.stop();
    ubfm::g_use_batch_predict = false;

    for (const auto &item : g_probe_items) {
        if (item.ok) {
            std::ostringstream oss;
            oss<<"PROBE "<<item.sfen
               <<" "<<std::fixed<<std::setprecision(6)<<item.root_w
               <<" "<<item.child_sfen<<"\n";
            Tee<<oss.str();
        } else {
            Tee<<"PROBE_SKIP "<<item.sfen<<"\n";
        }
    }
    print_search_stats("probe");
}

void SelfPlayWorker::run_dump() {
    ASSERT(this->worker.size() > 0);
    this->worker[0].run_dump();
}

void DescentSearcherLocal::run_dump() {
    this->thread = new std::thread([this]() {
        this->dump_loop();
    });
}

// 木を preorder で集める（index 0 が root）。
inline void collect_nodes(ubfm::Node *node, std::vector<ubfm::Node*> &out) {
    out.push_back(node);
    if (node->child_len > 0) {
        REP(i, node->child_len) {
            collect_nodes(node->child(i), out);
        }
    }
}

// SFEN の空白を '_' に置換する (dump の1ノード1行形式のため)。
inline std::string sfen_escaped(const game::Position &pos) {
    auto s = sfen_str(pos);
    for (auto &c : s) {
        if (c == ' ') { c = '_'; }
    }
    return s;
}

// 木のテキスト化: TREE 行（root SFEN と root の w）に続き、ノードごとに
// 「N <idx> <sfen> <state> <w> <子数> <子 idx...>」、最後に END。
// state は ubfm::NodeState の int 値（Draw=0 / Win=1 / Lose=2 / Unknown=-1）。
inline std::string serialize_tree(ubfm::Node *root) {
    std::vector<ubfm::Node*> nodes;
    collect_nodes(root, nodes);
    std::unordered_map<ubfm::Node*, int> index;
    REP(i, static_cast<int>(nodes.size())) {
        index[nodes[i]] = i;
    }
    std::ostringstream oss;
    oss<<"TREE "<<sfen_escaped(root->pos)
       <<" "<<std::fixed<<std::setprecision(9)<<static_cast<double>(root->w)<<"\n";
    REP(i, static_cast<int>(nodes.size())) {
        auto *node = nodes[i];
        const auto n_child = std::max(node->child_len, 0);
        oss<<"N "<<i
           <<" "<<sfen_escaped(node->pos)
           <<" "<<static_cast<int>(node->state)
           <<" "<<std::fixed<<std::setprecision(9)<<static_cast<double>(node->w)
           <<" "<<n_child;
        REP(j, n_child) {
            oss<<" "<<index[node->child(j)];
        }
        oss<<"\n";
    }
    oss<<"END\n";
    return oss.str();
}

void DescentSearcherLocal::dump_loop() {
    for (auto idx = static_cast<size_t>(this->thread_id);
         idx < g_dump_items.size();
         idx += SelfPlayWorker::NUM) {
        auto &item = g_dump_items[idx];
        auto pos = sfen::sfen(item.sfen);
        this->global->clear_tree();
        this->po_num = g_dump_po;
        this->root_node()->pos = pos;
        this->search_descent(this->po_num);
        if (this->root_node()->child_len <= 0) {
            item.ok = 0;
            continue;
        }
        item.text = serialize_tree(this->root_node());
        item.ok = 1;
    }
}

void execute_dump(const std::string &sfen_path, const int po_num,
                  const std::string &out_path) {
    std::ifstream ifs(sfen_path);
    if (!ifs) {
        Tee<<"dump: 局面ファイルを開けません: "<<sfen_path<<"\n";
        return;
    }
    g_dump_po = po_num;
    g_dump_items.clear();
    std::string line;
    while (std::getline(ifs, line)) {
        if (line.empty() || line[0] == '#') {
            continue;
        }
        DumpItem item;
        item.sfen = strip_sfen_prefix(line);
        g_dump_items.push_back(item);
    }
    g_thread_counter = 0;

    ubfm::g_use_batch_predict = true;
    Tee<<"DUMP_PARAMS"
       <<" positions="<<g_dump_items.size()
       <<" workers="<<SelfPlayWorker::NUM
       <<" use_descent="<<(USE_DESCENT ? 1 : 0)
       <<" batch_predict=1"
       <<" po_num="<<g_dump_po
       <<" budget=exact"
       <<"\n";
    model::g_batch_predictor.start(0, 128, 1000);

    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].init();
    }
    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].run_dump();
    }
    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].join();
    }

    model::g_batch_predictor.stop();
    ubfm::g_use_batch_predict = false;

    std::ofstream ofs(out_path);
    if (!ofs) {
        Tee<<"dump: 出力ファイルを開けません: "<<out_path<<"\n";
        return;
    }
    ofs<<"DUMP_PARAMS positions="<<g_dump_items.size()
       <<" po_num="<<g_dump_po
       <<" workers="<<SelfPlayWorker::NUM<<"\n";
    auto n_ok = 0;
    for (const auto &item : g_dump_items) {
        if (item.ok) {
            ofs<<item.text;
            n_ok++;
        } else {
            ofs<<"TREE_SKIP "<<item.sfen<<"\n";
        }
    }
    Tee<<"dump: "<<n_ok<<"/"<<g_dump_items.size()
       <<" 木を "<<out_path<<" に書きました\n";
    print_search_stats("dump");
}

void SelfPlayWorker::init_match() {
    this->worker.clear();
    this->worker.shrink_to_fit();
    this->worker.emplace_back(g_thread_counter, 0, this);
    this->worker.emplace_back(g_thread_counter, 1, this);
    // 双方向リンクは再確保が済んだ後に張る（この後 emplace はしない）
    this->worker[0].match_partner = &this->worker[1];
    this->worker[1].match_partner = &this->worker[0];
    this->worker[0].kind = g_match_kind_a;
    this->worker[1].kind = g_match_kind_b;
    this->worker[0].c_puct = g_match_c_puct;
    this->worker[1].c_puct = g_match_c_puct;
    this->clear_tree();
    g_thread_counter++;
}

void SelfPlayWorker::run_match() {
    ASSERT(this->worker.size() > 0);
    this->worker[0].run_match();
}

void DescentSearcherLocal::run_match() {
    this->thread = new std::thread([this]() {
        this->match_loop();
    });
}

void DescentSearcherLocal::match_loop() {
    while (true) {
        const auto pair = g_match_pair_counter.fetch_add(1);
        if (pair >= g_match_pairs) {
            break;
        }
        auto &line = this->game_line;
        if (pair % 2 == 0) {
            line.reset();
            line.slots[0] = sfen::hirate();
        } else {
            generate_random_position(line);
        }
        const auto start_sfen = sfen_str(line.slots[line.start]);
        REP(swap, 2) {
            const bool a_is_sente = (swap == 0);
            auto ply = 0;
            const auto result = this->play_match_game(line, a_is_sente, ply);
            g_match_info.add(pair, start_sfen, a_is_sente, result, ply);
        }
    }
}

int DescentSearcherLocal::play_match_game(GameLine &line,
                                          const bool a_is_sente,
                                          int &ply_out) {
    // ペアの 2 局目は開始スロットから再生する (進行スロットは上書きされる)。
    line.cur = line.start;
    while (true) {
        auto &pos = line.current();
        const auto result_sente = game_result_uec(pos);
        if (result_sente != 99) {
            ply_out = pos.ply();
            if (result_sente == 0) {
                return 0;
            }
            // 先手が勝っていて A が先手なら A の勝ち
            const bool sente_won = (result_sente > 0);
            return (sente_won == a_is_sente) ? 1 : -1;
        }
        const bool sente_turn = (pos.turn() == BLACK);
        auto *searcher = (sente_turn == a_is_sente) ? this : this->match_partner;
        ASSERT(searcher != nullptr);
        this->global->clear_tree();
        searcher->po_num = g_match_po;
        auto *child = searcher->probe_search(pos);
        if (child == nullptr) {
            // 合法手があるのに探索が手を返さない場合は来ないはず。
            // 安全側として引き分けに倒す。
            ply_out = pos.ply();
            return 0;
        }
        // Step 2: 木から局面を取り出さない (木は手ごとに破棄され、
        // child->pos の prev_ チェーンが宙に浮く)。選ばれた手を
        // ライン側で進めることで同じ局面が正しいチェーン付きで得られる。
        line.advance(child->parent_move);
    }
}

void execute_match(const int num_games, const int po_num,
                   const SearchKind kind_a, const SearchKind kind_b,
                   const double c_puct) {
    g_match_po = po_num;
    g_match_kind_a = kind_a;
    g_match_kind_b = kind_b;
    g_match_c_puct = c_puct;
    g_match_pairs = num_games / 2;
    g_match_pair_counter.store(0);
    g_match_info.init();
    g_match_info.total = g_match_pairs * 2;
    g_thread_counter = 0;

    // バッチ予測はスロット0固定なので使わない（モデル振り分けのため）。
    ubfm::g_use_batch_predict = false;
    Tee<<"MATCH_PARAMS"
       <<" version=2026-12-25descent2"
       <<" model_a="<<g_match_name_a
       <<" model_b="<<g_match_name_b
       <<" kind_a="<<search_kind_name(g_match_kind_a)
       <<" kind_b="<<search_kind_name(g_match_kind_b)
       <<" c_puct="<<g_match_c_puct
       <<" games="<<(g_match_pairs * 2)
       <<" pairs="<<g_match_pairs
       <<" workers="<<SelfPlayWorker::NUM
       <<" po_num="<<g_match_po
       <<" budget=exact"
       <<" epsilon=0"
       <<" batch_predict=0"
       <<" start=hirate/random alternating by pair, shared within pair"
       <<" draw_rule=rep:sente_lose,perp:checker_lose,ply400:draw"
       <<"\n";

    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].init_match();
    }
    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].run_match();
    }
    REP(i, SelfPlayWorker::NUM) {
        selfplay::g_selfplay_worker[i].join();
    }

    for (const auto &line : g_match_info.lines) {
        Tee<<line<<"\n";
    }
    const auto decisive = g_match_info.a_win + g_match_info.b_win;
    const auto decisive_rate = decisive > 0
        ? static_cast<double>(g_match_info.a_win) / decisive : 0.0;
    const auto score_rate = g_match_info.games > 0
        ? (g_match_info.a_win + 0.5 * g_match_info.draw) / g_match_info.games
        : 0.0;
    Tee<<"MATCH_RESULT"
       <<" games="<<g_match_info.games
       <<" a_win="<<g_match_info.a_win
       <<" b_win="<<g_match_info.b_win
       <<" draw="<<g_match_info.draw
       <<" decisive_rate_a="<<std::fixed<<std::setprecision(4)<<decisive_rate
       <<" score_rate_a="<<std::fixed<<std::setprecision(4)<<score_rate
       <<"\n";
    const auto dec_s = g_match_info.a_win_sente + g_match_info.b_win_sente;
    Tee<<"MATCH_RESULT_A_SENTE"
       <<" a_win="<<g_match_info.a_win_sente
       <<" b_win="<<g_match_info.b_win_sente
       <<" draw="<<g_match_info.draw_sente
       <<" decisive_rate_a="<<std::fixed<<std::setprecision(4)
       <<(dec_s > 0 ? static_cast<double>(g_match_info.a_win_sente) / dec_s : 0.0)
       <<"\n";
    const auto dec_g = g_match_info.a_win_gote + g_match_info.b_win_gote;
    Tee<<"MATCH_RESULT_A_GOTE"
       <<" a_win="<<g_match_info.a_win_gote
       <<" b_win="<<g_match_info.b_win_gote
       <<" draw="<<g_match_info.draw_gote
       <<" decisive_rate_a="<<std::fixed<<std::setprecision(4)
       <<(dec_g > 0 ? static_cast<double>(g_match_info.a_win_gote) / dec_g : 0.0)
       <<"\n";
    print_search_stats("match");
}

void SelfPlayWorker::init() {
    this->worker.clear();
    this->worker.shrink_to_fit();
    this->worker.emplace_back(g_thread_counter,0,this);
    this->clear_tree();
    g_thread_counter++;
}

void SelfPlayWorker::run_descent() {
    ASSERT(this->worker.size() > 0);
    this->worker[0].run_descent();
}

void SelfPlayWorker::join() {
    ASSERT(this->worker.size() > 0);
    this->worker[0].join();
}

void DescentSearcherLocal::run_descent() {
    this->thread = new std::thread([this]() {
        this->selfplay();
    });
}
void DescentSearcherLocal::search_descent(const uint32 simulation_num) {
    auto i = 0u;
    for (;;) {
        if (this->interrupt_descent(i, simulation_num)) break;

        // 予算の残りでバッチを切り取る (どうぶつ版 2026-11-25 の修正):
        // 実際の葉数が公称 po を超えないようにする。
        const auto remaining = static_cast<long long>(simulation_num)
                               - static_cast<long long>(i);
        const int batch_size = static_cast<int>(
            std::min(remaining, static_cast<long long>(VL_BATCH_SIZE)));
        std::vector<ubfm::VLLeafInfo> leaves;
        for (int b = 0; b < batch_size; b++) {
            if (this->root_node()->is_resolved()) break;
            leaves.push_back(this->select_leaf_vl(this->root_node()));
        }
        if (leaves.empty()) break;

        this->predict_batch_leaves(leaves);
        this->backup_vl(leaves);
        i += static_cast<uint32>(leaves.size());
    }
    g_search_call_total.fetch_add(1);
    g_search_leaf_total.fetch_add(static_cast<long long>(i));
}


// Descent 版 (2026-12-25 descent2): 1回の降下で最善の子を辿って
// 終局・証明まで伸ばし、到達したら根へ minimax backup する。
// これを展開予算 po の範囲で繰り返す (旧 evaluate_descent の
// 「終局まで伸ばす」意味を保つ)。descent1 は po を8経路で分け合った
// ため po50 では各経路が数手しか伸びず終局信号が入らなかった。
// 展開時の子局面評価は predict_batch_leaves 経由で、自己対局では
// BatchPredictor が12ワーカー分を集約するのでバッチ効率は保たれる。
// 決着局面も含め全ノードを記録対象にする (配分は学習側で制御する)。
void DescentSearcherLocal::search_descent_batched(const uint32 simulation_num) {
    uint32 expansions = 0;
    uint32 descents = 0;
    uint32 terminal_descents = 0;
    while (expansions < simulation_num && !this->root_node()->is_resolved()) {
        if (descents > 0 && this->interrupt_descent(expansions, simulation_num)) break;
        std::vector<ubfm::Node*> path;
        auto *node = this->root_node();
        bool reached_terminal = false;
        while (true) {
            path.push_back(node);
            node->vl++;
            if (node->pos.is_draw()) {
                node->w = nn::NNScore(0.0);
                node->state = ubfm::NodeState::NodeDraw;
                reached_terminal = true;
                break;
            }
            if (node->pos.is_lose()) {
                node->w = ubfm::score_lose(node->ply);
                node->state = ubfm::NodeState::NodeLose;
                reached_terminal = true;
                break;
            }
            if (node->is_resolved()) {
                reached_terminal = true;
                break;
            }
            if (node->is_terminal()) {
                if (expansions >= simulation_num) break;
                this->expand(node);
                ubfm::VLLeafInfo info;
                info.leaf = node;
                info.path = path;
                info.needs_predict = true;
                std::vector<ubfm::VLLeafInfo> leaves;
                leaves.push_back(std::move(info));
                this->predict_batch_leaves(leaves);
                expansions++;
                this->update_node(node);
                if (node->is_resolved()) {
                    reached_terminal = true;
                    break;
                }
            }
            auto *next = this->next_child_vl(node);
            if (next == nullptr) {
                reached_terminal = node->is_resolved();
                break;
            }
            node = next;
            if (path.size() >= 512) break;
        }
        for (auto *n : path) {
            n->vl--;
            n->n++;
        }
        for (int i = static_cast<int>(path.size()) - 1; i >= 0; i--) {
            auto *n = path[static_cast<size_t>(i)];
            if (n->child_len > 0) this->update_node(n);
        }
        descents++;
        if (reached_terminal) terminal_descents++;
    }
    g_search_call_total.fetch_add(1);
    g_search_leaf_total.fetch_add(static_cast<long long>(expansions));
    g_descent_path_total.fetch_add(static_cast<long long>(descents));
    g_descent_terminal_total.fetch_add(static_cast<long long>(terminal_descents));
}

// PUCT (2026-12-15): 1 シミュレーション = 葉1つの展開で、po の意味は
// UBFM と同じ。展開時の全子一括評価・詰み判定・証明伝播 (update_node)
// も UBFM と共通で、差は降下選択 (PUCT) と backup (平均) だけ。
// 逐次実行 (仮想損失バッチなし) なので決定的。
void DescentSearcherLocal::search_puct(const uint32 simulation_num) {
    auto i = 0u;
    for (;;) {
        if (this->interrupt_descent(i, simulation_num)) break;
        auto info = this->select_leaf_puct(this->root_node());
        std::vector<ubfm::VLLeafInfo> leaves;
        leaves.push_back(std::move(info));
        this->predict_batch_leaves(leaves);
        this->backup_puct(leaves[0]);
        i += 1;
    }
    g_search_call_total.fetch_add(1);
    g_search_leaf_total.fetch_add(static_cast<long long>(i));
}

ubfm::VLLeafInfo DescentSearcherLocal::select_leaf_puct(ubfm::Node *root) {
    ubfm::VLLeafInfo info;
    info.needs_predict = false;
    auto *node = root;
    while (true) {
        info.path.push_back(node);
        node->vl++;
        if (node->pos.is_draw()) {
            node->w = nn::NNScore(0.0);
            node->state = ubfm::NodeState::NodeDraw;
            info.leaf = node;
            return info;
        }
        if (node->pos.is_lose()) {
            node->w = ubfm::score_lose(node->ply);
            node->state = ubfm::NodeState::NodeLose;
            info.leaf = node;
            return info;
        }
        if (node->is_resolved()) {
            info.leaf = node;
            return info;
        }
        if (node->is_terminal()) {
            this->expand(node);
            info.needs_predict = true;
            info.leaf = node;
            return info;
        }
        // PUCT 選択: Q + c_puct * prior * sqrt(親の訪問数) / (1 + 子の訪問数)
        // Q は親視点。未訪問の子は初期評価 -init_w を Q とする (FPU)。
        long long visit_sum = 0;
        REP(j, node->child_len) {
            visit_sum += node->child(j)->n;
        }
        const double sqrt_parent = std::sqrt(
            static_cast<double>(std::max<long long>(visit_sum, 1)));
        ubfm::Node *best_child = nullptr;
        double best_score = -1e100;
        REP(j, node->child_len) {
            auto *child = node->child(j);
            double q;
            if (child->is_resolved()) {
                if (child->is_lose()) {
                    q = -static_cast<double>(child->w);  // 相手の負け確定
                } else if (child->is_win()) {
                    continue;  // 相手の勝ち確定は選ばない
                } else {
                    q = 0.0;  // 引き分け確定
                }
            } else if (child->q_n > 0) {
                q = -(child->q_sum / static_cast<double>(child->q_n));
            } else {
                q = -static_cast<double>(child->init_w);
            }
            // 証明済みの子は値が確定しているので探索ボーナスなし。
            const double u = child->is_resolved() ? 0.0
                : this->c_puct * child->prior * sqrt_parent
                      / (1.0 + static_cast<double>(child->n));
            const double score = q + u;
            if (score > best_score) {
                best_score = score;
                best_child = child;
            }
        }
        if (best_child == nullptr) {
            // 全子が相手の勝ち確定 (update_node で解決済みのはずだが念のため)
            info.leaf = node;
            return info;
        }
        node = best_child;
    }
}

void DescentSearcherLocal::backup_puct(ubfm::VLLeafInfo &info) {
    auto *leaf = info.leaf;
    double value;
    if (info.needs_predict) {
        // 展開した葉の値 = 1手先読みのミニマックス値 (UBFM の初期値と同じ)。
        // 子の証明状態もここで葉へ伝播する。
        this->update_node(leaf);
        value = static_cast<double>(leaf->w);
    } else {
        value = static_cast<double>(leaf->w);
    }
    // 平均 backup: 葉から根へ符号を反転しながら q_sum へ加える。
    double cur = value;
    for (int idx = static_cast<int>(info.path.size()) - 1; idx >= 0; idx--) {
        auto *node = info.path[static_cast<size_t>(idx)];
        node->vl--;
        node->n++;
        node->q_sum += cur;
        node->q_n++;
        cur = -cur;
    }
    // 証明伝播と w (ミニマックス値) の維持は UBFM と共通。
    for (int idx = static_cast<int>(info.path.size()) - 1; idx >= 0; idx--) {
        auto *node = info.path[static_cast<size_t>(idx)];
        if (node->child_len > 0 && node != leaf) {
            this->update_node(node);
        }
    }
}

ubfm::Node *DescentSearcherLocal::choice_best_move_puct() {
    // 証明勝ち (子の負け確定) があればそれ。なければ訪問回数最大、
    // 同点は Q (親視点) 最大。AlphaZero / dlshogi と同じ選び方。
    ubfm::Node *best_child = nullptr;
    int best_n = -1;
    double best_q = -1e100;
    REP(j, this->root_node()->child_len) {
        auto *child = this->root_node()->child(j);
        if (child->is_resolved() && child->is_lose()) {
            best_child = child;
            break;
        }
        if (child->is_resolved() && child->is_win()) {
            continue;
        }
        const double q = (child->q_n > 0)
            ? -(child->q_sum / static_cast<double>(child->q_n))
            : -static_cast<double>(child->init_w);
        if (child->n > best_n
                || (child->n == best_n && q > best_q)) {
            best_child = child;
            best_n = child->n;
            best_q = q;
        }
    }
    if (best_child == nullptr) {
        // 全子が相手の勝ち確定なら最初の子 (何を指しても負け)
        best_child = this->root_node()->child(0);
    }
    this->root_node()->best_move = best_child->parent_move;
    return best_child;
}

void DescentSearcherLocal::evaluate_descent(ubfm::Node *node) {
    node->n++;
    ASSERT2(node->pos.is_ok(),{
        Tee<<node->pos<<std::endl;
    })
    ASSERT(std::fabs(node->w) <= 1);
    if (node->pos.is_draw()) {
        node->w = nn::NNScore(0.0);
        node->state = ubfm::NodeState::NodeDraw;
        return;
    }
    if (node->pos.is_lose()) {
        node->w = ubfm::score_lose(node->ply);
        node->state = ubfm::NodeState::NodeLose;
        return;
    }
    if (node->is_resolved()) {
        return;
    }
    if (node->is_terminal()) {
        this->expand(node);
        this->predict(node);
        this->update_node(node);
    }
    auto next_node = this->next_child(node);
    if (next_node != nullptr) {
        this->evaluate_descent(next_node);
        this->update_node(node);
    }
}
void DescentSearcherLocal::evaluate(ubfm::Node *node) {
    node->n++;
    ASSERT2(node->pos.is_ok(),{
        Tee<<node->pos<<std::endl;
    })
    ASSERT(std::fabs(node->w) <= 1);

    if (node->pos.is_draw()) {
        node->w = nn::NNScore(0.0);
        node->state = ubfm::NodeState::NodeDraw;
        return;
    }
    if (node->pos.is_lose()) {
        node->w = ubfm::score_lose(node->ply);
        node->state = ubfm::NodeState::NodeLose;
        return;
    }
    if (node->is_resolved()) {
        return;
    }
    if (node->is_terminal()) {
        this->expand(node);
        this->predict(node);
    } else {
        auto next_node = this->next_child(node);
        if (next_node == nullptr) {
            return;
        }
        this->evaluate(next_node);
    }
    this->update_node(node);
}

bool DescentSearcherLocal::interrupt_descent(const uint32 current_num, const uint32 simulation_num) const {
    if (this->root_node()->is_resolved()) {
        return true;
    }
    if (current_num >= simulation_num) {
        return true;
    }
    auto mated_num = 0;
    auto mate_num = 0;
    auto root_node = this->root_node();
    REP(i, root_node->child_len) {
        const auto child = root_node->child(i);
        if (-child->w <= -0.9) {
            mated_num++;
        }
        if (-child->w >= 0.9) {
            mate_num++;
        }
    }
    // 最低2回くらいはやる
    const auto can_stop = current_num > static_cast<uint32>(2 * root_node->child_len);
    // 全部負けなら終わり
    if (can_stop && mated_num == root_node->child_len) {
        return true;
    }
    // 1手以外は全部負けなら終わり
    if (can_stop && mated_num + 1 == root_node->child_len) {
        return true;
    }
    //勝ちを見つけたら終わり
    if (can_stop && mate_num > 0) {
        return true;
    }
    return false;
}

void DescentSearcherLocal::add_replay_buffer(ubfm::Node *node, const int depth) {
    this->replay_buffer.push_back_with_depth(sfen_str(node->pos), node->w, depth,
                                             static_cast<int>(node->state));
    REP(i, node->child_len) {

        ASSERT(i>=0);
        ASSERT(i<node->child_len);
        auto child = node->child(i);

        if (child->is_terminal() && !child->is_resolved()) {
            continue;
        }
        this->add_replay_buffer(child, depth + 1);
    }
}

Move DescentSearcherLocal::execute_descent(game::Position &pos) {
    this->root_node()->pos = pos;
    if (this->kind == SearchKind::DESCENT) {
        this->search_descent_batched(this->po_num);
    } else {
        this->search_descent(this->po_num);
    }
    this->choice_best_move_e_greedy();
    if (USE_DESCENT) {
        this->add_replay_buffer(this->root_node(), 0);
    } else {
        const auto w = this->root_node()->w;
        this->replay_buffer.push_back(sfen_str(this->root_node()->pos), w,
                                      static_cast<int>(this->root_node()->state));
    }
   return this->root_node()->best_move;
}

void DescentSearcherLocal::choice_best_move_e_greedy() {

    std::vector<nn::NNScore> scores;
    REP(i, this->root_node()->child_len) {
        scores.push_back(nn::NNScore(0.0));
    }
    auto find_resolved_flag = false;
    REP(i, this->root_node()->child_len) {
        auto child = this->root_node()->child(i);
        if (child->is_resolved()) {
            if (child->is_lose()) {
                REP(i, this->root_node()->child_len) {
                    scores[i] = nn::NNScore(0.0);
                }
                scores[i] = ubfm::score_win(0);
                find_resolved_flag = true;
                break;
            } else if (child->is_draw()) {
                scores[i] = nn::NNScore(0.0) + (rand_double() / 1000);
            } else if (child->is_win()) {
                scores[i] = ubfm::score_lose(0) + (rand_double() / 1000);
            }
        } else {
            scores[i] = -child->w;
        }
    }
    auto index = -1;
    if (!find_resolved_flag && rand_double() < 0.1) {
        index = my_rand(this->root_node()->child_len);
    } else {
        auto iter = std::max_element(scores.begin(), scores.end());
        index = std::distance(scores.begin(), iter);
    }
    auto child = this->root_node()->child(index);
    this->root_node()->best_move = child->parent_move;
}

void DescentSearcherLocal::choice_best_move_count() {
    std::vector<double> scores;
    std::vector<uint64> num;
    REP(i, this->root_node()->child_len) {

        ASSERT(i>=0);
        ASSERT(i<this->root_node()->child_len);
        auto child = this->root_node()->child(i);
        const auto r = 1;
        scores.push_back((1 / std::sqrt(r)));
        num.push_back(r);
    }
    REP(i, this->root_node()->child_len) {
        ASSERT(i>=0);
        ASSERT(i<this->root_node()->child_len);
        auto child = this->root_node()->child(i);
        const auto reward = scores[i] * 0.8;
        if (child->is_resolved()) {
            if (child->is_lose()) {
                REP(i, this->root_node()->child_len) {
                    scores[i] = 0;
                }
                scores[i] = 1;
                break;
            } else if (child->is_draw()) {
                scores[i] = 0;
            } else if (child->is_win()) {
                scores[i] = -1.0 ;
            }
        } else {
            scores[i] = - child->w + reward;
        }
    }
    auto index = -1;
    auto iter = std::max_element(scores.begin(), scores.end());
    index = std::distance(scores.begin(), iter);

    ASSERT(index>=0);
    ASSERT(index<this->root_node()->child_len);
    auto child = this->root_node()->child(index);
    this->root_node()->best_move = child->parent_move;
    this->root_node()->w = -child->w;
}
void DescentSearcherLocal::choice_best_move_ordinal() {

    std::vector<nn::NNScore> scores;
    REP(i, this->root_node()->child_len) {
        scores.push_back(nn::NNScore(0.0));
    }
    auto find_resolved_flag = false;
    REP(i, this->root_node()->child_len) {
        auto child = this->root_node()->child(i);
        if (child->is_resolved()) {
            if (child->is_lose()) {
                REP(i, this->root_node()->child_len) {
                    scores[i] = nn::NNScore(0.0);
                }
                scores[i] = ubfm::score_win(0);
                find_resolved_flag = true;
                break;
            } else if (child->is_draw()) {
                scores[i] = nn::NNScore(0.0) + (rand_double() / 1000);
            } else if (child->is_win()) {
                scores[i] = ubfm::score_lose(0) + (rand_double() / 1000);
            }
        } else {
            scores[i] = static_cast<nn::NNScore>(child->n) + (rand_double() / 10);
        }
    }
    auto index = -1;
    if (!find_resolved_flag) {
        double prob = 1;
        while(prob > 0.7) {
            auto iter = std::max_element(scores.begin(), scores.end());
            index = std::distance(scores.begin(), iter);
            scores[index] = static_cast<nn::NNScore>(-1);
            prob = rand_double();
        }
    } else {
        auto iter = std::max_element(scores.begin(), scores.end());
        index = std::distance(scores.begin(), iter);
    }
    auto child = this->root_node()->child(index);
    this->root_node()->best_move = child->parent_move;

}

void DescentSearcherLocal::choice_best_move_softmax() {
    std::vector<nn::NNScore> scores;
    REP(i, this->root_node()->child_len) {
        scores.push_back(nn::NNScore(0.0));
    }
    auto find_resolved_flag = false;
    auto max_score = nn::NNScore(-1);
    REP(i, this->root_node()->child_len) {
        auto child = this->root_node()->child(i);
        if (child->is_resolved()) {
            if (child->is_lose()) {
                REP(i, this->root_node()->child_len) {
                    scores[i] = nn::NNScore(0.0);
                }
                scores[i] = ubfm::score_win(0);
                find_resolved_flag = true;
                break;
            } else if (child->is_draw()) {
                scores[i] = child->n;
            } else if (child->is_win()) {
                scores[i] = 0;
            }
        } else {
            scores[i] = child->n;
        }
        if (scores[i] > max_score) {
            max_score = scores[i];
        }
    }
    for(auto i = 0u; i < scores.size(); i++) {
        scores[i] = std::exp((scores[i] - max_score)/2);
    }
    auto index = -1;
    if (!find_resolved_flag ) {
        index = my_choice(scores);
    } else {
        auto iter = std::max_element(scores.begin(), scores.end());
        index = std::distance(scores.begin(), iter);
    }
    auto child = this->root_node()->child(index);
    this->root_node()->best_move = child->parent_move;
}

void DescentSearcherLocal::choice_best_move_random() {
    std::vector<nn::NNScore> scores;
    REP(i, this->root_node()->child_len) {
        scores.push_back(nn::NNScore(0.0));
    }
    REP(i, this->root_node()->child_len) {
        auto child = this->root_node()->child(i);
        if (child->is_resolved()) {
            if (child->is_lose()) {
                REP(i, this->root_node()->child_len) {
                    scores[i] = nn::NNScore(0.0);
                }
                scores[i] = ubfm::score_win(0);
                break;
            } else if (child->is_draw()) {
                scores[i] = rand_double();
            } else if (child->is_win()) {
                scores[i] = rand_double()/1000;
            }
        } else {
            scores[i] = rand_double();
        }
    }
    auto iter = std::max_element(scores.begin(), scores.end());
    auto index = std::distance(scores.begin(), iter);
    auto child = this->root_node()->child(index);
    this->root_node()->best_move = child->parent_move;
}

void DescentSearcherLocal::choice_best_move_greedy() {

    std::vector<nn::NNScore> scores;
    REP(i, this->root_node()->child_len) {
        scores.push_back(nn::NNScore(0.0));
    }
    REP(i, this->root_node()->child_len) {
        auto child = this->root_node()->child(i);
        if (child->is_resolved()) {
            if (child->is_lose()) {
                REP(i, this->root_node()->child_len) {
                    scores[i] = nn::NNScore(0.0);
                }
                scores[i] = ubfm::score_win(0);
                break;
            } else if (child->is_draw()) {
                scores[i] = child->n + (rand_double() / 1000);
            } else if (child->is_win()) {
                scores[i] = 0;
            }
        } else {
            scores[i] = child->n + (rand_double() / 1000);
        }
    }
    auto iter = std::max_element(scores.begin(), scores.end());
    auto index = std::distance(scores.begin(), iter);
    auto child = this->root_node()->child(index);
    this->root_node()->best_move = child->parent_move;
}

void DescentSearcherLocal::selfplay() {
    Tee<<"start selfplay\n";
    for(auto i = 0; !g_selfplay_info.is_end() ; i++) {
        auto &line = this->game_line;
        if (rand_double() < 0.5) {
            generate_random_position(line);
        } else {
            line.reset();
            line.slots[0] = sfen::hirate();
        }
        this->replay_buffer.open();
        // 開始局面の手番を固定する。overwrite_result は最初のレコードの
        // 手番視点の結果を要求するため、終局時にここで変換する。
        const bool start_sente_turn = (line.current().turn() == BLACK);
        while(true) {
            auto &pos = line.current();
#if DEBUG_OUT
            Tee<<"自己対局("<<this->thread_id<<")："<<i<<":"<<pos.ply()<<std::endl;
            Tee<<pos<<std::endl;
#endif
            this->global->clear_tree();

            const auto result = game_result_uec(pos);
            if (result != 99) {
                // result は先手視点: +1 先手勝ち / 0 引き分け / -1 先手負け
                g_selfplay_info.inc(result, pos.ply());
                this->replay_buffer.overwrite_result(
                    static_cast<double>(start_sente_turn ? result : -result));
                this->replay_buffer.write_data();
                this->replay_buffer.close();
                break;
            }
            this->po_num = g_selfplay_po;
            this->kind = g_selfplay_kind;

            auto best_move = execute_descent(pos);

            line.advance(best_move);
        }
        // 進捗表示は SelfPlayInfo::inc() 側 (PROGRESS 行) に一本化した
    }
    g_selfplay_info.dump();
}
}
#endif
