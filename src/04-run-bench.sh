#!/usr/bin/env bash
# [Step 4] 런타임별 샌드박스 마이크로 벤치마크
#   프로파일마다: (1) 콜드 생성 측정 → (2) 웜 풀 생성 후 claim 측정 → (3) 웜 풀 삭제
#   한 번에 한 프로파일의 풀만 띄운다 (6개 풀을 동시에 띄우면 노드 자원이 부족).
#   사용: ./04-run-bench.sh [profile ...]   (기본: profiles.env 의 전체 프로파일)
#   환경변수: CONC_COLD(기본 1,16) CONC_WARM(기본 1,16,64) REPEAT(기본 3)
# 환경변수 TAG: 결과 라벨 (기본 baseline, 튜닝 후 재측정 시 예: TAG=tuned-xxx)
set -euo pipefail
cd "$(dirname "$0")"
source infra/profiles.env
ALL=$(echo "$PROFILES" | awk 'NF{print $1}')
TARGETS=${*:-$ALL}
CONC_COLD=${CONC_COLD:-1,16}; CONC_WARM=${CONC_WARM:-1,16,64}; REPEAT=${REPEAT:-3}
./sync-code.sh
for p in $TARGETS; do
  URL=http://opensandbox-$p.opensandbox-system.svc:80
  echo "=== [$p] cold ==="
  kubectl -n rl-bench exec driver -- python /code/sandbox_bench.py --profiles $p=$URL --mode cold \
    --concurrency $CONC_COLD --repeat $REPEAT --tag ${TAG:-baseline} --out /results/bench.jsonl
  echo "=== [$p] warm ==="
  kubectl apply -f infra/opensandbox/out/pool-$p.yaml
  kubectl -n rl-bench exec driver -- python /code/sandbox_bench.py --profiles $p=$URL --mode warm \
    --concurrency $CONC_WARM --repeat $REPEAT --tag ${TAG:-baseline} --out /results/bench.jsonl
  kubectl -n $SANDBOX_NS delete pool pool-$p --wait=true
done
