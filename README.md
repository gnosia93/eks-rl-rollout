# eks-rl-sandbox

![](images/eks-rl-sandbox-2.jpg)

<details open>
<summary><b>아키텍처 다이어그램 검토 코멘트</b> (기준: <code>images/eks-rl-sandbox-2.jpg</code> 수정본)</summary>

> 현재 위 그림은 예전 버전(`eks-rl-sandbox.jpg`)을 가리키고 있습니다. 수정본 `images/eks-rl-sandbox-2.jpg`가 이전 코멘트(컨트롤 서비스 위치, 실행 결과 반환, Terminate/Replenish 분리, RuntimeClass, 롤아웃 워커·보상 함수·ECR·Karpenter 추가, 괄호, `<50ms` 조건)를 대부분 반영했으므로 이미지 경로를 `-2`로 바꾸는 것을 권장합니다. 아래는 수정본 기준으로 남은 항목입니다.

**수정 필요 (정확성)**
1. **RL Training Cluster 위치**: GPU 학습 노드가 `Amazon EKS Cluster` 박스 밖에 그려져 있습니다. 제목이 "Single Cluster Architecture"이고 실제 구성도 GPU 노드 그룹이 같은 클러스터 안에 있으므로, EKS 박스 안의 **GPU Node Group**으로 옮겨야 합니다.
2. **요청 시작점**: `1. Request Parallel Rollouts`가 Policy Model에서 출발합니다. SDK를 호출하는 주체는 **Rollout Worker**이므로 화살표 시작점을 Rollout Worker로 옮겨야 합니다.
3. **Lifecycle API 대상**: Lifecycle API가 `BatchSandbox & Warm Pool Controller`로 바로 들어갑니다. 실제로는 Rollout Worker → **OpenSandbox API Server**(`opensandbox-server`) → BatchSandbox CR 생성 → 컨트롤러 순서입니다. 컨트롤러는 API를 직접 받지 않습니다.
4. **실행 경로(3. Execute)**: 화살표가 여전히 Pre-warmed Pool 쪽을 가리킵니다. 실행은 할당이 끝난 **Active Rollout Sandboxes**의 `execd`로 가야 합니다. 또 같은 클러스터 안에서는 SDK가 **샌드박스 Pod IP(execd)로 직접 통신**하므로(이 저장소 실측 구성), Ingress Gateway는 "외부 접근 시 선택"으로 표시하는 것이 정확합니다.
5. **실행 결과 반환 경로**: `4. Return Execution Results`가 샌드박스에서 RL Trainer로 바로 갑니다. 실제로는 샌드박스 → **Rollout Worker → Reward Function → RL Trainer** 순서입니다.
6. **AWS ALB/NLB**: VPC edge에 있지만 아무것과도 연결되어 있지 않습니다. 단일 클러스터 내부 통신에는 필요 없으므로, 외부에서 OpenSandbox API를 쓸 때만 쓰는 선택 요소로 표시하거나 빼는 것을 권장합니다.

