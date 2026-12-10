#!/bin/bash
# Watch a background PC chain and print one line only when something needs attention:
#   - a new step started or finished (a new line in the chain's logs)
#   - a step has run longer than its budget (default 40 minutes)
#   - no imrag process is running but the chain has not written its .done file (it died)
#   - an error or traceback appeared in a log or .err file in data/reports
#   - the model host stopped answering (`imrag models --check`), and when it is back
# Prints file names, step lines and counts only, never message content.
#
#   bash scripts/watch_chain.sh data/reports/pc_catchup_2026-12-09.done [budget_minutes] [check_seconds]
#
# Logs watched: every data/reports/pc_*.log changed after the watch started.
cd "$(dirname "$0")/.." || exit 1
DONE=$1
BUDGET_MIN=${2:-40}
EVERY=${3:-120}
R=data/reports
started=$(date +%s)
step_since=$started
last_lines=""
seen_errors=""
idle_checks=0
host_up=1

while true; do
  if [ -f "$DONE" ]; then
    echo "DONE: $(cat "$DONE")"
    exit 0
  fi
  now=$(date +%s)

  # New step lines in the chain logs (changed since the watch began).
  lines=$(find $R -name 'pc_*.log' -newermt "@$started" -exec cat {} + 2>/dev/null | grep -v '^$' | grep -v 'Terminated' | sort -u)
  new=$(comm -13 <(echo "$last_lines") <(echo "$lines"))
  if [ -n "$new" ]; then
    echo "$new" | sed 's/^/STEP: /'
    step_since=$now
    last_lines=$lines
  fi

  # A step over budget: say so once per budget period.
  minutes=$(( (now - step_since) / 60 ))
  if [ "$minutes" -ge "$BUDGET_MIN" ] && [ $(( minutes % BUDGET_MIN )) -lt $(( (EVERY + 59) / 60 )) ]; then
    running=$(pgrep -fl 'imrag' | grep -v watch_chain | sed 's/.*imrag/imrag/' | cut -c1-120 | head -1)
    echo "SLOW: the current step has run ${minutes} min (budget ${BUDGET_MIN}): ${running:-no imrag process}"
  fi

  # Died: nothing running and no .done file, twice in a row (a step can be between commands).
  if pgrep -f '\.venv/bin/imrag' >/dev/null; then
    idle_checks=0
  else
    idle_checks=$((idle_checks + 1))
    if [ "$idle_checks" -eq 2 ]; then
      echo "DIED: no imrag process for two checks and $DONE is missing"
    fi
  fi

  # The model host (the PC): one line when it goes away, one when it is back.
  if .venv/bin/imrag models --check >/dev/null 2>&1; then
    [ "$host_up" -eq 0 ] && echo "HOST BACK: every model role answers again"
    host_up=1
  elif [ "$host_up" -eq 1 ]; then
    echo "HOST DOWN: a model role is not reachable (PC asleep or off?)"
    host_up=0
  fi

  # Errors in any report written during the watch (names only; the line is a class, not content).
  for f in $(find $R \( -name '*.err' -o -name '*.log' \) -newermt "@$started" 2>/dev/null); do
    if grep -qiE 'Traceback|error:|ERROR|machine awake' "$f" && ! echo "$seen_errors" | grep -qxF "$f"; then
      seen_errors=$(printf '%s\n%s' "$seen_errors" "$f")
      echo "ERROR in $f: $(grep -iE 'Traceback|error:|ERROR|machine awake' "$f" | tail -1 | cut -c1-160)"
    fi
  done
  sleep "$EVERY"
done
