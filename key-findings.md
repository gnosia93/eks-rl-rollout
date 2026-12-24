# 핵심 결과 — EKS 위 RL 롤아웃 샌드박스 실측에서 얻은 결론

이 저장소에서 측정한 결과 중 **설계 판단에 바로 쓸 수 있는 결론**만 모았습니다. 결론마다 근거가 된 수치와 상세 문서를 붙였습니다.
전체 표는 [benchmark-results.md](benchmark-results.md), 런타임 설명은 [sandbox-runtimes.md](sandbox-runtimes.md) 에 있습니다.

> **공통 측정 환경**
> - EKS 1.36, ap-northeast-2a 단일 AZ, OpenSandbox 1.3.1
> - 트레이너: g6e.2xlarge (NVIDIA L40S 48GB, AMD EPYC 7R13 8 vCPU) · 모델 Qwen2.5-Coder-0.5B-Instruct · MBPP 코드 RL (스텝당 롤아웃 64개, 실행 타임아웃 10초)
> - 샌드박스 VM 노드: c7i.4xlarge (Intel Xeon Platinum 8488C Sapphire Rapids, 16 vCPU / 32GiB)
> - 샌드박스 베어메탈 노드: c7i.metal-24xl (같은 8488C, 96 vCPU / 192GiB)
> - Nitro: c7i.4xlarge × 4 (Auto Mode, Bottlerocket)
> - 루트 디스크 gp3 3000 IOPS / 125MB/s · AL2023 커널 6.18.65 · containerd 2.3.7
> - 런타임: runc, gVisor release-20261223.0, Kata 4.5.0, EC2 Nitro Sandbox
> - 벤치 3회 중앙값, RL 은 첫 스텝(워밍업) 제외 중앙값

---

## 한 줄 요약

**런타임을 바꾸는 것보다 할당 방식(세션 재사용)·스토리지 경로(tmpfs)·파이프라인(비동기화)을 고치는 쪽이 훨씬 컸습니다.** 런타임은 격리 요구사항으로 고르고, 성능은 이 세 가지로 맞추세요.

| 순위 | 조치 | 효과 (실측) | 비용 |
| :--- | :--- | :--- | :--- |
| 1 | **세션 재사용** (롤아웃마다 claim/kill 하지 않음) | 스텝 37 ~ 40초 → 11 ~ 16초, GPU 유휴 73% → 최저 6% | 코드 변경만 |
| 2 | **샌드박스 `/tmp` 를 메모리(tmpfs)로** | 동시 64개 스텝 68 ~ 78초 → 3.1 ~ 5.1초 (-93 ~ 95%) | 샌드박스 메모리 사용 증가 |
| 3 | **큐 기반 비동기 롤아웃** (staleness 1) | GPU 가동률 57 ~ 69% → 77 ~ 95%, 처리량 +20 ~ 38% | 정책이 1스텝 늦은 데이터로 학습 |
| — | 런타임 교체 | 실행 시간 차이 0 ~ 50% (Kata-QEMU/CLH 가 가장 무거움) | 격리 수준과 맞바꿈 |

---

## 1. 할당 — 웜 풀만으로는 부족하고, 세션 재사용이 답

| 지표 | 값 |
| :--- | :--- |
| 웜 풀 claim c=1 p50 (런타임 무관) | 0.26 ~ 0.42초 |
| 콜드 생성 c=1 p50 | runc 1.2 ~ 1.5초 · gVisor 1.4 ~ 2.3초 · Kata-FC 3.2초 · Kata-QEMU/CLH 4.6초 · Nitro 6.9초 |
| 롤아웃마다 claim/kill 할 때 RL T2 p99 | **18 ~ 26초** (풀 72개가 재충전을 못 따라가 고갈) |
| 그때 GPU 유휴 | **66 ~ 87%** |
| 세션 재사용 후 | T2 = 0, 스텝 -36 ~ -80%, GPU 유휴 6 ~ 53% |

