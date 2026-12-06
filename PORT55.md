# どうぶつ将棋スタックの55将棋への移植メモ (2026-11-26)

cpp_animal_shogi（どうぶつ将棋）の UBFM探索 + ONNXモデル + 自己対局 +
学習まわりを cpp_55shogi に移植した記録。設計判断と、移植中に出た
55側コアの不具合修正、既知の簡略化をここに残す。

## 変更ファイル

### 移植（全面書き換え）
- `ai/nn.hpp` — 特徴量 42ch（下記）
- `ai/model.hpp` — ONNX Runtime 推論。どうぶつ版から移植し、oracle 依存を除去。
  入力契約: `"input"` float32 (N, 42, 5, 5) → 出力 `"value"` (N, 1)、opset 17、
  モデルは `./model/best_single.onnx`。GPU_NUM=2、`load_model(id, path)` は対局モード用。
- `ai/ubfm.hpp` — 現在のどうぶつ版 UBFM（exact budget、VLバッチ探索）。
  CN（共謀数）関連は除去（どうぶつ側で終了したライン）。
  どうぶつ版にあった `is_win` 終端分岐は削除した。**55 の `Position::is_win()` は
  「手番側が王手をかけている」という意味で、終局ではない**ため。
  勝敗は相手側の `is_lose()`（詰み）でのみ現れる。
- `ai/selfplay.hpp` — 自己対局 / probe / dump / 対局（match）の4モード。
  レコード形式は下記。千日手判定は UEC ルール（下記）。
- `ai/main.cpp` — CLI: `./cpp_55shogi <games> [po]`（自己対局）、
  `probe <sfen_file> [po]`、`dump <sfen_file> [po] [out]`、
  `match <a.onnx> <b.onnx> <games> [po]`、`test`（従来の生成・詰みテスト）。
- `ai/CMakeLists.txt` — libtorch 依存を除去し ONNX Runtime（~/onnxruntime-1.20.0）に変更。
- `learn/gamelibs.cpp` / `learn/game.py` — pybind11 バインディングとラッパー。
  55 には `hash::from_hash` がないため、局面の生成・同一性は SFEN 経由。
- `learn/single_network.py` — 入力 (5, 5, 42)、価値ヘッド幅は 5*5*8=200
  （どうぶつ版の 3*4*5*8 に対応させただけで、意味のある数ではない）。
- `learn/export_onnx.py` — h5 → onnx 変換と torch/ORT 一致確認。
- `learn/train_network.py` — 最小の学習スクリプト。損失はどうぶつ版 train_arm.py と同じ
  λ 混合（探索値 s と結果 r）。既定で引き分け局のレコード（r=0）を除外。
  実験用の本格ハーネス（シード・世代管理）は未整備。
- `learn/make.sh` — gamelibs のビルドを C++20 化。

### 55側コアの不具合修正（移植中に発見）
- `ai/common.hpp` `invert_sq`: `Square(46) - sq` → `Square(56) - sq`。
  旧値では回転した駒が壁マスに飛んでいた。
- `ai/game.hpp` `Position::rotate()` / `mirror()`: 旧実装は square_ しか書かず
  piece_list 等を再構築しないため、**空の盤**を返していた。駒配列からの
  コンストラクタ経由で再構築するよう書き換え。修正後、回転局面の特徴量が
  元局面と完全一致することを確認。
  ※ invert_sq / mirror_sq の使用箇所は mirror/rotate のみで、着手生成への影響なし。
- `ai/sfen.hpp`: インクルードガード追加。
- `ai/util.hpp` `my_choice`: int 専用だったものをどうぶつ版のテンプレート版に変更。

