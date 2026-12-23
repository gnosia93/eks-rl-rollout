#!/usr/bin/env bash
# [Step 1] EKS 클러스터 생성 (약 20~25분)
#   - system(m7i.xlarge x2) / gpu(g6e.2xlarge x1) / sandbox-cpu(c7i.4xlarge x1) / sandbox-metal(c7i.metal-24xl x1)
#   - 모든 노드는 ap-northeast-2a 에 배치 (Same-AZ: 롤아웃 워커 ↔ 샌드박스 간 Cross-AZ 지연 제거)
set -euo pipefail
cd "$(dirname "$0")"
eksctl create cluster -f infra/cluster.yaml
aws eks update-kubeconfig --region ap-northeast-2 --name rl-sandbox --alias rl-sandbox
kubectl get nodes -L role,sandbox-class,node.kubernetes.io/instance-type