**실측 기반 보완**
7. **`< 50ms Allocation (warm pool hit)`**: 50ms는 Kubernetes 바인딩만의 목표치입니다. 이 저장소 실측에서 SDK `Sandbox.create()` 기준 웜 풀 claim은 동시 1개일 때 **약 0.4~0.7초**였습니다. 또 RL 스텝마다 64개를 kill/claim하면 **풀이 고갈되어 p99가 22~25초**까지 늘어났습니다. "< 1s (warm pool hit), 고갈 시 콜드 생성(수~수십 초)"처럼 조건을 함께 적고, 대안인 **세션 재사용(reuse)** 경로를 추가하는 것을 권장합니다.
8. **Nitro Sandbox 노드 프로비저닝**: 관리형 노드 그룹에서 Nitro Sandbox를 쓰려면 커스텀 AMI와 Nitro Enclaves 활성화가 필요합니다. 그래서 이 저장소는 **EKS Auto Mode**(Karpenter 기반 관리형)를 씁니다. `Karpenter` 박스를 "EKS Auto Mode (Karpenter)"로 바꾸는 것이 실제 구성과 맞습니다.
9. **Nitro Sandbox 기본 스로틀**: 샌드박스당 기본값이 네트워크 **100Mbps / 1,500pps**, overlay 디스크 **50MBps**입니다. 병목 문서와 연결되는 핵심 제약이므로 워커 노드 박스에 `sandbox.amazonaws.com/*` 어노테이션으로 조정 가능하다고 한 줄 적어 두는 것을 권장합니다.
10. **Intel 인스턴스 vCPU 올림**: Nitro Sandbox는 SMT 인스턴스(Intel)에서 1 vCPU 요청을 2 vCPU(물리 코어)로 올립니다. 실측에서도 `nproc = 2`였습니다. 노드 예시를 Graviton으로 둔 것은 맞으며, 그 이유를 주석으로 적어 두면 좋습니다.

**기타**
11. `Headless Game Simulator (PUBG/inZOI …)`에 실제 게임 타이틀명이 남아 있습니다. 공개 저장소라면 일반 명칭으로 바꾸는 것을 검토하세요.
12. Pre-warmed Pool의 MicroVM에도 Egress Network Policy가 적용되어야 합니다(Active와 같은 파드 템플릿). 표시를 Pool 쪽까지 넓히는 것을 권장합니다.

</details>

## 게임 RL은 무엇이고, GPU 모델과 샌드박스는 각각 무슨 일을 하나?

강화학습(RL)은 **모델이 직접 행동해 보고, 그 결과로 받은 점수(보상)를 기준으로 더 좋은 행동을 하도록 스스로 고쳐 나가는 학습 방식**입니다. 정답 데이터를 보여 주는 지도학습과 달리, "해 보고 → 채점받고 → 고친다"를 수없이 반복합니다.

