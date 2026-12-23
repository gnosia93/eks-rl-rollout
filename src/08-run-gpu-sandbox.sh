#!/usr/bin/env bash
# [Step 8] GPU 샌드박스 테스트: runc(기본 nvidia 런타임) vs gVisor nvproxy
#   GPU 가 1장이므로 측정 동안 드라이버 파드를 잠시 내리고, 끝나면 다시 띄운다.
#   결과: results/gpu.jsonl
#   RTS="runc gvisor-gpu" (기본) 로 대상 런타임 선택
set -euo pipefail
cd "$(dirname "$0")"
kubectl apply -f infra/runtimes/gvisor-gpu.yaml
kubectl -n gvisor-system rollout status ds/gvisor-gpu-installer --timeout=10m
kubectl -n rl-bench create configmap gpu-code --from-file=gpu-bench/gpu_bench.py --dry-run=client -o yaml | kubectl apply -f -
kubectl -n rl-bench delete pod driver --ignore-not-found --wait=true
mkdir -p results
for rt in ${RTS:-runc gvisor-gpu}; do
  if [ $rt = runc ]; then RCL="# runtimeClassName 미지정 = 노드 기본(nvidia-container-runtime + runc)"; else RCL="runtimeClassName: $rt"; fi
  for i in 1 2 3; do
    kubectl -n rl-bench delete pod gpu-bench-$rt --ignore-not-found --wait=true >/dev/null
    sed -e "s/__NAME__/$rt/g" -e "s|__RCLINE__|$RCL|" gpu-bench/pod.yaml.tpl | kubectl apply -f - >/dev/null
    kubectl -n rl-bench wait --for=jsonpath='{.status.phase}'=Succeeded pod/gpu-bench-$rt --timeout=20m
    # 파드 생성 → 컨테이너 시작 (샌드박스 기동 시간, 초 단위)
    C=$(kubectl -n rl-bench get pod gpu-bench-$rt -o jsonpath='{.metadata.creationTimestamp}')
    S=$(kubectl -n rl-bench get pod gpu-bench-$rt -o jsonpath='{.status.containerStatuses[0].state.terminated.startedAt}')
    START=$(( $(date -j -u -f %Y-%m-%dT%H:%M:%SZ $S +%s 2>/dev/null || date -u -d $S +%s) - $(date -j -u -f %Y-%m-%dT%H:%M:%SZ $C +%s 2>/dev/null || date -u -d $C +%s) ))
    kubectl -n rl-bench logs gpu-bench-$rt | grep '^JSON ' | sed "s/^JSON {/{\"rep\":$i,\"pod_start_s\":$START,/" | tee -a results/gpu.jsonl
  done
  kubectl -n rl-bench delete pod gpu-bench-$rt --wait=true >/dev/null
done
kubectl apply -f k8s/driver.yaml && kubectl -n rl-bench wait --for=condition=Ready pod/driver --timeout=20m
