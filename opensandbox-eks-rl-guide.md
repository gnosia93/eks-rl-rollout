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
- **스토리지·이미지:** 상태 유지를 위한 Amazon EBS CSI 드라이버 기반 PVC 연동 및 보안 강화를 위한 Amazon ECR 이미지 미러링 구성을 권장합니다.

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
| **CPU 밀도 및 스케줄링** | 가장 유연 (NUMA·CPU 피닝 직접 제어) | 노드 자원 한도 내 유연하게 스케줄링 | 노드 vCPU 최대 5배까지 제한 (Graviton 인스턴스 사용 시 SMT 손실 없이 100% 활용 유리) |
| **스냅샷 / Pause-Resume** | **지원** (초고속 복원 가능) | VMM에 따라 지원 | **미지원** (스냅샷, 일시정지/재개, 메모리 벌루닝 불가) |

---

## 4. 게임사(크래프톤) Post-training 강화학습(RL) 활용 및 웜 풀(Warm Pool)

### 4.1 Post-training RL(RLVR / Agentic RL)에서의 역할
최근 LLM Post-training은 실행 기반 검증 보상(RLVR)과 멀티턴 에이전트 RL(GRPO, PPO 등)을 중심으로 발전하고 있으며, OpenSandbox는 모델이 생성한 행동을 **수만 번 병렬 실행해 보상(Reward)을 산출하는 대규모 롤아웃(Rollout) 실행기** 역할을 수행합니다.

1. **게임 환경·시뮬레이터 기반 RL 롤아웃:** 경량 헤드리스(Headless) 게임 클라이언트나 게임 로직 시뮬레이터를 샌드박스 이미지로 패키징해 수백~수천 개 동시 실행하고, 리워드 해킹(메모리·패킷 변조)을 커널 격리 및 Egress 통제로 차단합니다.
2. **게임 엔진·스크립트 코딩 에이전트 학습:** 언리얼 엔진(C++), Unity(C#), Lua 스크립트, 셰이더 코드 생성·수정 모델의 컴파일 및 유닛/씬 테스트 검증 환경으로 활용합니다.
3. **QA 및 밸런스 테스트 에이전트 학습:** 스테이지 클리어·버그 재현 에이전트 학습 시 에피소드마다 깨끗하게 초기화된 환경을 고속으로 생성하고 폐기합니다.

### 4.2 웜 풀(Warm Pool)의 개념과 필요성
**웜 풀(Warm Pool)**은 샌드박스 요청이 들어오기 전에 **미리 부팅과 환경 초기화를 완료해 유휴(Idle) 상태로 대기시켜 두는 예비 파드 집합**입니다.

- **콜드 스타트 제거:** 스케줄링 → 이미지 다운로드 → MicroVM 부팅 및 시뮬레이터 초기화 과정을 사전에 완료해 두므로, 요청 시 수십 밀리초(ms) 만에 즉시 샌드박스를 할당할 수 있습니다.
- **RL 학습 효율 극대화:** GPU 학습 노드가 롤아웃 환경 부팅을 기다리며 유휴 상태(GPU Bubble)에 빠지는 것을 방지합니다.
- **Nitro Sandboxes 제약 보완:** VM 스냅샷/Pause-Resume을 지원하지 않는 AWS Nitro Sandboxes 환경에서도, 완료된 파드를 폐기하고 웜 풀에서 즉시 새 파드를 할당·보충하는 패턴으로 빠른 학습 사이클을 유지할 수 있습니다.
- **트레이드오프:** 대기 중인 파드도 CPU·메모리를 점유하므로 유휴 비용이 발생하며, 학습 스케줄에 맞춘 풀 크기 조절(Karpenter 연동 등)이 중요합니다.
