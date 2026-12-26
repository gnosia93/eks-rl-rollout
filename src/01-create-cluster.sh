#!/usr/bin/env bash
# [Step 1] EKS 클러스터 생성 (약 20~25분)
#   - system(m7i.xlarge x2) / gpu(g6e.2xlarge x1) / sandbox-cpu(c7i.4xlarge x1) / sandbox-metal(c7i.metal-24xl x1)
#   - 모든 노드는 ap-northeast-2a 에 배치 (Same-AZ: 롤아웃 워커 ↔ 샌드박스 간 Cross-AZ 지연 제거)
set -euo pipefail
cd "$(dirname "$0")"
# eksctl 0.234 이상: Auto Mode 클러스터는 생성 시 managedNodeGroups·네트워크 애드온을 같이 받지 않는다
#   → ① 노드 그룹·애드온을 뺀 설정으로 클러스터만 생성 → ② 애드온(vpc-cni 등, 관리형 노드 그룹에 필요) → ③ 노드 그룹
#   노드 그룹 일부만 만들려면: NODEGROUPS=system,gpu,sandbox-cpu ./01-create-cluster.sh
TMP=$(mktemp); trap 'rm -f "$TMP"' EXIT
sed '/^addons:/,$d' infra/cluster.yaml > "$TMP"
eksctl create cluster -f "$TMP"
eksctl create addon -f infra/cluster.yaml
eksctl create nodegroup -f infra/cluster.yaml ${NODEGROUPS:+--include=$NODEGROUPS}
aws eks update-kubeconfig --region ap-northeast-2 --name rl-sandbox --alias rl-sandbox
kubectl get nodes -L role,sandbox-class,node.kubernetes.io/instance-type
