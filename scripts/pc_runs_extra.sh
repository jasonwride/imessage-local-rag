#!/bin/bash
# Follow-up measurements suggested by the first results. Same rules as pc_runs.sh:
# run from the repo root while the GPU box is reachable; tables only; safe to re-run.
#
#     bash scripts/pc_runs_extra.sh
#
set -u
cd "$(dirname "$0")/.."
IMRAG=.venv/bin/imrag
R=data/reports
mkdir -p "$R"

if ! $IMRAG models --check > /dev/null; then
  echo "The model host is not ready. Is the PC awake and on this network? (see config.local.toml)"
  exit 3
fi

step() {  # step <name> <output file> <command...>
  local name=$1 out=$2; shift 2
  echo "== $name"
  if "$@" > "$out" 2> "${out%.*}.err"; then echo "   ok -> $out"; else echo "   FAILED (see ${out%.*}.err)"; fi
}

# The retrieval experiments below isolate retrieval, so reranking is switched off for them.
NORERANK="--set retrieval.rerank=false"

# Keyword weight above 1.0: slightly better on real questions, slightly worse on synthetic at 1.5.
step "keyword weight, real"      $R/pc_fusion_weights_real.txt $IMRAG $NORERANK eval experiment fusion_weights --include-candidates
step "keyword weight, synthetic" $R/pc_fusion_weights_syn.txt  $IMRAG --synthetic $NORERANK eval experiment fusion_weights

# Reranking was measured with qwen3.5:9b. The answer model is gemma4:12b-it-qat; if it reranks as
# well, one model can do both jobs and the PC never has to swap chat models per question.
step "reranking with the answer model" $R/pc_rerank_gemma.txt \
  $IMRAG --set models.reranker.name=gemma4:12b-it-qat eval experiment rerank --include-candidates

# End to end with reranking on and one model for reranking and answering (real, judge-graded).
step "answers with reranking, real" $R/pc_real_answers_rerank_gemma.json \
  $IMRAG --set retrieval.rerank=true --set models.reranker.name=gemma4:12b-it-qat \
         --set models.answer.name=gemma4:12b-it-qat eval run --answers --include-candidates --limit 100 \
         --name real-answers-rerank-gemma

# Larger windows were significantly worse than 90m/1200c on real questions. Are smaller ones better?
# Each variant re-embeds the whole history (about 15 minutes each).
step "smaller windows" $R/pc_chunking_small.txt $IMRAG $NORERANK eval experiment chunking_small --include-candidates

echo "Done."
