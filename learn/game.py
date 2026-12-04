# 55将棋用ゲームラッパー (2026-11-26 v1)
# どうぶつ版 game.py から移植。局面の同一性は完全ハッシュではなく
# SFEN 文字列で扱う (55 の Zobrist は 32bit で逆引きもないため)。
import gamelibs
import random

MOVE_NONE = gamelibs.Move.MOVE_NONE

class MoveList:
    def __init__(self, ml = None):
        self.ml = gamelibs.MoveList() if ml is None else ml
    def add(self,move):
        self.ml.add(move)
    def __getitem__(self, i):
        return self.ml[i]
    def __str__(self):
        return self.ml.__str__()
    def __len__(self):
        return self.ml.len()

class State:
    def __init__(self, pos = None):
        self.pos = gamelibs.hirate() if pos is None else pos
    @classmethod
    def from_sfen(cls, s):
        return cls(gamelibs.from_sfen(s))
    def sfen(self):
        # gamelibs.out_sfen は "sfen " 接頭辞を付け、from_sfen はそれを
        # 誤読するため、ここで取り除いた素の SFEN を返す
        s = gamelibs.out_sfen(self.pos)
        return s[5:] if s.startswith("sfen ") else s
    def turn(self):
        return self.pos.turn()
    def next(self, action):
        return State(self.pos.next(action))
    def __str__(self):
        return self.pos.__str__()
    def is_win(self):
        # 55 の is_win は「王手をかけている」の意味 (終局ではない)
        return self.pos.is_win()
    def is_draw(self):
        return self.pos.is_draw()
    def is_lose(self):
        return self.pos.is_lose()
    def is_done(self):
        return self.pos.is_done()
    def ply(self):
        return self.pos.ply()
    def hash_key(self):
        # 32bit Zobrist。重複の目安には使えるが同一性の保証はない
        return gamelibs.hash_key(self.pos)
    def legal_actions(self):
        ml = gamelibs.MoveList()
        gamelibs.legal_moves(self.pos,ml)
        return MoveList(ml)
    def feature(self):
        return gamelibs.feature(self.pos)
    def mate_search(self, ply):
        return gamelibs.mate_search(self.pos, ply)
    def in_checked(self):
        return gamelibs.in_checked(self.pos)

def val_to_move(v):
    return gamelibs.val_to_move(v)

def gen_sfen_list(num_positions, max_ply=60, seed=None):
    """ランダム対局から局面 SFEN の集合を作る (probe 用リスト生成)。"""
    rng = random.Random(seed)
    seen = set()
    out = []
    while len(out) < num_positions:
        state = State()
        while not state.is_done():
            s = state.sfen()
            if s not in seen:
                seen.add(s)
                out.append(s)
                if len(out) >= num_positions:
                    break
            if state.ply() >= max_ply:
                break
            actions = state.legal_actions()
            if len(actions) == 0:
                break
            state = state.next(actions[rng.randrange(len(actions))])
    return out

if __name__ == "__main__":
    state = State()
    print(state)
    print(state.sfen())
    print("legal:", len(state.legal_actions()))
    f = state.feature()
    print("feature channels:", len(f), "x", len(f[0]))
