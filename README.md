# eks-rl-rollout

> Benchmarks of RL rollout sandboxes on Amazon EKS with OpenSandbox: runc, user namespaces, gVisor, Kata (QEMU/Firecracker/Cloud Hypervisor), and EC2 Nitro Sandbox. Measures GPU idle bottlenecks and fixes them with session reuse, tmpfs, and async rollouts.


- 병목진단: [bottleneck-diagnosis](bottlenecks/gpu-bubble-diagnosis.md) · **핵심 결과 요약: [key-findings.md](key-findings.md)** · 측정 결과: [benchmark-results.md](benchmark-results.md) · 재현 실습: [workshop/](workshop/README.md) · 코드: [src/](src/)

![](images/eks-rl-sandbox-4.jpg)

## RL 롤아웃 아키텍처 

강화학습(RL)은 **모델이 직접 행동해 보고, 그 결과로 받은 점수(보상)를 기준으로 더 좋은 행동을 하도록 스스로 고쳐 나가는 학습 방식**입니다. 정답 데이터를 보여 주는 지도학습과 달리, "해 보고 → 채점받고 → 고친다"를 수없이 반복합니다.

![](images/rl-game-loop-2.jpg)


샌드박스에서 실행해 보상을 받는 RL은 크게 두 갈래입니다. 이 중 **일반적으로 "게임 RL"이라고 부르는 것은 (A)** 이고, (B)는 보통 Agentic RL / RLVR / LLM Post-training 이라고 부릅니다. (B)의 실행 환경이 게임이면 "LLM 에이전트용 게임 환경"이라고 하는 정도로, 이를 게임 RL이라고 부르지는 않습니다.

| 구분 | (A) 게임 RL — 게임을 플레이하는 에이전트 학습 | (B) Agentic RL / RLVR — LLM Post-training |
| :--- | :--- | :--- |
| GPU 모델 | 작은 정책 신경망(MLP·CNN·Transformer) | LLM (수억 ~ 수천억 파라미터) |
| 모델의 출력(행동) | 매 틱의 조작 입력 (이동·공격·스킬 등) | 텍스트: 게임 명령, 툴 호출, **Lua/C#/C++ 게임 코드** |
| 샌드박스가 하는 일 | 헤드리스 게임 엔진에서 1틱씩 진행 후 다음 상태 반환 | 생성된 명령·코드를 게임 엔진·컴파일러·테스트로 실행 |
| 보상 | 점수, 승패, 생존 시간, 클리어 여부 | 테스트 통과, 퀘스트 성공, 버그 재현 성공 |
| 활용 예 | NPC/봇 AI, 자동 QA 플레이 봇, 밸런스 테스트 | 게임 스크립트 코딩 에이전트, QA 에이전트, 운영 툴 에이전트 |


* GPU는 ① 행동/코드를 생성(추론)하고 ④ 보상을 반영해 가중치를 업데이트합니다. GPU가 가장 비싼 자원이라 샌드박스 결과를 기다리며 노는 시간(GPU Bubble)을 줄이는 것이 중요합니다.

* CPU 샌드박스는 모델이 만든 행동·코드를 실제로 실행해 채점합니다. 샌드박스로 격리하는 첫 번째 이유는 모델이 만든 검증되지 않은 코드가 호스트나 다른 작업을 망가뜨리지 못하게 하기 위해서입니다. 또한 에피소드마다 깨끗한 환경에서 다시 시작할 수 있어 재현성이 보장되고, 모델이 메모리나 패킷을 조작해 채점을 속이는 보상 해킹도 막을 수 있습니다. 

