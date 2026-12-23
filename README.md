# eks-rl-sandbox

![](images/eks-rl-sandbox.jpg)

## 문서

- [OpenSandbox 아키텍처 및 EKS · Post-training RL 적용 가이드](opensandbox-eks-rl-guide.md)
- [GPU 유휴(Bubble) 병목 진단 가이드](bottlenecks/gpu-bubble-diagnosis.md)
- [샌드박스 병목 원인과 해결 방안 (네트워크 · 비네트워크)](bottlenecks/bottleneck-solutions.md)

## 아키텍처 다이어그램 검토 코멘트

다이어그램을 수정할 때 반영이 필요한 항목입니다.

### 수정 필요 (정확성)

1. **"Amazon EKS Control Plane & OpenSandbox" 박스 명칭**
   EKS 컨트롤 플레인(`kube-apiserver`, `etcd`)은 AWS 관리형 영역이라 사용자 파드가 올라가지 않습니다. `opensandbox-server`, `opensandbox-ingress-gateway`, 컨트롤러는 **워커 노드(시스템/관리용 노드 그룹)에서 실행되는 파드**입니다. 박스 이름을 "OpenSandbox Control Services (System Node Group)"처럼 바꾸고, ALB/NLB는 클러스터 밖(VPC 경계)에 따로 두는 게 정확합니다.
2. **"3. Execute Actions & Code" 화살표 대상**
   지금은 실행 화살표가 Pre-warmed Pool 쪽을 가리킵니다. 코드와 액션은 할당이 끝난 **Active Rollout Sandboxes**(각 샌드박스의 `execd`)로 전달되므로, 화살표는 Ingress Gateway에서 Active Sandboxes로 이어져야 합니다.
3. **"4. Return Execution Rewards" 경로와 명칭**
   샌드박스가 반환하는 것은 실행 결과(점수·테스트 통과 여부·로그)이고, 이를 보상으로 바꾸는 것은 트레이너 쪽 보상 함수입니다. 또 응답은 Gateway/SDK를 거쳐 롤아웃 워커로 돌아갑니다. 라벨은 "Return Execution Results"로 하고, 경로는 Sandbox → Gateway → 롤아웃 워커 → 보상 계산 → RL Trainer로 그리는 게 맞습니다.
4. **"Terminate & Replenish" 화살표 방향**
   Active Sandbox에서 Pool로 되돌아가는 화살표는 VM을 재사용한다는 뜻으로 읽힙니다. Nitro Sandboxes는 스냅샷이나 재사용을 지원하지 않으므로 "사용한 파드 삭제(Terminate)"와 "Pool 컨트롤러가 새 MicroVM 부팅(Replenish)"을 별도의 두 동작으로 그려야 합니다. 보충 화살표는 **컨트롤러 → Pool** 방향이 맞습니다.
5. **RuntimeClass 표기 위치**
   `RuntimeClass: isolated-sandbox`가 Active Sandboxes에만 표시되어 있습니다. 웜 풀 파드가 그대로 Active가 되므로 **Pre-warmed Pool 파드도 같은 RuntimeClass**입니다. 워커 노드 박스 전체에 표기하는 게 정확합니다.
6. **API 경로와 실행 경로 구분**
   다이어그램에서는 ALB → Ingress Gateway → API Server가 한 줄로 이어집니다. 실제로는 ① 생명주기 API(생성·삭제, `opensandbox-server`)와 ② 샌드박스 실행 트래픽(Ingress Gateway → `execd`)이 서로 다른 경로입니다. 두 경로를 나눠 그리면 병목 문서의 게이트웨이 집중 문제와도 맞아떨어집니다.
7. **Nitro Hypervisor 박스 범위 및 화살표 의미**
   Nitro 하이퍼바이저는 GPU 노드를 포함한 모든 Nitro EC2 아래에 있습니다. 하이퍼바이저에서 Egress Network Policy로 올라가는 화살표는 의미가 불분명합니다. 하이퍼바이저는 "Nitro Sandbox 노드의 격리 기반"이라는 레이어로만 표현하고, Egress Policy와 연결된 화살표는 빼는 게 좋습니다.

### 보완 권장 (누락 요소)

8. **롤아웃 워커(SDK 호출 주체) 표시**: Policy Model이 직접 SDK를 호출하는 것처럼 보입니다. 실제로 SDK를 호출하는 Rollout Worker와 보상 함수(Reward Function)를 RL Training Cluster 안에 별도 박스로 추가하는 것을 권장합니다.
9. **이미지 및 오토스케일링 구성요소**: Amazon ECR(샌드박스 이미지 Pull)과 Karpenter(노드 확장)가 없습니다. 웜 풀 보충과 콜드 스타트를 설명하려면 필요한 구성요소입니다.
10. **클러스터 간 연결 방식**: GPU 클러스터와 EKS 샌드박스 클러스터가 같은 클러스터인지, VPC 피어링이나 Transit Gateway로 연결된 별도 클러스터인지 표시해야 합니다. 병목 문서에서는 단일 클러스터 통합을 권장하므로, 그 구성과 일치시키는 것을 권장합니다.

### 표기 오류 / 기타

11. 워커 노드 제목 `AWS Nitro EC2 (e.g., Graviton`에 닫는 괄호 `)`가 빠져 있습니다.
12. "Headless Game Simulator (PUBG/inZOI …)"처럼 실제 게임 타이틀명이 들어가 있습니다. 공개 저장소라면 일반 명칭(예: "Headless Game Simulator")으로 바꾸는 것을 검토하세요.
13. `< 50ms Allocation`은 웜 풀에 여유가 있을 때의 목표치입니다. 풀이 고갈되면 콜드 스타트로 수 초가 걸릴 수 있으니 "(warm pool hit)"처럼 조건을 함께 적는 것을 권장합니다.