### 注意：条件付きの地雷（CMake ビルドでは無害）
- **`ai/common.hpp` の `#elif NDEBUG`（638行付近）はそのまま**。
  単独では合法だが、util.hpp が「NDEBUG が未定義なら空で #define する」
  行を持っているため、-D フラグなしで素の g++ でコンパイルすると
  `#elif` の式が空になってエラーになる（こちらの検証用ビルドで踏んだ）。
  CMake 経由では Release が -DNDEBUG=1 を付け、Debug では `#if DEBUG`
  側が選ばれて `#elif` が評価されないため、どちらも無害。
  気になるなら `#elif defined(NDEBUG)` が堅い形。

## 設計判断（要確認ポイント）

1. **特徴量 42ch**: 盤上10種（歩・銀・金・角・飛・玉・と・成銀・成角・成飛）×
   自分/相手 = 20、持ち駒5種 × 自分/相手 × 2プレーン = 20、
   王手がかかっているか 自分/相手 = 2。どうぶつ版にあった「利き」の面は、
   55 の attack.hpp で Attacker がコメントアウトされているため入れていない。
   **持ち駒は各種最大2枚になる**（訂正: 初版では「1枚まで」と誤って二値に
   していた）。各駒種は両軍1枚ずつ合計2枚しかないが、自分の駒が取られ→
   打たれ→取り返す間に相手の同種の駒も取れば、2枚とも自分の持ち駒になる。
   ランダム対局でも数局に一度は出る普通の事象（実測: 5局中3局で出現）。
   符号化はどうぶつ版 CALC_FEAT_HAND と同じ累積方式（1枚→1枚目プレーン、
   2枚→両プレーン）。
2. **特徴量の向き**: 手番側の視点にそろえて統一した（どうぶつ版の
   「先手は素のマス、後手は反転マス」という色ごとの混在方式は踏襲していない）。
   実装は Position::rotate() を使わず、マスの座標変換（invert_sq）だけで
   行う（ユーザーの指摘により変更: rotate() は Position 全体を再構築する
   ため重い）。rotate 版との同値性をランダム対局 48,394 局面で全数確認し、
   特徴量生成は実測で約7.3倍速くなった（10,949 → 1,495 ns/回、このVMでの
   参考値）。rotate()/mirror() 自体の修正はコアの不具合修正として残す。
3. **レコード形式**: `{"p": SFEN文字列, "s": 探索値, "r": 結果, "d": 木の深さ}`。
   ハッシュキーは 32bit で逆引きもないため使わない。
   SFEN は `sfen::out_sfen` の `"sfen "` 接頭辞を除いた素の形で保存する
   （接頭辞付き文字列を `sfen::sfen` に渡すと空盤に誤読される。probe/dump の
   入力側では接頭辞付きも受け付ける）。
   なお SFEN の手数は往復で保持されない（パース後に out_sfen すると 1 になる）。
   局面の同一性には影響しない。
4. **UEC ルールの判定**（`game_result_uec()`）: 詰み → 400手上限（is_draw_short）
   = 引き分け → 千日手 = **先手の負け** の順で判定。
   **王手千日手の区別は v1 では未実装**（Position に王手履歴がないため、
   千日手は一律に先手負け）。探索内部の千日手は従来どおり引き分け（0）扱いで、
   UEC 判定は対局の決着にのみ使う。
5. **ランダム初期局面**: どうぶつ版のランダム駒配置は使えず、平手から
   4〜20手ランダムに指した局面にした。自己対局は平手 50% / ランダム 50%、
   対局モードはペアごとに平手/ランダムを交互（同一局面・色入れ替え）。
6. **移植しなかったもの**: CN 関連、oracle 関連、bishop_learning、
   test_ubfm（from_hash 依存）。SelfPlayWorker::NUM は 12（現在のどうぶつ版）。

## 追加変更

- 2026-11-26: 自己対局の進捗表示を追加（`ai/selfplay.hpp` の SelfPlayInfo）。
  全体の 1/20 ごとに `PROGRESS [時刻] games=完了/上限 (pct%) elapsed=経過s
  speed=局/時 eta=残り見込みs win/lose/draw avg_ply` の1行が標準出力
  （Tee 経由でログにも）出る。従来のスレッド0の100局ごとの表示は廃止。
  上限はワーカーの進行中対局の分だけ超えることがあり、その場合は
  パーセントも 100% を超えて正直に出る。
