#!/bin/bash
# Every measurement that still needs the GPU box, in order, one job at a time.
#
# Run from the repo root while the PC is reachable (same network, awake):
#
#     bash scripts/pc_runs.sh
#
# It prints nothing private: results are tables and counts, written under
# data/reports/ (gitignored). Every step resumes or is cheap to repeat, so it
# is safe to stop and re-run. If the PC is unreachable it stops at once.
#
# It does NOT start the full summarization of the real history. It runs a
# sample, prints the time estimate, and leaves that decision to you:
#
#     .venv/bin/imrag summarize run
#
set -u
cd "$(dirname "$0")/.."
IMRAG=.venv/bin/imrag
R=data/reports
mkdir -p "$R"

CHAT_MODELS="qwen3.5:9b gemma4:12b-it-qat ministral-3:14b"
slug() { echo "$1" | tr ':/' '__'; }

if ! $IMRAG models --check > /dev/null; then
  echo "The model host is not ready. Is the PC awake and on this network? (see config.local.toml)"
  exit 3
fi

step() {  # step <name> <output file> <command...>
  local name=$1 out=$2; shift 2
  echo "== $name"
  if "$@" > "$out" 2> "${out%.*}.err"; then echo "   ok -> $out"; else echo "   FAILED (see ${out%.*}.err)"; fi
}

# 1. Retrieval settings on the real, still-unreviewed questions (add nothing once labeled:
#    drop --include-candidates to use only the questions you approved).
step "fusion"       $R/pc_fusion.txt   $IMRAG eval experiment fusion --include-candidates
step "filters"      $R/pc_filters.txt  $IMRAG eval experiment filter_boost --include-candidates
step "window sizes" $R/pc_chunking.txt $IMRAG eval experiment chunking_short --include-candidates
step "reranking"    $R/pc_rerank.txt   $IMRAG eval experiment rerank --include-candidates

# 2. Answer quality per chat model: synthetic questions (exact grading), then real ones (judge model).
for M in $CHAT_MODELS; do
  step "answers, synthetic, $M" "$R/pc_syn_answers_$(slug "$M").json" \
    $IMRAG --synthetic --set "models.answer.name=$M" eval run --answers --limit 150 --name "syn-answers-$(slug "$M")"
done
for M in $CHAT_MODELS; do
  step "answers, real, $M" "$R/pc_real_answers_$(slug "$M").json" \
    $IMRAG --set "models.answer.name=$M" eval run --answers --include-candidates --limit 100 --name "real-answers-$(slug "$M")"
done

# 3. Summarizer per chat model, on the same 80 synthetic jobs each, with automatic checks.
for M in $CHAT_MODELS; do
  step "summaries, synthetic sample, $M" "$R/pc_syn_sum_run_$(slug "$M").json" \
    $IMRAG --synthetic --set "models.summarizer.name=$M" summarize run --sample --limit 80 --no-wait
  step "summary checks, $M" "$R/pc_syn_sum_check_$(slug "$M").json" \
    $IMRAG --synthetic --set "models.summarizer.name=$M" summarize check
done

# 4. A sample of the real queue with the configured summarizer, for a time estimate.
step "summaries, real sample" $R/pc_real_sum_sample.json $IMRAG summarize run --sample --limit 40 --no-wait
step "summary checks, real"   $R/pc_real_sum_check.json  $IMRAG summarize check

echo
echo "Done. Tables: $R/pc_fusion.txt  pc_filters.txt  pc_chunking.txt  pc_rerank.txt"
echo "Estimate for the full real summarization:"
$IMRAG summarize status 2>/dev/null | grep -E '"estimated_hours_for_pending"|"avg_seconds_per_call"|"pending_input_chars"'
