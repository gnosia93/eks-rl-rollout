#!/usr/bin/env bash
# [Cleanup] 실습 종료 후 클러스터 삭제 (GPU/베어메탈 노드 과금 중지)
#   주의: 클러스터와 노드 그룹, eksctl 이 만든 VPC 가 모두 삭제된다.
set -euo pipefail
cd "$(dirname "$0")"
read -r -p "rl-sandbox 클러스터를 삭제합니다. 계속할까요? (yes/no) " ans
[ "$ans" = yes ] || exit 1
eksctl delete cluster -f infra/cluster.yaml --disable-nodegroup-eviction --wait
