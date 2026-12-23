# 99. 정리 (클러스터 삭제)

GPU(g6e) + 베어메탈(c7i.metal-24xl) + Nitro 노드(c7i.4xlarge ×4) 가 떠 있으면 **시간당 약 $10 ~ 12** 가 나갑니다. 실습이 끝나면 바로 지우세요.

```bash
cd src
./99-cleanup.sh        # "yes" 입력 → eksctl delete cluster (약 15분)
```

삭제 전에 결과만 받아두려면:

```bash
./06-report.sh         # driver 파드의 /results/*.jsonl → src/results/ 로 복사 + report.md 생성
```

## 잠깐 멈추기만 할 때 (클러스터 유지)

```bash
# 웜 풀 제거 → nitro 노드는 Auto Mode 가 빈 노드를 자동 정리
kubectl -n opensandbox delete pool --all
# 노드 그룹 0 으로 (gpu 를 0 으로 하면 driver 파드도 내려간다)
eksctl scale nodegroup --cluster rl-sandbox --name sandbox-metal --nodes 0 --nodes-min 0
eksctl scale nodegroup --cluster rl-sandbox --name gpu --nodes 0 --nodes-min 0
```

## 남는 리소스 확인
- Auto Mode 가 만든 EC2 (태그 `eks:eks-cluster-name=rl-sandbox`) 가 없는지
- CloudFormation 스택 `eksctl-rl-sandbox-*` 가 모두 삭제됐는지
- EBS 볼륨 (devmapper loop 파일은 루트 볼륨 안이라 따로 남지 않음)
