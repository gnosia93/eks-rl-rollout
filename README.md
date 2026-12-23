# eks-rl-rollout

> Benchmarks of RL rollout sandboxes on Amazon EKS with OpenSandbox: runc, user namespaces, gVisor, Kata (QEMU/Firecracker/Cloud Hypervisor), and EC2 Nitro Sandbox. Measures GPU idle bottlenecks and fixes them with session reuse, tmpfs, and async rollouts.

하나의 Amazon EKS 클러스터에서 **GPU 트레이너(정책 모델)** 와 **CPU 롤아웃 샌드박스(OpenSandbox)** 를 함께 운영할 때,
샌드박스 런타임(runc · runc + 사용자 네임스페이스 · gVisor · Kata-QEMU / Firecracker / Cloud Hypervisor · EC2 Nitro Sandbox)별 성능과 RL 스텝 구간별 병목을 실측한 저장소입니다.

- **핵심 결과 요약: [key-findings.md](key-findings.md)** · 측정 결과: [benchmark-results.md](benchmark-results.md) · 재현 실습: [workshop/](workshop/README.md) · 코드: [src/](src/)

![](images/eks-rl-sandbox-3.jpg)

<details>
<summary><b>아키텍처 다이어그램(eks-rl-sandbox-3.jpg) 검토 코멘트 — 실측 기준</b></summary>

1. **"< 1s Allocation (warm pool hit)"**: 동시 1개 claim p50 은 0.27 ~ 0.55초로 맞지만, 동시 64개 claim 은 p99 1.8 ~ 3.1초까지 늘어납니다. "동시 요청 수에 따라 수 초"를 함께 적거나 `c=1 기준`으로 표기하는 것을 권장합니다.
2. **"Graviton recommended (avoids Intel SMT 2 vCPU rounding)"**: 근거(요청 vCPU를 물리 코어 단위로 올림, Intel 에서 1 vCPU 요청 → 2 vCPU)는 맞습니다. 다만 이 저장소의 Nitro 측정은 **c7i.4xlarge(Intel)** 로 했으므로, Graviton 으로 배포할 때는 해당 리전·인스턴스에서 Nitro Sandbox 지원 여부를 먼저 확인하세요.
3. **Default Throttle 표기**: 기본값(네트워크 100Mbps / 1,500pps, 디스크 50MBps)과 `sandbox.amazonaws.com/*` 어노테이션으로 끌 수 있다는 내용은 맞습니다. 정확한 키는 `ingress-bandwidth`, `egress-bandwidth`, `ingress-packets-per-second`, `egress-packets-per-second`, `overlay-disk-bandwidth`, `overlay-disk-iops` (값 `"disabled"`) 입니다.
4. **노드당 샌드박스 수**: c7i.4xlarge(16 vCPU) 1대에 2 vCPU 샌드박스가 약 15개 들어갔습니다(밀도 상한은 노드 vCPU × 5 이지만 실제로는 코어 반올림·메모리가 먼저 찹니다). "수백 ~ 수천 개" 규모를 적을 때는 노드 수 기준을 함께 적는 것을 권장합니다.
5. **Session Reuse (Recommended)**: 실측과 일치합니다. 롤아웃마다 claim/kill 하던 것을 재사용으로 바꾸면 runc 기준 RL 스텝 시간이 37.1초 → 11.5초(-69%)로 줄었습니다.

</details>

## 게임 RL은 무엇이고, GPU 모델과 샌드박스는 각각 무슨 일을 하나?

강화학습(RL)은 **모델이 직접 행동해 보고, 그 결과로 받은 점수(보상)를 기준으로 더 좋은 행동을 하도록 스스로 고쳐 나가는 학습 방식**입니다. 정답 데이터를 보여 주는 지도학습과 달리, "해 보고 → 채점받고 → 고친다"를 수없이 반복합니다.

![](images/rl-game-loop.jpg)

<details open>
<summary><b>폐쇄 루프 다이어그램 검토 코멘트</b></summary>