- 이 저장소의 실측 테스트([`src/rl`](src/rl/grpo_sandbox.py))는 **게임 RL이 아니라 (B) 코드 RLVR** 입니다. 소형 코딩 LLM(Qwen2.5-Coder-0.5B)이 Python 문제(MBPP)의 코드를 생성하면, 샌드박스가 테스트를 실행해 통과 여부를 보상으로 돌려줍니다. "GPU 생성 → CPU 샌드박스 실행·채점 → GPU 학습"이라는 **인프라 패턴(샌드박스 할당·실행·GPU 유휴 병목)을 측정하기 위한 대리 실험**이며, 게임 스크립트 코딩 에이전트 학습과는 구조가 같습니다.
- (A) 게임 RL은 패턴이 다릅니다. 정책 모델이 작고, 샌드박스 하나가 에피소드 하나를 오래 유지하면서 **짧은 관측/행동 메시지를 매 틱 수천 번 주고받기 때문에**, 샌드박스 생성 속도보다 왕복 지연(RTT)·패킷 처리량(PPS)·게임 엔진 틱 연산 속도가 병목이 됩니다. 엔진 틱 연산 속도는 [EC2 세대별 엔진 벤치마크](benchmark-results.md)로 측정합니다.

> [!INFORMATION]
> #### 롤아웃(Rollout)이란?
> 롤아웃은 현재 모델(정책)로 환경에서 처음부터 끝까지 직접 해 보고, 그 과정에서 나온 상태·행동·보상의 기록을 얻는 것입니다. 바둑이나 백개먼 같은 보드게임에서 "현재 국면부터 끝까지 둬 본다(roll out)"고 하던 표현이 강화학습 용어로 자리 잡았습니다.
> 강화학습은 롤아웃과 학습을 번갈아 반복합니다. 롤아웃 단계에서는 GPU에서 모델이 행동이나 코드를 생성하고, CPU 샌드박스가 이를 실제로 실행해 채점합니다. 학습 단계에서는 이렇게 모은 기록과 보상을 바탕으로 GPU가 모델의 가중치를 업데이트합니다. 업데이트된 모델은 다시 다음 롤아웃에 쓰이므로, 모델은 자기가 직접 해 본 경험으로부터 점점 나아집니다.
> 롤아웃 하나의 범위는 분야마다 다릅니다. 게임에서는 시작부터 승패가 날 때까지의 한 판이 롤아웃 하나이고, LLM 강화학습에서는 문제 하나에 대한 응답을 생성하고 실행해 채점하는 과정이 롤아웃 하나입니다.
> 실제 학습에서는 롤아웃이 전체 시간의 상당 부분을 차지하는 경우가 많습니다. 생성된 코드를 실행하고 테스트하는 데 시간이 걸리고, 그중 가장 느린 롤아웃이 끝나야 다음 학습을 시작할 수 있기 때문입니다. 이렇게 롤아웃이 늦어져 학습 GPU가 아무 일도 하지 못하고 기다리는 시간을 GPU Bubble이라고 하며, 비싼 GPU를 효율적으로 쓰려면 이 시간을 줄이는 것이 중요합니다.



## Guide 

- [1. **핵심 결과 — 설계 판단에 바로 쓰는 결론**](key-findings.md)
- [2. OpenSandbox 아키텍처 및 EKS RL 적용 가이드](opensandbox-eks-rl-guide.md)
- [3. GPU 유휴(Bubble) 병목 진단 가이드](bottlenecks/gpu-bubble-diagnosis.md)
- [4. RL 샌드박스 환경의 병목 원인과 해결 방안](bottlenecks/bottleneck-solutions.md)
- [5. 비동기 롤아웃 아키텍처 (on/off-policy)](bottlenecks/async-rollout-architecture.md)
- [6. SOCI 사용/미사용 이미지 기동 비교와 RL 에서의 의미](soci-benchmark.md)
- [7. 워크샵: 직접 재현하기](workshop/README.md)


## Appendix

- [1. 샌드박스 런타임별 아키텍처 와 제한사항](sandbox-runtimes.md)
- [2. 샌드박스 종류별 성능 측정 결과](benchmark-results.md)
- [3. EKS/EC2에서 ECR 이미지 Pull 시간 줄이기](bottlenecks/reduce-image-pulltime.md)