- 2026-11-27: 対局（match）モードにも進捗表示を追加。全体の 1/20 ごとに
  `MATCH_PROGRESS [時刻] games=完了/総数 (pct%) elapsed speed eta
  a_win/b_win/draw decisive_rate_a`（途中経過の勝率つき）が出る。
  MATCH_GAME の各行は終了後にまとめて出力される仕様のまま。

## 検証状況（この VM、スタブ ONNX ランタイム使用）

- 全体が g++ -std=c++20 でコンパイル可能（ORT はゼロを返すスタブヘッダで代用。
  実モデルでの推論確認は未実施 — 実機側で export_onnx.py の一致確認がそれを兼ねる）。
- Release ビルドで自己対局 12局指定 → 23局完走（ワーカーの上限チェック方式による
  オーバーシュートはどうぶつ版と同じ）。SEARCH_STATS の mean_leaves=9.38 ≤ po10 で
  exact budget を確認。レコードの SFEN・r=±1 の交互も確認。
- probe（3局面、接頭辞付き入力含む）・match（4局）動作確認。
- gamelibs をビルドし、Python からレコード SFEN の往復・特徴量 42×25・
  合法手14手（初期局面）を確認。
- 特徴量の単体確認: 初期局面の面合計、王手局面での王手面（手番を替えた対称性）、
  回転同値性（差分0）。
- 既存の DEBUG テスト（test_gen3）は移植後も実行中で、現時点でアサーション失敗なし（未完走）。

## 残っている旧スケルトン

`ai/search.hpp`、`ai/movecapture.hpp`、`learn/train_worker.py`、`learn/selfplay.sh` 等は
2023年のどうぶつ版コピーのままで、現行コードからは使われていない。混乱の元なので
削除するかどうかの判断が残っている。

## 履歴リファクタ（2026-12-06、Senpai 形式）

計画: `HISTORY_REFACTOR_PLAN.md`（v2）。`Position` の履歴保持を
`history_[1024]`（8 KB）から Senpai 2.0 と同じ「前局面へのポインタ
`prev_` + 自局面のキー `key_`」に置換した。`sizeof(Position)` は
11,168 → 2,992 バイト。あわせて:

- 千日手の成立を同一局面の 5 回目から 4 回目に修正（UEC ルール、
  `is_draw` の既定値 4 → 3）。
- 王手千日手を区別する: 千日手成立時に `prev_` チェーンの周期区間を
  辿り、各局面で `attack::in_checked` を計算して、かけ続けた側の
  負けにする（`gote_perpetual_check` / `game_result_uec`）。
- 将棋では取った駒が打ちで戻るため、Senpai の `p_rep`（不可逆手から
  の手数）による走査打ち切りは持ち込まない。走査はチェーン始端まで。

**今後の `next()` 呼び出しに対する寿命の規律**: `next()` は親局面の
アドレスを子の `prev_` に埋め込む。したがって `next()` は、子の寿命
より長生きする置き場所にある局面に対して呼ばなければならない
（探索木のノード、GameLine のスロット、生きているローカル）。
自己代入 `pos = pos.next(m)` は自己ループになるため禁止。対局の
進行は `selfplay::GameLine`（固定長 512 スロット）に保持し、対局
モードでは木から局面を取り出さず選ばれた手でラインを進める。
- Python 境界にも同じ寿命の地雷がある: gamelibs の `next` バインディング
  は、子局面の `prev_` が親の C++ オブジェクトを指すため、game.py の
  `state = state.next(...)` 型のループでは親が解放されて `is_draw` が
  解放済みメモリを読む (ASAN で heap-use-after-free を確認)。
  対策はバインディングへの `py::keep_alive<0, 1>()` 追加 (子が生きて
  いる間、親の Python オブジェクトを保持する)。
