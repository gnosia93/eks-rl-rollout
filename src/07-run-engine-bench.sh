#!/usr/bin/env bash
# [Step 7] EC2 세대별 헤드리스 게임 엔진 로직 벤치마크
#   사전: eksctl create nodegroup -f infra/gen-nodegroups.yaml
#   결과: results/engine.jsonl
set -euo pipefail
cd "$(dirname "$0")"
GENS=${*:-"c5 c6i c7i c8i c6g c7g c8g c9g"}
kubectl -n rl-bench create configmap engine-code --from-file=engine-bench/run.sh --from-file=engine-bench/physics_bench.gd \
  --from-file=engine-bench/bullet_bench.cpp --from-file=engine-bench/csharp/Program.cs --from-file=engine-bench/csharp/bench.csproj \
  --dry-run=client -o yaml | kubectl apply -f -
for g in $GENS; do
  kubectl -n rl-bench delete job engine-bench-$g --ignore-not-found >/dev/null
  sed "s/__GEN__/$g/g" engine-bench/job.yaml.tpl | kubectl apply -f -
done
for g in $GENS; do kubectl -n rl-bench wait --for=condition=complete job/engine-bench-$g --timeout=60m || true; done
mkdir -p results
for g in $GENS; do kubectl -n rl-bench logs job/engine-bench-$g | grep '^JSON ' | sed 's/^JSON //' ; done | tee -a results/engine.jsonl
