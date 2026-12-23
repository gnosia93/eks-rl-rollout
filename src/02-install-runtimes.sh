#!/usr/bin/env bash
# [Step 2] 샌드박스 보안 런타임 설치
#   ① gVisor(runsc)  : sandbox-cpu / sandbox-metal 노드 모두 (RuntimeClass: gvisor)
#   ② devmapper      : sandbox-metal 노드 (Kata-Firecracker 의 블록 디바이스 rootfs 용)
#   ③ Kata (QEMU/FC) : sandbox-metal 노드 (RuntimeClass: kata-qemu, kata-fc) — /dev/kvm 필요
#   ④ EC2 Nitro Sandbox : EKS Auto Mode NodePool (RuntimeClass: isolated-sandbox, EKS 제공) — 설치할 것 없음, 노드풀만 정의
set -euo pipefail
cd "$(dirname "$0")/infra/runtimes"
KATA_VERSION=4.5.0

kubectl apply -f gvisor.yaml
kubectl apply -f devmapper.yaml
kubectl -n gvisor-system rollout status ds/gvisor-installer --timeout=10m
kubectl -n kata-prep rollout status ds/devmapper-setup --timeout=10m

# devmapper 가 containerd 에 등록된 뒤에 kata-deploy 를 설치해야 kata-fc 가 정상 동작한다.
helm upgrade --install kata-deploy oci://ghcr.io/kata-containers/kata-deploy-charts/kata-deploy \
  --version $KATA_VERSION -n kube-system -f kata-values.yaml --wait --timeout 15m
kubectl apply -f nitro-nodepool.yaml   # 첫 nitro 파드가 뜰 때 Auto Mode 가 노드를 만든다
kubectl get runtimeclass
