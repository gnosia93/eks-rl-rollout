# OpenSandbox 아키텍처 및 EKS · Post-training RL 적용 가이드

## 1. OpenSandbox 개요
**OpenSandbox**는 AI 에이전트가 코드를 실행하고, 파일을 다루며, 브라우저나 데스크톱을 조작할 때 필요한 격리된 실행 환경을 제공하는 오픈소스 플랫폼입니다. 알리바바가 주도해 공개했으며(Apache-2.0 라이선스), 2026년 10월 Linux Foundation 산하 Agentic AI Foundation(AAIF)에 기증되었습니다.

### 핵심 특징
- **프로토콜 우선·통합 API:** OpenAPI 스펙을 기준으로 샌드박스 생명주기(생성·정지·연장·삭제)와 실행 API를 표준화해, 로컬 Docker부터 Kubernetes 기반 대규모 분산 스케줄링까지 동일한 인터페이스로 제어합니다.
- **강한 보안 격리:** 기본 컨테이너(`runc`) 외에 gVisor, Kata Containers, Firecracker microVM, AWS Nitro Sandboxes 같은 보안 런타임을 선택해 호스트 침투 위험을 줄입니다.
- **네트워크·자격 증명 제어:** 인그레스 게이트웨이와 샌드박스별 이그레스 정책으로 트래픽을 통제하고, 자격 증명 저장소(Vault)로 시크릿 노출을 최소화합니다.
- **개발자 생태계:** Python, Java/Kotlin, TypeScript/JavaScript, C#/.NET, Go SDK와 `osb` CLI, MCP 서버 통합을 지원합니다.

---

## 2. Amazon EKS 배포 및 AWS Nitro Sandboxes 연동

OpenSandbox는 Kubernetes 네이티브 실행 백엔드와 Helm 차트, CRD(`BatchSandbox`, `Pool` 등)를 지원하므로 Amazon EKS에 배포해 사용할 수 있습니다.

### EKS 핵심 구성 요소
- **컨트롤 플레인 및 라우팅:** `opensandbox-server`(생명주기 API 서버), 컨트롤러(CRD), `opensandbox-ingress-gateway`(트래픽 라우팅 프록시)를 EKS 파드로 배포합니다.
- **외부 노출:** 게이트웨이 앞단에 AWS ALB/NLB를 연결해 외부 애플리케이션이나 에이전트가 SDK/CLI로 접근합니다.
- **스토리지·이미지:** 상태 유지가 필요한 경우 Amazon EBS CSI 드라이버 기반 PVC를 연동하고, 외부 레지스트리 의존 제거(보안·Pull 속도·Rate Limit 회피)를 위해 Amazon ECR 이미지 미러링 구성을 권장합니다.

### AWS Nitro Sandboxes(2026년 11월 출시) 연동
- **동작 원리:** EKS 1.36+ 환경에서 파드 스펙에 전용 `RuntimeClass`(`isolated-sandbox` 또는 `confidential-sandbox`)를 지정하면 `containerd-shim-nitro-sandbox-v2`와 Firecracker를 거쳐 하드웨어 격리 경량 VM으로 파드를 실행합니다.
- **장점:** 기존에는 Firecracker/Kata 기반 MicroVM 격리를 위해 비싼 베어메탈(`.metal`) 인스턴스가 필요했으나, Nitro Sandboxes는 일반 Nitro 기반 EC2 인스턴스에서도 추가 비용 없이 1단계(First-Level) 하드웨어 격리를 제공합니다. 또한 VPC CNI, Pod Identity, EBS/EFS/S3 볼륨, CloudWatch 등 EKS 네이티브 기능이 유지됩니다.
- **주의 사항:** 부모 EC2 노드에 AWS Nitro Enclaves 옵션 활성화가 필요하며, VM 스냅샷·일시정지/재개(Pause/Resume) 기능은 지원하지 않습니다.

---

## 3. 백엔드 및 보안 격리 런타임 비교

