#!/usr/bin/env bash
# [Step 5] GRPO 학습 루프를 런타임 프로파일별로 실행하며 T1~T6 계측
#   모드: warm(웜 풀 claim→kill), reuse(세션 재사용), cold(풀 없음)
#   사용: ./05-run-rl.sh [profile ...]   환경변수: MODES(기본 "warm reuse") STEPS(기본 6)
# 환경변수 TAG: 결과 라벨 (기본 baseline, 튜닝 후 재측정 시 예: TAG=tuned-xxx)
set -euo pipefail
cd "$(dirname "$0")"
source infra/profiles.env
ALL=$(echo "$PROFILES" | awk 'NF{print $1}')
TARGETS=${*:-$ALL}; MODES=${MODES:-"warm reuse"}; STEPS=${STEPS:-6}
./sync-code.sh
for p in $TARGETS; do
  URL=http://opensandbox-$p.opensandbox-system.svc:80
  kubectl apply -f infra/opensandbox/out/pool-$p.yaml
  for m in $MODES; do
    echo "=== [$p] RL mode=$m ==="
    kubectl -n rl-bench exec driver -- python /code/grpo_sandbox.py --profile $p --url $URL \
      --sandbox-mode $m --steps $STEPS --tag ${TAG:-baseline} --out /results/rl.jsonl
  done
  kubectl -n $SANDBOX_NS delete pool pool-$p --wait=true
done
