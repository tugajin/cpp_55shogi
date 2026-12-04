# selfplay レコードの r 符号修復 (2026-11-28 v1)
#
# バグ: ReplayBuffer::overwrite_result は先手視点の対局結果を、開始局面の
# 手番を見ずに最初のレコードへ割り当てていた。ランダム開始 (全対局の約半数)
# のうち開始手数が奇数 (= 後手番開始、約47%) の対局では、その対局の全
# レコードの r が反転して記録されている (全体の約24%の対局)。
#
# 修復: selfplay_*.json は1ファイル=1対局。保存された r は record[0] に
# 先手視点の結果がそのまま入っているため、record[0] の SFEN の手番が
# 後手 ('w') のファイルは全レコードの r を反転すれば正確に戻る。
# 引き分け (r=0) と未確定 (-99) は反転しても変わらない/対象外。
#
# 元ファイルは書き換えず、--out-dir (既定 data_repaired/) に出力する。
#
# 使い方:
#   python3 repair_records.py [--data-glob 'data/selfplay_*.json'] \
#                             [--out-dir data_repaired]
import argparse
import glob
import json
import os


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-glob", default="data/selfplay_*.json")
    ap.add_argument("--out-dir", default="data_repaired")
    args = ap.parse_args()

    paths = sorted(glob.glob(args.data_glob))
    if not paths:
        raise SystemExit(f"no files matched: {args.data_glob}")
    os.makedirs(args.out_dir, exist_ok=True)

    n_files = n_flipped_files = 0
    n_records = n_flipped_records = 0
    for path in paths:
        with open(path) as f:
            data = json.load(f)
        n_files += 1
        n_records += len(data)
        flip = False
        if data:
            turn = data[0]["p"].split()[1]
            flip = (turn == "w")
        if flip:
            n_flipped_files += 1
            for rec in data:
                r = rec.get("r", -99)
                if r != -99 and r != 0:
                    rec["r"] = -r
                    n_flipped_records += 1
        out = os.path.join(args.out_dir, os.path.basename(path))
        with open(out, "w") as f:
            json.dump(data, f)

    print(f"files: {n_files} (flipped {n_flipped_files} "
          f"= {n_flipped_files / n_files:.1%})")
    print(f"records: {n_records} (flipped {n_flipped_records})")
    print(f"wrote: {args.out_dir}/")


if __name__ == "__main__":
    main()