### 3.1 오케스트레이션 백엔드 (`runtime.type`)
- **Docker (`type = "docker"`):** 단일 호스트 Docker 데몬에서 실행. 설치와 기동이 빠르고 로컬 개발·테스트에 적합하지만 대규모 병렬 확장이 어렵습니다.
- **Kubernetes (`type = "kubernetes"`):** EKS 등 K8s 클러스터에서 파드로 스케줄링(`BatchSandbox` 또는 K8s SIG `agent-sandbox`). 수백~수천 개 샌드박스 분산 실행, 웜 풀(Warm Pool), PVC 스토리지, 네트워크 정책 운영에 적합합니다.

### 3.2 보안 격리 런타임 (`secure_runtime`) 비교

| 구분 | 기본 컨테이너 (`runc`) | gVisor (`runsc`) | Kata Containers / Firecracker / Nitro Sandbox |
| :--- | :--- | :--- | :--- |
| **격리 방식** | 호스트 커널 공유 (네임스페이스·cgroups) | 유저스페이스 커널이 시스템 콜 가로채기 | 샌드박스당 전용 경량 MicroVM (하드웨어 가상화) |
| **보안 수준** | 낮음 (커널 취약점 시 호스트 탈출 위험) | 중간~높음 (커널 직접 노출 차단) | 최고 (완전한 커널 및 메모리 하드웨어 격리) |
| **기동 속도** | 가장 빠름 (수백 ms) | 빠름 (컨테이너와 유사) | 보통 (경량 VM 부팅으로 수백 ms~1초대 소요) |
| **실행·I/O 성능** | 네이티브 수준 (가장 빠름) | 시스템 콜·파일 I/O 빈번 시 오버헤드 발생 | CPU·메모리는 네이티브에 근접, 디스크·네트워크 가상화 오버헤드 소폭 존재 |
| **단점·주의점** | 비신뢰 코드 실행 환경에는 부적합 | 일부 시스템 콜 제약, NAT 기반 Egress 정책 충돌 가능 | 전용 런타임/KVM 또는 Nitro Sandbox 설정 필요, VM당 메모리 오버헤드 발생 |

### 3.3 MicroVM 격리 기술 아키텍처·성능 상세 비교

| 비교 항목 | Firecracker (베어메탈 직접 제어) | Kata Containers (K8s 범용) | AWS Nitro Sandboxes (EKS) |
| :--- | :--- | :--- | :--- |
| **아키텍처 특징** | Rust 기반 초경량 VMM. 호스트 `/dev/kvm`을 직접 호출해 최소 장치만 에뮬레이션 | K8s CRI와 VMM(QEMU, Cloud Hypervisor, Firecracker)을 연결하는 표준 런타임 | Firecracker가 `/dev/nitro_enclaves`를 통해 밑단의 **Nitro 하이퍼바이저에 1단계 게스트 VM을 직결** |
| **가상화 계층** | 호스트 KVM 직접 사용 (1단계) | 베어메탈 시 1단계 / 일반 VM 시 **2단계(중첩 가상화)** | **Nitro 하이퍼바이저 직결 (1단계)** |
| **콜드 스타트** | **가장 빠름 (~100~120ms)** | 보통 (~150~480ms, VMM에 따라 상이) | 빠름~보통 (Firecracker 기반, 수백 ms~1초대) |
| **메모리 오버헤드** | **최소 (~5~10MB)** + 게스트 커널 | 높음 (~50~150MB, 에이전트·VMM 포함) | 낮음~보통 (Firecracker + `nitro-sandbox-agent`) |
| **메모리 오버커밋** | 가능 | 가능 | **불가** (메모리 풀에서 고정 할당) |
| **CPU 밀도 및 스케줄링** | 가장 유연 (NUMA·CPU 피닝 직접 제어) | 노드 자원 한도 내 유연하게 스케줄링 | CPU 오버커밋은 노드 vCPU의 최대 5배로 제한 (Graviton은 vCPU = 물리 코어이므로 SMT 공유 없이 코어를 온전히 활용하는 데 유리) |
| **스냅샷 / Pause-Resume** | **지원** (초고속 복원 가능) | VMM에 따라 지원 | **미지원** (스냅샷, 일시정지/재개, 메모리 벌루닝 불가) |

---

## 4. 게임사 Post-training 강화학습(RL) 활용 및 웜 풀(Warm Pool)

