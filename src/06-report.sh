#!/usr/bin/env bash
# [Step 6] 결과 수집 및 표 생성 → results/ 디렉터리에 raw jsonl + report.md
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p results
for f in bench.jsonl rl.jsonl bench-c5metal.jsonl rl-c5metal.jsonl; do   # *-c5metal: 이전 c5.metal 측정(세대 비교 참고용)
  kubectl -n rl-bench exec driver -- cat /results/$f > results/$f 2>/dev/null || true
done
python3 analysis/report.py --bench results/bench.jsonl --rl results/rl.jsonl --out results/report.md
cat results/report.md