1. **제목 용어**: "Post-Training RL 폐쇄 루프"에 ② "헤드리스 게임 엔진 1틱 진행"이 함께 들어 있습니다. 아래 표처럼 (A) 게임 RL과 (B) Post-training(Agentic RL/RLVR)은 다른 갈래이므로, 제목을 **"RL 롤아웃 폐쇄 루프 (게임 RL · Agentic RL 공통)"**처럼 두 경우를 모두 포괄하는 표현으로 바꾸는 것을 권장합니다.
2. **③ 채점의 "Reward Model 기반 보상"**: 보상 모델(Reward Model)은 신경망이라 **GPU**에서 추론합니다. CPU 샌드박스 박스 안에 있으면 오해를 부릅니다. 샌드박스는 "실행 결과(점수·테스트 통과 여부) 반환"까지만 하고, 보상 계산(Rule-based 또는 Reward Model)은 GPU 쪽 Reward Function으로 옮기는 것이 정확합니다. 이 저장소 구현도 샌드박스가 테스트 결과를 돌려주면 트레이너가 보상으로 변환합니다.
3. **비동기 분리 누락**: 그림의 ①→②→③→④는 동기식 루프입니다. 실측에서 동기식은 **스텝 시간의 약 70%가 GPU 유휴**(샌드박스 대기)였습니다. 하단 최적화 목록에 **"큐 기반 비동기 롤아웃 (생성·학습과 샌드박스 실행 중첩)"**을 추가하고, [비동기 아키텍처](bottlenecks/async-rollout-architecture.md)를 연결하는 것을 권장합니다.
4. **하단 최적화 항목의 우선순위**: 실측상 가장 큰 병목은 웜 풀 고갈로 인한 **샌드박스 할당 지연**(p99 22 ~ 25초)이었고, 세션 재사용이 가장 직접적인 해결책이었습니다. "세션 재사용"을 맨 앞에 두는 현재 배치는 실측과 맞습니다. 여기에 "웜 풀 크기 ≥ 동시 롤아웃 수 × 1.2"를 함께 적으면 좋습니다.
5. **B300 표기**: 목표 구성(B300)이라면 그대로 두되, 이 저장소의 실측은 g6e(L40S)로 했다는 점을 캡션에 적어 두면 결과표와 혼동이 없습니다.
6. **"수백 ~ 수천 개 MicroVM 병렬 실행 (Warm Pool)"**: Nitro Sandbox는 노드당 샌드박스 수가 **노드 vCPU × 5**로 제한되고, 메모리가 보통 먼저 바닥납니다. 규모를 적을 때 "노드 N대 기준"을 함께 적는 것을 권장합니다.

</details>

샌드박스에서 실행해 보상을 받는 RL은 크게 두 갈래입니다. 이 중 **일반적으로 "게임 RL"이라고 부르는 것은 (A)** 이고, (B)는 보통 Agentic RL / RLVR / LLM Post-training 이라고 부릅니다. (B)의 실행 환경이 게임이면 "LLM 에이전트용 게임 환경"이라고 하는 정도로, 이를 게임 RL이라고 부르지는 않습니다.

| 구분 | (A) 게임 RL — 게임을 플레이하는 에이전트 학습 | (B) Agentic RL / RLVR — LLM Post-training |
| :--- | :--- | :--- |
| GPU 모델 | 작은 정책 신경망(MLP·CNN·Transformer) | LLM (수억 ~ 수천억 파라미터) |
| 모델의 출력(행동) | 매 틱의 조작 입력 (이동·공격·스킬 등) | 텍스트: 게임 명령, 툴 호출, **Lua/C#/C++ 게임 코드** |
| 샌드박스가 하는 일 | 헤드리스 게임 엔진에서 1틱씩 진행 후 다음 상태 반환 | 생성된 명령·코드를 게임 엔진·컴파일러·테스트로 실행 |
| 보상 | 점수, 승패, 생존 시간, 클리어 여부 | 테스트 통과, 퀘스트 성공, 버그 재현 성공 |
| 활용 예 | NPC/봇 AI, 자동 QA 플레이 봇, 밸런스 테스트 | 게임 스크립트 코딩 에이전트, QA 에이전트, 운영 툴 에이전트 |

- **GPU**는 "생각하는 쪽"입니다. ① 행동/코드를 생성(추론)하고 ④ 보상을 반영해 가중치를 업데이트합니다. GPU가 가장 비싼 자원이라 **샌드박스 결과를 기다리며 노는 시간(GPU Bubble)을 줄이는 것**이 이 저장소의 핵심 주제입니다.
- **CPU 샌드박스**는 "직접 해 보는 쪽"입니다. 모델이 만든 행동·코드를 실제로 실행해 채점합니다. 샌드박스로 격리하는 이유는 다음과 같습니다.
  1. 모델이 만든 **검증되지 않은 코드**가 호스트나 다른 작업을 망가뜨리지 못하게 하려고
  2. **에피소드마다 깨끗한 환경**에서 다시 시작하려고 (재현성)
  3. 모델이 메모리·패킷 조작처럼 **채점을 속이는 보상 해킹**을 하지 못하게 하려고
  4. 수백 ~ 수천 개를 **동시에 띄우고 지우기** 쉽게 하려고