### 4.1 Post-training RL(RLVR / Agentic RL)에서의 역할
최근 LLM Post-training은 실행 결과로 보상을 검증하는 RLVR(Reinforcement Learning with Verifiable Rewards)과 멀티턴 에이전트 RL을 중심으로, GRPO·PPO 등의 알고리즘을 활용해 발전하고 있으며, OpenSandbox는 모델이 생성한 행동을 **수만 번 병렬 실행해 보상(Reward)을 산출하는 대규모 롤아웃(Rollout) 실행기** 역할을 수행합니다.

1. **게임 환경·시뮬레이터 기반 RL 롤아웃:** 경량 헤드리스(Headless) 게임 클라이언트나 게임 로직 시뮬레이터를 샌드박스 이미지로 패키징해 수백~수천 개 동시 실행하고, 리워드 해킹(메모리·패킷 변조)을 커널 격리 및 Egress 통제로 차단합니다.
2. **게임 엔진·스크립트 코딩 에이전트 학습:** 언리얼 엔진(C++), Unity(C#), Lua 스크립트, 셰이더 코드 생성·수정 모델의 컴파일 및 유닛/씬 테스트 검증 환경으로 활용합니다.
3. **QA 및 밸런스 테스트 에이전트 학습:** 스테이지 클리어·버그 재현 에이전트 학습 시 에피소드마다 깨끗하게 초기화된 환경을 고속으로 생성하고 폐기합니다.

### 4.2 웜 풀(Warm Pool)의 개념과 필요성
**웜 풀(Warm Pool)**은 샌드박스 요청이 들어오기 전에 **미리 부팅과 환경 초기화를 완료해 유휴(Idle) 상태로 대기시켜 두는 예비 파드 집합**으로, OpenSandbox에서는 `Pool` CRD로 정의합니다.

- **콜드 스타트 제거:** 스케줄링 → 이미지 다운로드 → MicroVM 부팅 및 시뮬레이터 초기화 과정을 사전에 완료해 두므로, 요청 시 수십 밀리초(ms) 수준(목표 <50ms)으로 즉시 샌드박스를 할당할 수 있습니다.
- **RL 학습 효율 극대화:** GPU 학습 노드가 롤아웃 환경 부팅을 기다리며 유휴 상태(GPU Bubble)에 빠지는 것을 방지합니다.
- **Nitro Sandboxes 제약 보완:** VM 스냅샷/Pause-Resume을 지원하지 않는 AWS Nitro Sandboxes 환경에서도, 완료된 파드를 폐기하고 웜 풀에서 즉시 새 파드를 할당·보충하는 패턴으로 빠른 학습 사이클을 유지할 수 있습니다.
- **트레이드오프:** 대기 중인 파드도 CPU·메모리를 점유하므로 유휴 비용이 발생하며, 학습 스케줄에 맞춘 풀 크기 조절(Karpenter 연동 등)이 중요합니다.

---

## 5. OpenSandbox + EKS 파이프라인 동작 방식: 자율 운영 인프라 vs 순차 호출 워크플로우

YAML(`RuntimeClass`, `Pool` 등)을 EKS에 배포해 두면 **샌드박스 생성·대기·보충은 Kubernetes 컨트롤러가 자동으로 수행**하지만, 실제 RL 스텝마다 샌드박스를 할당받아 쓰고 반납하는 과정은 **RL 학습 코드(Python SDK)가 매 스텝 순차적으로 호출하며 제어**합니다.

### 5.1 YAML 배포 후 자동으로 동작하는 부분 (상시 백그라운드)
인프라 팀이 초기 세팅 시 `RuntimeClass`와 `Pool` 리소스를 `kubectl apply`(또는 Helm)로 한 번 배포해 두면, 이후에는 사람이 개입하지 않아도 컨트롤러의 조정 루프(Reconciliation Loop)가 목표 상태를 감시하며 동작합니다.

- **`Pool` 컨트롤러의 자율 동작:** "유휴 상태로 최소 50개는 대기시켜라"(`capacitySpec.bufferMin`)와 같은 목표 상태와 전체 풀 크기 범위(`poolMin`/`poolMax`)를 정의해 두면, 컨트롤러가 EKS 노드에 MicroVM 파드를 미리 띄우고 초기화해 둡니다.
- **자동 보충(Auto-Replenish):** 학습 워커가 웜 풀에서 20개를 꺼내 쓰고 폐기하면, 컨트롤러가 부족분을 감지해 백그라운드에서 새 파드 20개를 부팅해 채워 넣습니다. (Nitro Sandboxes는 VM 재사용·스냅샷 복원을 지원하지 않으므로 "반납"이 아니라 **삭제 후 신규 부팅**입니다.)

### 5.2 RL 학습 코드가 매 스텝 순차적으로 호출하는 부분 (학습 루프)
샌드박스 할당과 코드/게임 실행은 정적 YAML로 미리 만들어 두는 것이 아니라, **GPU 클러스터의 롤아웃 워커(Python 코드)가 학습 스텝마다 API를 호출하여 수행**합니다.

1. **[정책 모델]** 게임 액션이나 코드 64개 생성
2. **[SDK/API 호출]** OpenSandbox API 서버에 샌드박스 64개 할당 요청 (Kubernetes 백엔드에서는 `poolRef: rl-game-sim-pool`, `replicas: 64`인 `BatchSandbox` 리소스로 처리)
3. **[EKS 컨트롤러]** 웜 풀에서 대기 중이던 파드 64개를 즉시 바인딩해 할당 (<50ms 목표)
4. **[SDK 실행]** 할당받은 각 샌드박스에 액션/코드를 전달해 실행(`sandbox.commands.run()` 등)하고 결과(점수·테스트 통과 여부·로그) 수집
5. **[SDK 종료]** `sandbox.kill()` 호출 → 사용이 끝난 파드 64개 삭제 (동시에 `Pool` 컨트롤러가 빈자리를 백그라운드에서 재충전)
6. **[트레이너]** 실행 결과를 보상(Reward)으로 변환해 모델 가중치를 업데이트한 뒤 **1번으로 돌아가 다음 스텝 반복**

> 위 호출명은 흐름을 설명하기 위한 예시입니다. 실제 메서드·파라미터 이름은 사용하는 OpenSandbox SDK 버전의 문서를 기준으로 확인하세요.

### 5.3 요약

| 구분 | 대상 리소스 / 주체 | 동작 방식 | 비유 |
| :--- | :--- | :--- | :--- |
| **상시 대기 인프라** | `RuntimeClass`, `Pool` (EKS 컨트롤러) | YAML 배포 후 백그라운드에서 자율 유지·보충 | 음료수를 항상 채워두는 **자판기** |
| **동적 워크플로우** | `BatchSandbox` 할당, 실행, 삭제 (Python SDK) | 매 학습 스텝마다 순차적으로 할당·실행·삭제 호출 | 필요할 때마다 뽑아 쓰는 **사용자 루프** |

---

## 6. Post-training RL 샌드박스 파이프라인 구축 가이드 (역할 및 단계별 절차)

이 파이프라인은 단일 직군이 혼자 구축하는 시스템이 아니라, **인프라/MLOps 플랫폼 팀**, **게임/시뮬레이션 엔지니어**, **AI/RL 리서치 엔지니어** 세 조직이 역할을 나누어 단계별로 구축합니다.

### 6.1 조직별 역할 분담

| 담당 조직 | 핵심 역할 | 주요 산출물 |
| :--- | :--- | :--- |
| **인프라 / MLOps 플랫폼 팀** | EKS 클러스터 구축, AWS Nitro Sandboxes 런타임 및 OpenSandbox 배포, 웜 풀·네트워크·보안 정책 운영 | Terraform/Helm 코드, Karpenter NodePool, OpenSandbox API 서버/게이트웨이, `Pool`/`BatchSandbox` CRD |
| **게임 클라이언트 / 시뮬레이션 팀** | 샌드박스 내부에서 실행될 경량 게임 환경(Headless) 또는 코드 빌드·검증 컨테이너 이미지 패키징 | 컨테이너 베이스 이미지(ECR 저장), 상태 초기화 및 액션 입력/상태 출력 인터페이스 |
| **AI / RL 리서치 엔지니어** | RL 프레임워크(veRL, OpenRLHF 등)와 OpenSandbox SDK 연동, 보상 함수(Reward Function) 설계 및 학습 루프 구동 | RL 학습 코드(GRPO/PPO), 비동기 롤아웃 워커, 보상 계산 로직 |

### 6.2 4단계 파이프라인 구축 절차

#### 1단계: EKS 기반 샌드박스 런타임 인프라 구축 (인프라 팀)
- **EKS 및 노드 풀 준비:** EKS 1.36+ 클러스터를 생성하고, AWS Nitro Enclaves 옵션이 활성화된 EC2 노드(예: Graviton 인스턴스)와 오토스케일러(Karpenter)를 구성합니다.
- **격리 런타임 설정:** `isolated-sandbox` `RuntimeClass`를 구성해 파드가 Nitro 하이퍼바이저 기반 경량 VM(MicroVM)으로 하드웨어 격리 실행되도록 합니다.
- **OpenSandbox 배포:** Helm 차트로 `opensandbox-server`, `opensandbox-ingress-gateway`, CRD 컨트롤러를 배포하고, 학습 클러스터에서 접근할 수 있도록 ALB/NLB와 보안 그룹, Egress 네트워크 정책(외부 인터넷·인스턴스 메타데이터 서버 접근 차단 등)을 적용합니다.

#### 2단계: 실행 환경(시뮬레이터/테스트) 이미지 패키징 (게임/환경 팀)
- **경량 이미지 빌드:** 렌더링을 제외한 헤드리스 게임 바이너리나 게임 엔진(Unreal/Unity) 빌드·테스트 도구를 리눅스 컨테이너 이미지로 패키징해 Amazon ECR에 푸시합니다. (Graviton 노드를 쓴다면 `arm64` 빌드가 필요합니다.)
- **웜 풀 등록:** 인프라 팀과 함께 `Pool` CRD에 해당 ECR 이미지와 유휴 대기 개수를 지정해, 클러스터가 MicroVM을 미리 부팅·초기화해 두도록 설정합니다.

#### 3단계: RL 학습 프레임워크와 OpenSandbox SDK 연동 (AI/RL 팀)
- **비동기 롤아웃 파이프라인 연결:** GPU 클러스터의 RL 프레임워크(예: veRL, OpenRLHF, Ray 기반 자체 트레이너) 롤아웃(Actor) 워커에 `opensandbox` Python SDK를 연동합니다.
- **실행 및 보상 루프 구현:**
  1. 웜 풀에서 샌드박스를 즉시 할당받습니다.
  2. 정책 모델이 생성한 게임 액션이나 코드를 SDK(`sandbox.commands.run()` 등)로 전달해 실행하고, 결과(게임 점수, 생존 시간, 컴파일·테스트 로그)를 받습니다.
  3. 결과를 보상 점수로 변환해 트레이너(Learner)로 넘기고, 사용이 끝난 샌드박스는 삭제(`kill`)해 웜 풀이 자동 보충되도록 합니다.

#### 4단계: 병목 튜닝 및 운영 자동화 (공동 작업)
- **스텝 타임(Step Time) 최적화:** GPU가 샌드박스 응답을 기다리며 유휴 상태(GPU Bubble)에 빠지지 않도록 웜 풀 크기, 동시 요청 배치 크기, 네트워크 타임아웃을 조율합니다. (상세 내용은 [`bottlenecks/`](bottlenecks/) 문서 참고)
- **리워드 해킹 및 폭주 방어:** 모델이 무한 루프나 비정상 시스템 콜을 실행하더라도 명령 실행 타임아웃, 샌드박스 TTL, CPU·메모리 리소스 한도로 자동 강제 종료되는지 검증합니다.

### 6.3 실무 도입 권장 순서
처음부터 전체 규모를 한 번에 구축하기보다는 아래 순서로 점진적으로 확장하는 것이 시행착오를 줄입니다.

1. **인프라 검증:** 인프라 팀이 EKS에 OpenSandbox + AWS Nitro Sandboxes 단일 노드를 구성합니다.
2. **단위 실행 테스트:** AI/게임 팀이 샘플 Python 또는 경량 게임 시뮬레이터 이미지를 올려 SDK 호출 및 결과 반환을 검증합니다.
3. **대규모 확장:** GPU 학습 클러스터와 연동하고 웜 풀을 수백 개 단위로 확장해 실제 RL 학습 루프를 가동합니다.
