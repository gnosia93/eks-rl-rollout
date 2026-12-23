# ---------------------------------------------------------------------------
# SOCI 비교 조건 C: Auto Mode 노드 + 임시 스토리지(루트) 처리량 1000MB/s · 16000 IOPS
#   기본 NodeClass 는 80Gi / 3000 IOPS / 125MB/s (관리형 노드 그룹 gp3 기본값과 같음).
#   큰 이미지는 다운로드보다 압축 해제(디스크 쓰기)가 병목일 수 있어 디스크만 바꾼 조건을 둔다.
#   role / subnet / securityGroup 은 클러스터의 default NodeClass 값을 그대로 쓴다 (09 스크립트가 생성).
# ---------------------------------------------------------------------------
apiVersion: eks.amazonaws.com/v1
kind: NodeClass
metadata: { name: soci-fast }
spec:
  role: __ROLE__
  subnetSelectorTerms: __SUBNETS__
  securityGroupSelectorTerms: __SGS__
  ephemeralStorage: { size: 100Gi, iops: 16000, throughput: 1000 }
---
apiVersion: karpenter.sh/v1
kind: NodePool
metadata: { name: soci-fast }
spec:
  template:
    metadata:
      labels: { role: sandbox, sandbox-class: soci-fast }
    spec:
      nodeClassRef: { group: eks.amazonaws.com, kind: NodeClass, name: soci-fast }
      taints: [{ key: sandbox, value: "true", effect: NoSchedule }]
      requirements:
        - { key: node.kubernetes.io/instance-type, operator: In, values: [c7i.4xlarge] }
        - { key: topology.kubernetes.io/zone, operator: In, values: [ap-northeast-2a] }
        - { key: karpenter.sh/capacity-type, operator: In, values: [on-demand] }
  limits: { cpu: "16" }
  disruption: { consolidationPolicy: WhenEmpty, consolidateAfter: 5m }