- 웜 풀은 "한두 개를 빨리 받는" 데는 충분합니다. 하지만 **스텝마다 64개를 받고 버리면** 풀 재충전(26 ~ 48초)이 따라가지 못해, 런타임과 관계없이 할당이 병목이 됩니다.
- 처방은 풀을 키우는 것이 아니라 **처음 K개만 잡아 두고 작업 파일만 지우며 재사용**하는 것입니다. 비동기화보다 먼저 해야 합니다. 재사용을 하지 않으면 필요한 동시 샌드박스가 14 ~ 37개, 재사용하면 2 ~ 5개입니다.
- 근거: [benchmark-results.md §4](benchmark-results.md#4-병목-2--rl-샌드박스-할당웜-풀-고갈--세션-재사용-전후)

## 2. 디스크 — 런타임보다 스토리지 경로가 결정한다

| 지표 | 기본 (`/tmp` = 컨테이너 rootfs) | tmpfs |
| :--- | ---: | ---: |
| 128MB 쓰기, 동시 64개 p50 (runc-metal) | 63,156ms | 266ms |
| 동시 64개 스텝 (runc / userns / Kata-QEMU / Kata-CLH) | 68 ~ 78초 | 3.1 ~ 5.1초 |
| 같은 조건 gVisor / Kata-FC | 3.4초 / 3.4초 (원래 빠름) | — |

- runc·userns·Kata-QEMU·Kata-CLH 는 샌드박스 쓰기가 **노드 루트 EBS(gp3 125MB/s) 하나로 모입니다.** 128MB × 16개 = 2GB 를 125MB/s 로 쓰면 약 16초로, 측정값과 맞습니다. 베어메탈은 코어가 6배여도 루트 디스크가 같아서 똑같이 막혔습니다.
- gVisor(메모리 overlay)와 Kata-FC(devmapper 블록 디바이스)는 처음부터 이 경로를 쓰지 않아 빨랐습니다. **"gVisor·Firecracker 가 빠르다"는 결과의 상당 부분은 런타임이 아니라 스토리지 경로 차이**입니다.
- 근거: [benchmark-results.md §3](benchmark-results.md#3-병목-1--동시-실행-시-디스크-io-포화--tmpfs-전후)

## 3. VM vs 베어메탈 — 같은 CPU 세대면 실행 속도는 같다

| 지표 (runc, runc-metal 대비) | baseline | tmpfs |
| :--- | ---: | ---: |
| CPU 연산 (c7i.4xlarge VM) | ×0.99 | ×0.94 |
| Syscall 집약 (VM) | ×1.42 | **×0.99** |
| RL 보상 검증 (VM) | ×1.03 | ×0.99 |

- baseline 에서 VM 의 syscall 이 느렸던 것은 하이퍼바이저가 아니라 **루트 EBS overlay 경로** 때문이었습니다(tmpfs 에서 사라짐).
- 처음 베어메탈을 c5.metal(Cascade Lake)로 쟀을 때 "VM 이 ×0.72 로 더 빠르다"는 값이 나왔는데, 이는 거의 전부 **CPU 세대 차이**였습니다. **베이스라인은 반드시 같은 CPU 세대로 맞춰야 합니다.**
- 베어메탈이 필요한 이유는 속도가 아니라 **Kata(KVM) 실행 가능 여부, 코어 수에 따른 동시성, 풀 재충전 속도**(28초 vs 47초)입니다.
- 근거: [benchmark-results.md §2, §9](benchmark-results.md#9-참고--cpu-세대-비교-c5metal--c7imetal-24xl)

## 4. 런타임별 실행 오버헤드

| 런타임 | CPU 연산 | Syscall | 웜 풀 64개 재충전 | 특이사항 |
| :--- | ---: | ---: | ---: | :--- |
| runc | ×1.00 | ×1.00 | 28 ~ 47초 | 기준 |
| runc + userns | ×0.95 | ≈×1.0 (tmpfs) | 40초 | **비용 사실상 0** |
| gVisor | ×0.96 ~ 1.02 | ×1.06 | 26 ~ 46초 | VM 에서는 롤아웃당 CPU 가 runc 의 약 6배 (베어메탈 ×1.2) |
| Kata-Firecracker | ×1.02 ~ 1.08 | ×0.89 | **117 ~ 166초** | 풀 고갈 시 생성 실패 112/256 |
| Kata-QEMU | ×1.26 ~ 1.53 | **×2.16** | 41초 | 가장 무거움 |
| Kata-Cloud Hypervisor | ×1.26 ~ 1.48 | **×2.29** | 32초 | QEMU 와 거의 같음, devmapper 불필요 |
| EC2 Nitro Sandbox | ×1.14 ~ 1.17 | ×1.02 | 34초 | 1 vCPU 요청 → 2 vCPU (코어 단위) |

> 측정 환경: Kata·runc-metal·gVisor-metal = c7i.metal-24xl, runc-vm·userns·gVisor-vm = c7i.4xlarge, Nitro = c7i.4xlarge (Auto Mode). 범위는 baseline ~ tmpfs 조건.

- **Kata 에서 VMM 을 바꿔도 Firecracker 만큼 빨라지지 않습니다.** Cloud Hypervisor 는 QEMU 와 같은 virtio-fs·게스트 커널을 써서 성능도 QEMU 와 같았습니다. Firecracker 가 빠른 이유는 VMM 이 가벼워서라기보다 **블록 디바이스 rootfs(devmapper)** 덕분입니다.
- **Kata-FC 는 "풀에 있으면 가장 빠르고, 바닥나면 가장 느린" 런타임입니다.** 풀이 고갈되면 새 VM 준비(devmapper 스냅샷)가 60초를 넘어 롤아웃 112/256 이 실패했습니다(c5.metal 에서도 104/256). 세션 재사용을 쓰면 실패가 0 이 됩니다.
- 실제 RL 보상 검증(짧은 Python 테스트)에서는 모든 런타임이 ×1.00 ~ 1.08 로 비슷했습니다. 런타임 차이는 syscall·CPU 집약 워크로드에서 커집니다.
- 근거: [benchmark-results.md §2](benchmark-results.md#2-런타임-벤치마크-상세-baseline), [sandbox-runtimes.md §3](sandbox-runtimes.md#3-kata-containers--파드마다-microvm)

## 5. 격리 선택 — runc + 사용자 네임스페이스는 공짜 기본값

| 상황 | 권장 |
| :--- | :--- |
| 단일 테넌트 사내 학습, 모델이 생성한 코드 채점 | **runc + `hostUsers: false`** + seccomp RuntimeDefault + egress 차단 + 읽기 전용 rootfs + 리소스 limit |
| 멀티 테넌트, 외부 사용자 코드, 네트워크·도구를 쓰는 에이전트 태스크 | gVisor (일반 인스턴스) |
| 규제·커널 0-day 대비로 VM 경계가 필요 | Nitro Sandbox (베어메탈 불필요) 또는 Kata (베어메탈) |

- userns 는 컨테이너 root 를 호스트의 비특권 UID 로 매핑합니다(실측 `0 3128950784 65536`). 탈출해도 호스트 root 가 아니고, **측정한 모든 지표에서 runc 와 같은 성능**이었습니다.
- 다만 **커널은 그대로 공유**하므로 커널 취약점은 막지 못합니다. 위협 모델이 커널 0-day 까지 포함하면 gVisor·VM 이 필요합니다.
- **reward hacking(채점기 조작, 테스트 수정)은 커널 격리와 무관합니다.** 롤아웃마다 깨끗한 환경을 쓰고 채점기를 샌드박스 밖에 두는 설계로 막아야 합니다.
- 근거: [sandbox-runtimes.md §1.1](sandbox-runtimes.md#11-runc--사용자-네임스페이스-hostusers-false)

## 6. 세션 재사용 + bubblewrap — 롤아웃 간 격리를 싸게 얹기

* K는 동시에 유지하고 재사용하는 샌드박스 개수(동시 실행 슬롯/세션 수)

| 지표 (runc-vm, 세션 재사용, K=64) | 격리 없음 | bubblewrap |
| :--- | ---: | ---: |
| 롤아웃 실행 p50 | 0.43초 | 0.94 ~ 0.99초 |
| GPU 가동률 | 64% | 58% |
| 오류 | 0 | 0 |

- 세션 재사용은 같은 샌드박스를 여러 롤아웃이 차례로 쓰므로, 롤아웃마다 bubblewrap 으로 새 `/tmp`·읽기 전용 rootfs·네트워크 차단을 씌웠습니다.
- 단독 실행 오버헤드는 2.5ms 였지만 **동시 64개에서는 롤아웃당 +0.5초**가 붙었습니다. 롤아웃마다 네트워크 네임스페이스를 만들고 지우는 비용으로 추정합니다(미확인). 그래도 claim/kill 방식(가동률 29%)보다 훨씬 낫습니다.
- 근거: [sandbox-runtimes.md §1.2](sandbox-runtimes.md#12-세션-재사용--bubblewrap-롤아웃별-프로세스-격리)

## 7. Straggler — 남은 GPU 유휴의 주범은 모델이 만든 무한 루프

- 세션 재사용 후 같은 설정인데도 GPU 유휴가 실행마다 **6% ~ 53%** 로 흔들렸습니다. 모델이 만든 코드 중 무한 루프가 있으면 그 롤아웃 하나가 10초 타임아웃까지 스텝 전체를 붙잡기 때문입니다.
- 무한 루프가 없는 스텝끼리 비교하면 런타임 간 보상 대기는 0.56 ~ 0.7초로 거의 같습니다. **이 편차를 런타임 차이로 읽으면 안 됩니다.**
- 처방: 타임아웃 단축, 조기 컷오프(상위 N% 완료 시 진행), 비동기화.
- 근거: [benchmark-results.md §4.3](benchmark-results.md#43-남은-병목--straggler-와-실행-간-편차)

## 8. 비동기화 — 샌드박스 CPU 는 생각보다 적게 든다

* K는 동시에 유지하고 재사용하는 샌드박스 개수(동시 실행 슬롯/세션 수)

| 파이프라인 (runc / c7i.metal-24xl, 세션 재사용) | K=64 | K=32 | K=16 | K=8 |
| :--- | ---: | ---: | ---: | ---: |
| 동기식 GPU 가동률 | 61 ~ 69% | 67% | 57% | 59% |
| 비동기 S=1 GPU 가동률 | 83% | **95%** | 80% | 77% |



### 핵심 요약

* GPU 유휴 시간 제거 (가동률 60%대 → 95%): 동기식에서는 느린 샘플(Straggler)의 채점이 끝날 때까지 GPU가 멈춰 기다렸습니다. 비동기(S=1)로 전환하면 이 채점 대기 시간이 다음 배치 생성(약 8.5초) 뒤로 겹쳐 숨으면서 GPU가 쉬지 않고 돌아갑니다. (c5.metal 환경에서도 60% → 96%로 동일한 효과를 확인했습니다.)
* 적은 샌드박스로도 충분한 효율: 동시 샌드박스 16 ~ 32개만 유지해도 비동기화의 성능 이득을 대부분 얻을 수 있으며, 단 8개(K=8)만으로도 가동률 77%를 달성했습니다.
* 극히 낮은 실제 CPU 점유율: MBPP 같은 일반 코드 채점은 샘플 1개당 실제 CPU 연산 시간이 0.05 ~ 0.1초에 불과합니다. 이 때문에 샌드박스가 실제로 쓰는 자원은 0.2 ~ 0.5 vCPU 수준으로, 베어메탈 노드 전체 용량에 비하면 무시할 만합니다.

### 워크로드별 샌드박스 용량 산정 기준

단, 게임 시뮬레이터나 대형 프로젝트 빌드처럼 샘플 1개당 수 초 이상의 무거운 CPU 연산이 필요한 작업이라면 처리량 증가에 비례해 샌드박스 CPU 자원을 늘려줘야 합니다.
• 필요 동시 샌드박스 수 (L): L = λ × W (초당 생성 롤아웃 수 λ × 샘플당 평균 실행 시간 W)
• 필요 총 vCPU 수: vCPU = λ × c (초당 생성 롤아웃 수 λ × 샘플당 순수 CPU 연산 시간 c)

### 근거 
[benchmark-results.md §5](benchmark-results.md#5-동기식-vs-큐-기반-비동기식--gpu-가동률과-cpu-필요량), [async-rollout-architecture.md](bottlenecks/async-rollout-architecture.md)

## 9. EC2 Nitro Sandbox — 베어메탈 없는 VM 격리, 대신 밀도·기본 스로틀 주의

| 항목 | 실측 |
| :--- | :--- |
| 콜드 생성 / 웜 claim | 6.9초 / 0.28초 |
| 노드당 샌드박스 수 | c7i.4xlarge 1대에 약 15개 (1 vCPU 요청 → 2 vCPU, 코어 단위 올림) |
| 기본 스로틀 | overlay 디스크 50MBps — 128MB 쓰기 1,102ms → 스로틀 해제 + tmpfs 267ms |
| 풀이 노드 용량 초과 시 | 초과분 Pending → `POD_READY_TIMEOUT` (풀 94개 요청 → 60개만 실행) |
| 실행 오버헤드 | CPU ×1.14, syscall ×1.02, 보상 검증 ×1.01 |

- `runtimeClassName: isolated-sandbox` 만으로 일반 인스턴스에서 VM 격리를 얻습니다. 관리형 노드 그룹은 커스텀 AMI 가 필요해 **Auto Mode NodePool** 이 현실적입니다. gVisor·Kata 는 반대로 Auto Mode 에 설치할 수 없어 관리형 노드 그룹에 둡니다.
- **Auto Mode 노드는 Bottlerocket 전용**입니다. AL2023 을 고를 수 없고 노드 설정(containerd·SOCI)도 바꿀 수 없습니다.
- 풀 크기는 노드 용량 이하로(이 저장소는 풀 52, K 48), 스로틀은 파드 어노테이션으로 해제합니다.
- GPU 는 지원하지 않습니다.
- 근거: [sandbox-runtimes.md §4, §9](sandbox-runtimes.md#4-ec2-nitro-sandbox--nitro-하이퍼바이저-위-경량-vm)

## 10. GPU 샌드박스 — gVisor nvproxy 는 연산 손실 없음, 기동만 느려짐

| 항목 (L40S) | runc | gVisor nvproxy |
| :--- | ---: | ---: |
| bf16 matmul / H2D·D2H | 210 TFLOPS / 13.5 GB/s | 같음 |
| LLM 토큰 생성 | 19.7 ms/tok | 20.1 ms/tok (+2.5%) |
| `import torch` + 첫 CUDA 초기화 | 1.37초 | 2.18초 (+0.8초) |

> 측정 환경: g6e.2xlarge (L40S, 드라이버 580.196.11), 3회 중앙값.

- 커널 실행·DMA 는 GPU 가 직접 하므로 gVisor 를 거치지 않습니다. **상주형 GPU 워커(리워드 모델, 생성 서버)는 gVisor 로 격리해도 손해가 거의 없습니다.**
- 설정 함정: runc shim 에 runsc 를 끼우면 종료 코드·stdout 이 사라져 파드가 Running 에 멈춥니다. **`io.containerd.runsc.v1` shim + `nvproxy`/`nvproxy-docker`** 로 등록해야 합니다.
- 근거: [benchmark-results.md §6](benchmark-results.md#6-gpu-샌드박스--runc-vs-gvisor-nvproxy), [workshop/08-gpu-sandbox.md](workshop/08-gpu-sandbox.md)

## 11. 이미지 기동(SOCI) — 디스크가 먼저, 병렬 pull 은 느린 디스크에서만

| 큰 이미지 (pytorch, 압축 3.4GB) pull | 125MB/s 디스크 | 1000MB/s 디스크 |
| :--- | ---: | ---: |
| 관리형 AL2023, SOCI 끔 | 59 ~ 62초 | 36 ~ 38초 |
| 관리형 AL2023, SOCI 병렬 pull (`FastImagePull`) | **50 ~ 53초 (-15%)** | 37초 (0%) |
| Auto Mode (Bottlerocket) | 56 ~ 59초 | 35 ~ 38초 |

> 측정 환경: c7i.4xlarge 조건별 1대, AL2023 1.36.8 / soci v0.16.1, Bottlerocket 2026.12.18. 작은(45MB)·중간(340MB) 이미지는 조건과 무관하게 2 ~ 5초.


### 실측 분석 및 실무 적용 포인트

* 디스크 처리량 상향이 가장 효과적(-40%). 디스크 성능을 125MB/s에서 1000MB/s로 높이자 큰 이미지 다운로드 및 압축 해제 시간이 약 40% 단축되었습니다.
* 병렬 풀은 느린 디스크에서만 유효. SOCI 병렬 풀은 느린 디스크(125MB/s)의 대역폭을 최대한 끌어써 15%의 단축 효과를 냈지만, 빠른 디스크(1000MB/s)에서는 레지스트리 다운로드 속도(약 92MB/s)가 병목이 되어 추가 효과가 없었습니다.
* 설정 방법 및 SOCI 인덱스 제약. 관리형 AL2023에서는 NodeConfig에 featureGates: FastImagePull: true 한 줄만 추가하면 병렬 풀이 활성화됩니다. 단, 일반 공개 이미지에는 SOCI 인덱스가 포함되어 있지 않아 이미지 전체를 받지 않고 바로 실행하는 지연 로딩(Lazy Loading)은 작동하지 않았습니다.
* RL 학습 성능에는 영향 없음. 웜 풀(Warm Pool)과 세션 재사용 환경에서는 매 스텝 이미지를 새로 받지 않으므로, 이미지 기동 속도는 새 노드가 추가되거나 웜 풀을 처음 채울 때만 영향을 미칩니다.


- 근거: [soci-benchmark.md](soci-benchmark.md)

## 12. 게임 엔진 롤아웃 워커 — 최신 세대가 1.6 ~ 2.8배

| 2xlarge, c5 대비 | 물리 (Godot / Bullet) | 게임 로직 (C#) | 빌드 8코어 |
| :--- | ---: | ---: | ---: |
| c8i (Granite Rapids) | ×1.60 / ×1.81 | ×1.66 ~ 2.14 | ×1.77 |
| c9g (Graviton 최신) | **×2.06 / ×2.20** | **×1.84 ~ 2.38** | **×2.83** |

- 헤드리스 엔진 틱은 CPU 세대 영향을 크게 받습니다. c9g 가 8개 항목 중 7개에서 최고였고, 인터프리터 단일 스레드(GDScript)만 c8i 가 근소하게 앞섰습니다.
- 근거: [benchmark-results.md §7](benchmark-results.md#7-ec2-세대별-헤드리스-게임-엔진-로직-성능)

---

## 운영 중 만난 함정 (재현할 때 주의)

| 증상 | 원인 | 조치 |
| :--- | :--- | :--- |
| kata-fc 파드 `content digest ... not found` | AL2023 기본 `discard_unpacked_layers=true` 가 원본 레이어를 지움. 새 노드에서는 합류 직후 설정이 다시 써져 true 로 돌아감 | `devmapper.yaml` DaemonSet 이 false 로 고정하고 30초마다 감시. 그사이 받은 이미지는 지우고 다시 받기 |
| 새 metal 노드에 Kata 가 없음 | kata-deploy 4.x 는 helm 실행 시점의 노드에만 설치 Job 을 보냄 | 노드 추가·교체 후 `helm upgrade kata-deploy` 재실행 |
| Nitro claim `POD_READY_TIMEOUT` | 풀 크기 > 노드 용량 | 풀 ≤ 노드 용량, 실패 시 claim 한 샌드박스 즉시 kill |
| gVisor GPU 파드가 Running 에서 멈춤 | runc shim + runsc 조합 | runsc 전용 shim 사용 |
| 벤치 결과가 세대 차이와 섞임 | VM 과 베어메탈의 CPU 세대가 다름 | 베이스라인 노드는 같은 세대로 (c7i.4xlarge ↔ c7i.metal-24xl) |
| 문서의 `56~59초` 가 `5659초` 로 보임 | GFM 은 한 줄의 `~` 두 개 사이를 취소선으로 렌더링 | 범위는 `56 ~ 59초` 처럼 띄어 쓰기 |

## 측정 한계

- 샌드박스 노드가 프로파일마다 1대(Nitro 4대)라 수백 ~ 수천 개 동시성(컨트롤 플레인 한계)은 측정 범위 밖입니다.
- GPU 가 L40S 1장이라 생성·업데이트 시간이 깁니다. B300 같은 대형 GPU 에서는 같은 샌드박스 시간이 **더 큰 GPU 유휴 비율**로 나타납니다.
- RL 은 5 ~ 6스텝이라 Straggler 에 따른 실행 간 편차가 큽니다(§7).
- VM 프로파일(runc-vm, gvisor-vm, nitro)은 베어메탈 교체 전 시기에 측정했습니다. 노드는 같은 c7i.4xlarge 입니다.