![](https://github.com/gnosia93/eks-rl-sandbox/blob/main/images/rl-game-loop.jpg)

<details open>
<summary><b>폐쇄 루프 다이어그램 검토 코멘트</b></summary>

1. **제목 용어**: "Post-Training RL 폐쇄 루프"에 ② "헤드리스 게임 엔진 1틱 진행"이 함께 들어 있습니다. 아래 표처럼 (A) 게임 RL과 (B) Post-training(Agentic RL/RLVR)은 다른 갈래이므로, 제목을 **"RL 롤아웃 폐쇄 루프 (게임 RL · Agentic RL 공통)"**처럼 두 경우를 모두 포괄하는 표현으로 바꾸는 것을 권장합니다.
2. **③ 채점의 "Reward Model 기반 보상"**: 보상 모델(Reward Model)은 신경망이라 **GPU**에서 추론합니다. CPU 샌드박스 박스 안에 있으면 오해를 부릅니다. 샌드박스는 "실행 결과(점수·테스트 통과 여부) 반환"까지만 하고, 보상 계산(Rule-based 또는 Reward Model)은 GPU 쪽 Reward Function으로 옮기는 것이 정확합니다. 이 저장소 구현도 샌드박스가 테스트 결과를 돌려주면 트레이너가 보상으로 변환합니다.
3. **비동기 분리 누락**: 그림의 ①→②→③→④는 동기식 루프입니다. 실측에서 동기식은 **스텝 시간의 약 70%가 GPU 유휴**(샌드박스 대기)였습니다. 하단 최적화 목록에 **"큐 기반 비동기 롤아웃 (생성·학습과 샌드박스 실행 중첩)"**을 추가하고, [비동기 아키텍처](bottlenecks/async-rollout-architecture.md)를 연결하는 것을 권장합니다.
4. **하단 최적화 항목의 우선순위**: 실측상 가장 큰 병목은 웜 풀 고갈로 인한 **샌드박스 할당 지연**(p99 22~25초)이었고, 세션 재사용이 가장 직접적인 해결책이었습니다. "세션 재사용"을 맨 앞에 두는 현재 배치는 실측과 맞습니다. 여기에 "웜 풀 크기 ≥ 동시 롤아웃 수 × 1.2"를 함께 적으면 좋습니다.
5. **B300 표기**: 목표 구성(B300)이라면 그대로 두되, 이 저장소의 실측은 g6e(L40S)로 했다는 점을 캡션에 적어 두면 결과표와 혼동이 없습니다.
6. **"수백~수천 개 MicroVM 병렬 실행 (Warm Pool)"**: Nitro Sandbox는 노드당 샌드박스 수가 **노드 vCPU × 5**로 제한되고, 메모리가 보통 먼저 바닥납니다. 규모를 적을 때 "노드 N대 기준"을 함께 적는 것을 권장합니다.

</details>

샌드박스에서 실행해 보상을 받는 RL은 크게 두 갈래입니다. 이 중 **일반적으로 "게임 RL"이라고 부르는 것은 (A)** 이고, (B)는 보통 Agentic RL / RLVR / LLM Post-training 이라고 부릅니다. (B)의 실행 환경이 게임이면 "LLM 에이전트용 게임 환경"이라고 하는 정도로, 이를 게임 RL이라고 부르지는 않습니다.

| 구분 | (A) 게임 RL — 게임을 플레이하는 에이전트 학습 | (B) Agentic RL / RLVR — LLM Post-training |
| :--- | :--- | :--- |
| GPU 모델 | 작은 정책 신경망(MLP·CNN·Transformer) | LLM (수억~수천억 파라미터) |
| 모델의 출력(행동) | 매 틱의 조작 입력 (이동·공격·스킬 등) | 텍스트: 게임 명령, 툴 호출, **Lua/C#/C++ 게임 코드** |
| 샌드박스가 하는 일 | 헤드리스 게임 엔진에서 1틱씩 진행 후 다음 상태 반환 | 생성된 명령·코드를 게임 엔진·컴파일러·테스트로 실행 |
| 보상 | 점수, 승패, 생존 시간, 클리어 여부 | 테스트 통과, 퀘스트 성공, 버그 재현 성공 |
| 활용 예 | NPC/봇 AI, 자동 QA 플레이 봇, 밸런스 테스트 | 게임 스크립트 코딩 에이전트, QA 에이전트, 운영 툴 에이전트 |

- **GPU**는 "생각하는 쪽"입니다. ① 행동/코드를 생성(추론)하고 ④ 보상을 반영해 가중치를 업데이트합니다. GPU가 가장 비싼 자원이라 **샌드박스 결과를 기다리며 노는 시간(GPU Bubble)을 줄이는 것**이 이 저장소의 핵심 주제입니다.
- **CPU 샌드박스**는 "직접 해 보는 쪽"입니다. 모델이 만든 행동·코드를 실제로 실행해 채점합니다. 샌드박스로 격리하는 이유는 다음과 같습니다.
  1. 모델이 만든 **검증되지 않은 코드**가 호스트나 다른 작업을 망가뜨리지 못하게 하려고
  2. **에피소드마다 깨끗한 환경**에서 다시 시작하려고 (재현성)
  3. 모델이 메모리·패킷 조작처럼 **채점을 속이는 보상 해킹**을 하지 못하게 하려고
  4. 수백~수천 개를 **동시에 띄우고 지우기** 쉽게 하려고
- 이 저장소의 실측 테스트([`src/rl`](src/rl/grpo_sandbox.py))는 **게임 RL이 아니라 (B) 코드 RLVR** 입니다. 소형 코딩 LLM(Qwen2.5-Coder-0.5B)이 Python 문제(MBPP)의 코드를 생성하면, 샌드박스가 테스트를 실행해 통과 여부를 보상으로 돌려줍니다. "GPU 생성 → CPU 샌드박스 실행·채점 → GPU 학습"이라는 **인프라 패턴(샌드박스 할당·실행·GPU 유휴 병목)을 측정하기 위한 대리 실험**이며, 게임 스크립트 코딩 에이전트 학습과는 구조가 같습니다.
- (A) 게임 RL은 패턴이 다릅니다. 정책 모델이 작고, 샌드박스 하나가 에피소드 하나를 오래 유지하면서 **짧은 관측/행동 메시지를 매 틱 수천 번 주고받기 때문에**, 샌드박스 생성 속도보다 왕복 지연(RTT)·패킷 처리량(PPS)·게임 엔진 틱 연산 속도가 병목이 됩니다. 엔진 틱 연산 속도는 [EC2 세대별 엔진 벤치마크](benchmark-results.md)로 측정합니다.

## 헤드리스(Headless) 게임 엔진이란?

**화면에 그리는 일(렌더링)과 사람을 위한 입출력을 빼고, 게임 로직만 CPU에서 돌리는 실행 모드**입니다.

| 빠지는 것 (출력 계층) | 그대로 도는 것 (게임 로직 계층) |
| :--- | :--- |
| 렌더링: 그래픽 API(DirectX·Vulkan·Metal·OpenGL), 셰이더, GPU 드로우 콜 | 게임 루프(틱/프레임 업데이트) |
| 윈도우·화면 출력 | 게임 플레이 로직: 스크립트, 상태 머신, 전투·스킬 판정 |
| 오디오 출력 | 물리: 충돌, 강체, 레이캐스트 |
| 키보드·패드 입력 장치 | AI: 내비게이션, 행동 트리 / 애니메이션 상태 계산 / 네트워크 동기화 |

| 엔진 | 헤드리스 실행 방식 |
| :--- | :--- |
| Unreal | **Dedicated Server 빌드 타깃**: 렌더링 코드가 빠진 서버용 바이너리를 따로 빌드 |
| Unity | **Dedicated Server 빌드**, 또는 `-batchmode -nographics` 옵션 |
| Godot | `--headless`: 렌더링·오디오 드라이버를 아무것도 출력하지 않는 더미로 바꿔 실행 |

원래 멀티플레이 게임의 데디케이티드 서버용 기능이라, 게임 로직이 서버에서 판정되는 구조일수록 헤드리스로 깔끔하게 분리됩니다. RL에 적용할 때는 다음을 확인해야 합니다.

1. **관측(Observation)이 화면 픽셀이면 헤드리스로는 부족합니다.** 에이전트가 화면 이미지를 보고 학습한다면 화면 출력 없이 이미지만 그리는 오프스크린 렌더링(EGL/Vulkan)이나 소프트웨어 렌더링이 필요합니다. 이때는 샌드박스에도 GPU가 필요합니다(GPU 샌드박스).
2. **좌표·HP·인벤토리 같은 수치형 관측이면 순수 CPU로 충분합니다.** 대부분의 게임 RL이 여기에 해당하며, 그래서 샌드박스 노드를 CPU 인스턴스로 구성합니다.
3. **일부 로직이 렌더링에 묶여 있을 수 있습니다.** 예를 들어 애니메이션 본 위치를 GPU에서 계산하는 스키닝이나 화면 가시성 기반 판정이 있으면 헤드리스 빌드에서 결과가 달라질 수 있어 사전 확인이 필요합니다.

## Guide 

- [OpenSandbox 아키텍처 및 EKS · Post-training RL 적용 가이드](opensandbox-eks-rl-guide.md)
- [GPU 유휴(Bubble) 병목 진단 가이드](bottlenecks/gpu-bubble-diagnosis.md)
- [샌드박스 병목 원인과 해결 방안 (네트워크 · 비네트워크)](bottlenecks/bottleneck-solutions.md)

