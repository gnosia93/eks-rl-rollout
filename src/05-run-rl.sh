#!/usr/bin/env bash
# [Step 5] GRPO 학습 루프를 런타임 프로파일별로 실행하며 T1~T6 계측
#
# 두 가지 실험을 지원한다.
#   (A) 런타임 비교 : 프로파일마다 동기식(staleness=0) 학습 루프 → 구간별 병목 표
#       ./05-run-rl.sh runc-vm gvisor-vm ...            (MODES 기본 "warm")
#   (B) 비동기 + CPU 사이징 : 한 프로파일에서 동기식 vs 큐 비동기식, 동시 샌드박스 상한 K 스윕
#       PIPELINES="0 1" KS="64 32 16 8" ./05-run-rl.sh runc-metal
#       → GPU 가동률이 떨어지기 시작하는 K = 이 처리량을 유지하는 데 필요한 샌드박스(CPU) 양
#
# 환경변수
#   MODES     : 샌드박스 할당 방식 (cold | warm | reuse)          기본 "warm"
#   PIPELINES : staleness 값 목록 (0=동기식, 1=비동기식)          기본 "0"
#   KS        : 동시 실행 샌드박스 상한 목록                       기본 "64"
#   STEPS     : 학습 스텝 수 (첫 스텝은 워밍업으로 집계 제외)       기본 6
#   TAG       : 결과 라벨 (baseline / tuned-...)                   기본 baseline
#   JAIL      : reuse 모드에서 롤아웃별 격리 (none | bwrap)          기본 none
set -euo pipefail
cd "$(dirname "$0")"
source infra/profiles.env
ALL=$(echo "$PROFILES" | awk 'NF{print $1}')
TARGETS=${*:-$ALL}
MODES=${MODES:-warm}; PIPELINES=${PIPELINES:-0}; KS=${KS:-64}; STEPS=${STEPS:-6}; TAG=${TAG:-baseline}; JAIL=${JAIL:-none}
POOLDIR=infra/opensandbox/out; [ "${SCRATCH:-}" = tmpfs ] && POOLDIR=infra/opensandbox/out-tmpfs
./sync-code.sh
for p in $TARGETS; do
  URL=http://opensandbox-$p.opensandbox-system.svc:80
  kubectl apply -f $POOLDIR/pool-$p.yaml
  for m in $MODES; do
    for s in $PIPELINES; do
      KK=$KS; [ "$p" = nitro ] && [ "$KS" = 64 ] && KK=48   # nitro 노드 용량 ~60
      for k in $KK; do
        echo "=== [$p] RL mode=$m staleness=$s K=$k ==="
        kubectl -n rl-bench exec driver -- python /code/grpo_sandbox.py --profile $p --url $URL \
          --sandbox-mode $m --staleness $s --max-inflight $k --jail $JAIL --steps $STEPS --tag $TAG --out /results/rl.jsonl
      done
    done
  done
  kubectl -n $SANDBOX_NS delete pool pool-$p --wait=true
done
