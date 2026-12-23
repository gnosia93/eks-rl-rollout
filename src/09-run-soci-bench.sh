#!/usr/bin/env bash
# [Step 9] SOCI 사용/미사용 이미지 기동 비교
#   A. cpu       : 관리형 노드 그룹 (AL2023 + containerd overlayfs, SOCI 없음), 루트 gp3 3000 IOPS / 125MB/s
#   B. nitro     : Auto Mode 노드 (Bottlerocket, soci-snapshotter 동작), 기본 임시 스토리지 3000 IOPS / 125MB/s
#   C. soci-fast : Auto Mode 노드, 임시 스토리지 16000 IOPS / 1000MB/s   (디스크만 바꾼 조건)
#   모두 c7i.4xlarge · ap-northeast-2a. 이미지는 small(python slim) / mid(dotnet sdk) / large(pytorch cuda) 각 2개.
#   결과: results/soci.jsonl → python3 analysis/report.py 의 SOCI 표
#   주의: 이미지가 노드에 캐시되면 재측정이 안 된다. 다시 재려면 새 노드(Auto Mode 는 노드 교체, 관리형은 노드 재생성)가 필요.
set -euo pipefail
cd "$(dirname "$0")"
ROLE=$(kubectl get nodeclass default -o jsonpath='{.spec.role}')
SUBNETS=$(kubectl get nodeclass default -o jsonpath='{.spec.subnetSelectorTerms}')
SGS=$(kubectl get nodeclass default -o jsonpath='{.spec.securityGroupSelectorTerms}')
sed -e "s|__ROLE__|$ROLE|" -e "s|__SUBNETS__|$SUBNETS|" -e "s|__SGS__|$SGS|" soci-bench/nodepool-fast.yaml.tpl | kubectl apply -f -
python3 soci-bench/run.py ${*:-cpu nitro soci-fast}
