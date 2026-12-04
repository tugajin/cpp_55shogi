#!/usr/bin/env bash
# push_progress_github.sh 2026-12-02 v2.1 (github push, whitelist-only, public-repo sanitized)
# Builds a small progress summary of the cpp_55shogi tree-learning loop from
# WHITELISTED log lines only, writes it as progress.txt in a dedicated GitHub
# repository clone, and commits+pushes it if it changed. Outbound only:
# opens no port, starts no server, reads no file outside the learn directory,
# and writes nothing outside the repository clone. No hostname, no command
# lines, no file paths from the PC are included (the repo is public).
# Default mode is --print, which only shows what WOULD be published.
if [ -z "${BASH_VERSION:-}" ]; then exec bash "$0" "$@"; fi
set -u

VERSION="push_progress_github.sh 2026-12-02 v2.1 (github push, whitelist-only, public-repo sanitized)"
LEARN_DIR="$HOME/Documents/cpp_55shogi/learn"
REPO_DIR="$HOME/shogi-process"
MODE="print"
INTERVAL=900

while [ $# -gt 0 ]; do
  case "$1" in
    --print) MODE="print"; shift ;;
    --once) MODE="once"; shift ;;
    --loop) MODE="loop"; INTERVAL="${2:-900}"; shift 2 ;;
    --learn-dir) LEARN_DIR="$2"; shift 2 ;;
    --repo-dir) REPO_DIR="$2"; shift 2 ;;
    --selftest) MODE="selftest"; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

echo "$VERSION"
echo "learn_dir: $LEARN_DIR"
echo "repo_dir: $REPO_DIR"

alive() { pgrep -f "$1" >/dev/null 2>&1 && echo running || echo stopped; }

build_summary() {
  local out="$1"
  {
    echo "time: $(date '+%Y-%m-%d %H:%M:%S %Z')"
    echo "loop: $(alive 'run_tree_loop\.sh')"
    echo "engine: $(alive 'cpp_55shogi')"
    echo "trainer: $(alive 'train_network\.py')"
    if command -v nvidia-smi >/dev/null 2>&1; then
      echo "gpu: $(nvidia-smi --query-gpu=utilization.gpu,memory.used,temperature.gpu --format=csv,noheader 2>/dev/null)"
    fi
    echo "disk_used: $(df --output=pcent "$LEARN_DIR" 2>/dev/null | tail -n 1 | tr -d ' ')"
    if [ -f "$LEARN_DIR/logs_tree_loop/summary.txt" ]; then
      echo "--- summary.txt (whitelisted, last 6) ---"
      grep -aE '^(gen |  ALL)' "$LEARN_DIR/logs_tree_loop/summary.txt" | tail -n 6 | cut -c1-200
    fi
    local log
    for log in $(ls -t "$LEARN_DIR"/logs_tree_loop/gen*_selfplay.log "$LEARN_DIR"/logs_tree_loop/gen*_train.log "$LEARN_DIR"/logs_tree_loop/gen*_audit.log "$LEARN_DIR"/logs_tree_loop/gen*_match.log 2>/dev/null | head -n 4); do
      echo "--- $(basename "$log") ---"
      grep -aE '^(PARAMS|PROGRESS|MATCH_PROGRESS|records:|epoch|ALL|MATCH_RESULT)' "$log" 2>/dev/null | tail -n 4 | cut -c1-200
      echo "mtime: $(date -r "$log" '+%Y-%m-%d %H:%M:%S' 2>/dev/null)"
    done
  } > "$out"
  if [ "$(wc -c < "$out")" -gt 3000 ]; then
    head -c 3000 "$out" > "$out.tmp" && mv "$out.tmp" "$out"
  fi
}

push_once() {
  if [ ! -d "$REPO_DIR/.git" ]; then
    echo "ERROR: $REPO_DIR is not a git clone. Clone the dedicated repo first:" >&2
    echo "  git clone https://github.com/tugajin/shogi-process.git $REPO_DIR" >&2
    return 1
  fi
  build_summary "$REPO_DIR/progress.txt"
  # Commit identity local to this clone only, if the user has none set there.
  git -C "$REPO_DIR" config user.name >/dev/null 2>&1 || git -C "$REPO_DIR" config user.name "shogi-progress"
  git -C "$REPO_DIR" config user.email >/dev/null 2>&1 || git -C "$REPO_DIR" config user.email "shogi-progress@localhost"
  git -C "$REPO_DIR" add -- progress.txt
  if git -C "$REPO_DIR" diff --cached --quiet; then
    echo "no change, nothing pushed"
    return 0
  fi
  git -C "$REPO_DIR" commit -q -m "progress $(date '+%Y-%m-%d %H:%M:%S')"
  if git -C "$REPO_DIR" push -q origin HEAD; then
    echo "pushed: $(date '+%H:%M:%S')"
  else
    echo "PUSH FAILED (check the clone's credentials / network)" >&2
    return 1
  fi
}

case "$MODE" in
  selftest)
    echo "selftest: git available... $(command -v git >/dev/null && echo PASS || echo FAIL)"
    echo "selftest: whitelist patterns present... $(grep -aqF 'PARAMS|PROGRESS|MATCH_PROGRESS' "$0" && echo PASS || echo FAIL)"
    echo "selftest: hostname command never called... $(grep -aqF '$(''hostname' "$0" && echo FAIL || echo PASS)"
    echo "selftest: full command lines never read... $(grep -aqF 'pgrep ''-af' "$0" && echo FAIL || echo PASS)"
    echo "selftest: learn dir exists... $([ -d "$LEARN_DIR" ] && echo PASS || echo 'SKIP (not on this machine)')"
    echo "selftest: repo clone exists... $([ -d "$REPO_DIR/.git" ] && echo PASS || echo 'SKIP (clone it first)')"
    ;;
  print)
    tmp=$(mktemp); build_summary "$tmp"
    echo "===== THIS IS EXACTLY WHAT WOULD BE PUBLISHED ====="
    cat "$tmp"
    echo "===== END ($(wc -c < "$tmp") bytes) ====="
    rm -f "$tmp"
    echo "Nothing was written or pushed. Run with --once to publish once, or --loop $INTERVAL to repeat."
    ;;
  once) push_once ;;
  loop)
    echo "looping every ${INTERVAL}s (Ctrl-C to stop)"
    while true; do push_once || true; sleep "$INTERVAL"; done
    ;;
esac
