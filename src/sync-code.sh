#!/usr/bin/env bash
# 드라이버 파드에 최신 코드(ConfigMap rl-code) 반영. ConfigMap 마운트는 1분 내 자동 갱신된다.
set -euo pipefail
cd "$(dirname "$0")"
kubectl -n rl-bench create configmap rl-code \
  --from-file=bench/sandbox_bench.py --from-file=rl/grpo_sandbox.py --from-file=analysis/report.py \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n rl-bench get pod driver >/dev/null 2>&1 || exit 0   # 드라이버가 아직 없으면 대기 생략
for i in $(seq 1 30); do
  kubectl -n rl-bench exec -i driver -- cmp -s /code/grpo_sandbox.py /dev/stdin < rl/grpo_sandbox.py 2>/dev/null && \
  kubectl -n rl-bench exec -i driver -- cmp -s /code/sandbox_bench.py /dev/stdin < bench/sandbox_bench.py 2>/dev/null && exit 0
  sleep 5
done
echo "warn: ConfigMap 갱신 대기 시간 초과" >&2