- 이 저장소의 실측 테스트([`src/rl`](src/rl/grpo_sandbox.py))는 **게임 RL이 아니라 (B) 코드 RLVR** 입니다. 소형 코딩 LLM(Qwen2.5-Coder-0.5B)이 Python 문제(MBPP)의 코드를 생성하면, 샌드박스가 테스트를 실행해 통과 여부를 보상으로 돌려줍니다. "GPU 생성 → CPU 샌드박스 실행·채점 → GPU 학습"이라는 **인프라 패턴(샌드박스 할당·실행·GPU 유휴 병목)을 측정하기 위한 대리 실험**이며, 게임 스크립트 코딩 에이전트 학습과는 구조가 같습니다.
- (A) 게임 RL은 패턴이 다릅니다. 정책 모델이 작고, 샌드박스 하나가 에피소드 하나를 오래 유지하면서 **짧은 관측/행동 메시지를 매 틱 수천 번 주고받기 때문에**, 샌드박스 생성 속도보다 왕복 지연(RTT)·패킷 처리량(PPS)·게임 엔진 틱 연산 속도가 병목이 됩니다. 엔진 틱 연산 속도는 [EC2 세대별 엔진 벤치마크](benchmark-results.md)로 측정합니다.

## 롤아웃(Rollout)이란?

**현재 정책(모델)으로 환경에서 직접 끝까지 해 보고, 그 기록(상태·행동·보상 = trajectory)을 얻는 것**을 RL에서 롤아웃이라고 합니다. 백개먼·바둑 같은 보드게임에서 "현재 국면부터 끝까지 둬 본다(roll out)"는 표현이 RL 용어로 굳어졌습니다.

| 단계 | 하는 일 | 자원 | 이 저장소의 계측 구간 |
| :--- | :--- | :--- | :--- |
| **롤아웃 (데이터 수집)** | 모델이 행동·코드 생성 → 환경(샌드박스)에서 실행 → 결과·보상 수신 | GPU(생성) + **CPU 샌드박스(실행·채점)** | T1 생성, T2 ~ T5 샌드박스 |
| **학습 (업데이트)** | 모은 롤아웃으로 가중치 업데이트 | GPU | T6 업데이트 |

- 게임 RL: 롤아웃 1개 = 에피소드 1판 (시작부터 승패·사망·시간 초과까지 매 틱 행동)
- LLM RLVR: 롤아웃 1개 = 프롬프트 1개에 대한 응답(멀티턴이면 대화·툴 호출 전체) 생성 + 실행 + 채점 (이 저장소 실측: 스텝당 64개 = 문제 8 × 응답 8)
- **샌드박스는 롤아웃 단계에만 쓰입니다.** 그래서 이 단계를 처리하는 프로세스를 *롤아웃 워커*, 샌드박스를 *롤아웃 샌드박스*라고 부르며, GPU Bubble은 "롤아웃이 느려서 학습 GPU가 기다리는 문제"입니다.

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

- [**핵심 결과 — 설계 판단에 바로 쓰는 결론**](key-findings.md)
- [OpenSandbox 아키텍처 및 EKS · Post-training RL 적용 가이드](opensandbox-eks-rl-guide.md)
- [샌드박스 런타임별 아키텍처 · 장단점 · 제한사항 (runc · userns · gVisor · Kata · Nitro · bubblewrap · 기타)](sandbox-runtimes.md)
- [GPU 유휴(Bubble) 병목 진단 가이드](bottlenecks/gpu-bubble-diagnosis.md)
- [샌드박스 병목 원인과 해결 방안 (네트워크 · 비네트워크)](bottlenecks/bottleneck-solutions.md)
- [큐 기반 비동기 롤아웃 아키텍처와 CPU 사이징](bottlenecks/async-rollout-architecture.md)
- [샌드박스 종류별 성능 측정 결과](benchmark-results.md)
- [SOCI 사용/미사용 이미지 기동 비교와 RL 에서의 의미](soci-benchmark.md)
- [워크샵: 직접 재현하기](workshop/README.md)

