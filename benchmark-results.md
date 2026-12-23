# 샌드박스 종류별 성능 측정 결과

하나의 EKS 클러스터(ap-northeast-2a)에서 7가지 샌드박스 구성을 같은 벤치마크와 같은 RL(GRPO) 루프로 측정한 결과입니다.
재현 방법은 [workshop/](workshop/README.md), 원시 데이터는 [`src/results/`](src/results/) (`bench.jsonl`, `rl.jsonl`, `engine.jsonl`), 표 생성은 [`src/analysis/report.py`](src/analysis/report.py) 입니다.

## 0. 측정 환경

| 항목 | 값 |
| :--- | :--- |
| 클러스터 | EKS 1.36, 단일 AZ(ap-northeast-2a), Auto Mode 활성화(Nitro 용) |
| 트레이너(GPU) | g6e.2xlarge (NVIDIA L40S 48GB) 1대 — 드라이버 파드가 생성(T1)·업데이트(T6)·벤치 드라이버 역할 |
| 샌드박스 노드 | c7i.4xlarge(VM) 1대 · c5.metal 1대 · Nitro: c7i.4xlarge × 4 (Auto Mode NodePool, cpu 한도 64) |
| OpenSandbox | 1.3.1 (프로파일마다 server 1개, 웜 풀 = Pool CR) |
| 런타임 | runc, gVisor `runsc` release-20261223.0, Kata 4.5.0 (QEMU / Firecracker + devmapper), EC2 Nitro Sandbox(`isolated-sandbox`) |
| 샌드박스 이미지·크기 | `python:3.12-slim`, requests 100m/256Mi (Nitro 1 vCPU/512Mi → 실제 VM 2 vCPU), limits 1 vCPU/1Gi |
| RL 모델·데이터 | Qwen2.5-Coder-0.5B-Instruct, MBPP(sanitized), 스텝당 문제 8 × 응답 8 = 롤아웃 64개, 실행 타임아웃 10초 |
| 반복 | 벤치 3회 반복 중앙값, RL 은 첫 스텝(워밍업) 제외 중앙값 |

| 프로파일 | 격리 방식 | 노드 |
| :--- | :--- | :--- |
| runc-vm | 컨테이너 (호스트 커널 공유) | c7i.4xlarge |
| gvisor-vm | 사용자 공간 커널 (syscall 가로채기) | c7i.4xlarge |
| runc-metal | 컨테이너 | c5.metal |
| gvisor-metal | 사용자 공간 커널 | c5.metal |
| kata-qemu | MicroVM (QEMU) | c5.metal |
| kata-fc | MicroVM (Firecracker, devmapper rootfs) | c5.metal |
| nitro | EC2 Nitro Sandbox 경량 VM (Nitro 하이퍼바이저) | c7i.4xlarge (Auto Mode) |

---

## 1. 한눈에 보기 — 샌드박스 종류별 요약

| 프로파일 | 콜드 생성 c=1 p50 | 웜 풀 claim c=1 p50 | CPU 연산 (runc-metal 대비) | Syscall 집약 (대비) | 디스크 쓰기 128MB c=1 | 동시 64개 스텝 (기본 → tmpfs 튜닝) | RL GPU 가동률 (웜 claim → 세션 재사용) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| runc-vm | 1.45s | 422ms | ×0.72 | ×1.19 | 1,903ms | 70.1s → **5.1s** | 29% → **64%** |
| gvisor-vm | 1.44s | 310ms | ×0.69 | ×0.88 | 297ms | 11.2s (튜닝 불필요) | 28% → 55% |
| runc-metal | 1.31s | 407ms | ×1.00 | ×1.00 | 2,543ms | 69.2s → **3.7s** | (측정 중) |
| gvisor-metal | 2.12s | 304ms | ×1.01 | ×0.99 | 334ms | 5.4s (튜닝 불필요) | (측정 중) |
| kata-qemu | 5.17s | 551ms | ×1.32 | **×2.21** | 2,663ms | 69.8s → **4.7s** | (측정 중) |
| kata-fc | 3.60s | **265ms** | ×1.04 | ×0.82 | 401ms | 4.1s → 3.9s | (측정 중) |
| nitro | 6.94s | 280ms | ×0.82 | ×0.85 | 1,102ms | 5.9s → 5.0s (c=48) | 26% → 57% |

> CPU 가 c5.metal(Cascade Lake) 보다 c7i(Sapphire Rapids) 가 빨라서 VM 프로파일의 CPU 배수가 1 보다 작습니다. 런타임 오버헤드는 **같은 노드끼리**(runc-metal ↔ gvisor-metal ↔ kata-*) 비교하세요.

**핵심 결론**

1. **할당(claim)**: 웜 풀을 쓰면 런타임에 관계없이 0.27~0.55초. 콜드 생성은 MicroVM 계열이 느림(Kata-QEMU 5.2초, Nitro 6.9초). 단, **풀이 동시 요청 수보다 작으면 고갈**되어 RL 에서 T2 p99 가 18~22초까지 늘었습니다 → [§4](#4-병목-2--rl-샌드박스-할당웜-풀-고갈--세션-재사용-전후).
2. **실행 오버헤드**: Kata-QEMU 만 뚜렷하게 느렸고(syscall ×2.21, CPU ×1.32), Kata-FC·gVisor·Nitro 는 runc 와 비슷했습니다(Python 보상 검증 기준 ×0.96~1.08).
3. **첫 번째 병목 — 디스크 I/O**: runc·Kata-QEMU 는 샌드박스 쓰기가 노드 루트 EBS 를 공유해 동시 16개부터 포화 → `/tmp` 를 메모리로 옮기자 동시 64개 스텝이 **70초 → 4~5초 (-93~95%)** → [§3](#3-병목-1--동시-실행-시-디스크-io-포화--tmpfs-전후).
4. **두 번째 병목 — RL 할당**: 롤아웃마다 claim/kill 하면 GPU 유휴가 66~73%. 세션 재사용으로 **runc 는 GPU 유휴 73% → 6%, 스텝 37.1초 → 11.5초(-69%)**.
5. **세 번째 병목 — Straggler**: 재사용 후 gVisor·Nitro 는 일부 스텝이 실행 타임아웃(10초)에 걸려 보상 대기 10~11초가 남았습니다(모델이 만든 무한 루프 코드). 런타임 문제가 아니라 **타임아웃·조기 컷오프·비동기화**의 영역입니다.

---

## 2. 런타임 벤치마크 상세 (baseline)

### 2.1 샌드박스 생성(할당) 지연 — T2 (ms)

| 런타임 / 노드 | 콜드 c=1 p50 | 콜드 c=16 p99 | 웜풀 c=1 p50 | 웜풀 c=16 p99 | 웜풀 c=64* p99 | 웜풀 64개* 재충전(s) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| runc / c7i.4xlarge(VM) | 1,447 | 19,733 | 422 | 768 | 2,763 | 46.96 |
| gVisor / c7i.4xlarge(VM) | 1,440 | 8,634 | 310 | 783 | 2,799 | 45.83 |
| runc / c5.metal | 1,311 | 15,770 | 407 | 1,109 | 2,820 | 29.69 |
| gVisor / c5.metal | 2,117 | 6,006 | 304 | 893 | 2,740 | 28.39 |
| Kata-QEMU MicroVM / c5.metal | 5,166 | 7,333 | 551 | 874 | 3,144 | 34.97 |
| Kata-Firecracker MicroVM / c5.metal | 3,595 | 17,720 | 265 | 385 | 1,769 | - |
| EC2 Nitro Sandbox / c7i.4xlarge(Auto Mode) | 6,936 | 8,354 | 280 | 1,181 | 2,285 | 33.66 |

\* nitro 는 노드 용량(4노드 × 약 15개) 때문에 48.

### 2.2 샌드박스 내부 실행 시간 — T3/T4/T5, 동시 1개, p50 (ms, 괄호는 runc-metal 대비)

| 런타임 / 노드 | 빈 명령 RTT | CPU 연산 | Syscall 집약 | 디스크 I/O 128MB | RL 보상 검증 | kill |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| runc / c7i.4xlarge(VM) | 209 | 504 (×0.72) | 411 (×1.19) | 1,903 (×0.75) | 243 (×0.98) | 52 |
| gVisor / c7i.4xlarge(VM) | 214 | 488 (×0.69) | 306 (×0.88) | 297 (×0.12) | 249 (×1.00) | 36 |
| runc / c5.metal | 210 | 704 (×1.00) | 346 (×1.00) | 2,543 (×1.00) | 248 (×1.00) | 47 |
| gVisor / c5.metal | 216 | 711 (×1.01) | 342 (×0.99) | 334 (×0.13) | 259 (×1.05) | 32 |
| Kata-QEMU MicroVM / c5.metal | 219 | 927 (×1.32) | 765 (×2.21) | 2,663 (×1.05) | 267 (×1.08) | 82 |
| Kata-Firecracker MicroVM / c5.metal | 218 | 733 (×1.04) | 284 (×0.82) | 401 (×0.16) | 251 (×1.01) | 23 |
| EC2 Nitro Sandbox / c7i.4xlarge(Auto Mode) | 246 | 580 (×0.82) | 296 (×0.85) | 1,102 (×0.43) | 238 (×0.96) | 18 |

- 워크로드: CPU 연산(순수 Python 루프), Syscall 집약(작은 파일 open/stat/close 반복), 디스크 I/O(`dd` 128MB + fsync), RL 보상 검증(MBPP 정답 코드 + 테스트 실행).
- 빈 명령 RTT ~210ms 는 SDK → execd HTTP 왕복 + 프로세스 실행 비용으로, 런타임과 무관하게 비슷합니다.
- gVisor 의 디스크 쓰기가 빠른 이유: rootfs overlay 를 기본으로 **메모리**에 둡니다(메모리 사용량 증가). Kata-FC 는 devmapper 블록 디바이스를 씁니다.

### 2.3 동시성 확장성 — 웜 풀, 동시 N개 롤아웃(벤치 1스텝) wall-clock

| 런타임 / 노드 | c=1 (s) | c=16 (s) | c=64* (s) | c=64* 보상검증 p50 (ms) | c=64* 보상검증 p99 (ms) | c=64* 실패 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| runc / c7i.4xlarge(VM) | 3.82 | 19.93 | **70.13** | 233 | 285 | 0/192 |
| gVisor / c7i.4xlarge(VM) | 1.89 | 2.87 | 11.22 | 413 | 764 | 0/192 |
| runc / c5.metal | 4.96 | 20.22 | **69.22** | 248 | 257 | 0/192 |
| gVisor / c5.metal | 2.19 | 3.09 | 5.41 | 270 | 303 | 0/192 |
| Kata-QEMU MicroVM / c5.metal | 5.63 | 20.58 | **69.75** | 270 | 319 | 0/192 |
| Kata-Firecracker MicroVM / c5.metal | 2.18 | 2.48 | 4.12 | 258 | 295 | 0/64 |
| EC2 Nitro Sandbox / c7i.4xlarge(Auto Mode) | 2.84 | 4.69 | 5.87 | 250 | 307 | 0/144 |

---

## 3. 병목 1 — 동시 실행 시 디스크 I/O 포화 → tmpfs (전/후)

**진단**: runc-vm 동시 16개 스텝 20초 중 디스크 쓰기(`t_exec_io`)가 16~17초. runc 와 Kata-QEMU(virtio-fs 로 호스트 디렉터리 공유)는 샌드박스 쓰기가 **노드 루트 EBS(gp3 기본 125MB/s)** 로 모입니다. 128MB × 16개 = 2GB → 125MB/s 로 약 16초, 측정과 일치합니다.
gVisor(메모리 overlay)·Kata-FC(devmapper)는 처음부터 빨랐고, Nitro 는 샌드박스당 overlay 디스크 50MBps 스로틀이 걸려 있었습니다.

**조치** (`SCRATCH=tmpfs ./infra/opensandbox/render.sh`):
- 웜 풀 템플릿에 `/tmp` = `emptyDir: {medium: Memory, sizeLimit: 512Mi}` 마운트
- Nitro 는 추가로 스로틀 해제 어노테이션 (`sandbox.amazonaws.com/{ingress,egress}-bandwidth`, `…-packets-per-second`, `overlay-disk-bandwidth`, `overlay-disk-iops` = `"disabled"`)

| 런타임 / 노드 | 동시성 | 지표 | 기본 | tmpfs 튜닝 | 변화 |
| :--- | ---: | ---: | ---: | ---: | ---: |
| runc / c7i.4xlarge(VM) | 16 | 디스크 I/O 128MB p50 | 17,190ms | 257ms | -99% |
| runc / c7i.4xlarge(VM) | 16 | 스텝 wall-clock | 19.93s | 2.21s | **-89%** |
| runc / c7i.4xlarge(VM) | 64 | 디스크 I/O 128MB p50 | 54,346ms | 316ms | -99% |
| runc / c7i.4xlarge(VM) | 64 | 스텝 wall-clock | 70.13s | 5.10s | **-93%** |
| runc / c5.metal | 16 | 스텝 wall-clock | 20.22s | 2.30s | -89% |
| runc / c5.metal | 64 | 디스크 I/O 128MB p50 | 63,478ms | 275ms | -100% |
| runc / c5.metal | 64 | 스텝 wall-clock | 69.22s | 3.65s | **-95%** |
| Kata-QEMU / c5.metal | 16 | 스텝 wall-clock | 20.58s | 3.03s | -85% |
| Kata-QEMU / c5.metal | 64 | 디스크 I/O 128MB p50 | 62,981ms | 396ms | -99% |
| Kata-QEMU / c5.metal | 64 | 스텝 wall-clock | 69.75s | 4.73s | **-93%** |
| Kata-FC / c5.metal | 64 | 스텝 wall-clock | 4.12s | 3.93s | -4% (원래 병목 아님) |
| Nitro / c7i.4xlarge | 16 | 디스크 I/O 128MB p50 | 1,191ms | 267ms | -78% |
| Nitro / c7i.4xlarge | 16 | 스텝 wall-clock | 4.69s | 2.49s | -47% |
| Nitro / c7i.4xlarge | 48 | 스텝 wall-clock | 5.87s | 4.95s | -16% |

튜닝 후 runc·Kata-QEMU 는 웜 풀 claim 도 함께 빨라졌습니다(c=1 p50 400~550ms → 260~270ms, c=64 p99 2.8~3.1s → 1.5~1.7s). 원래 빠르던 Kata-FC 는 그대로(265 → 269ms)여서, 루트 디스크 포화가 실행뿐 아니라 컨테이너 기동·정리 경로까지 느리게 만들고 있었던 것으로 봅니다.

> 트레이드오프: tmpfs 는 샌드박스 메모리 한도(limits)에 포함됩니다. 큰 빌드 산출물·게임 에셋을 쓰는 워크로드라면 로컬 NVMe 인스턴스 스토어(`c7id`, `c8gd` 등) 를 쓰는 편이 맞습니다.

---

## 4. 병목 2 — RL 샌드박스 할당(웜 풀 고갈) → 세션 재사용 (전/후)

### 4.1 RL(GRPO) 스텝 구간 분해 — 롤아웃마다 웜 풀 claim/kill (baseline)

| 런타임 / 노드 | T1 생성(s) | 보상 대기(s) | T2 할당 p50 / p99 (ms) | T3+T4 실행 p50 / p99 (ms) | T5 정리 p50(ms) | T6 업데이트(s) | 스텝 합계(s) | GPU 유휴 | 판정 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| runc / c7i.4xlarge(VM) | 8.39 | 26.92 | 4,092 / 22,084 | 319 / 4,047 | 127 | 1.64 | 37.10 | 73% | 할당(T2) 병목 |
| gVisor / c7i.4xlarge(VM) | 8.51 | 23.62 | 5,848 / 22,617 | 494 / 4,220 | 106 | 1.64 | 33.88 | 70% | 할당(T2) 병목 |
| EC2 Nitro Sandbox | 8.68 | 19.78 | 5,448 / 17,912 | 560 / 2,221 | 33 | 1.63 | 29.78 | 66% | 할당(T2) 병목 |
| runc / gVisor / Kata (c5.metal) | (측정 중) | | | | | | | | |

**진단**: 스텝마다 64개를 claim 하고 kill 하면 풀(72개)이 재충전(28~47초)을 따라가지 못해 **고갈** → 일부 claim 이 콜드 생성이 되어 T2 p99 가 18~22초. GPU 는 스텝의 66~73% 를 놉니다.

### 4.2 조치: 세션 재사용 (`--sandbox-mode reuse`)

처음 K(=64, Nitro 48)개만 claim 해 두고 롤아웃마다 작업 파일만 지운 뒤 재사용합니다.

| 런타임 / 노드 | 지표 | 웜 claim (전) | 세션 재사용 (후) | 변화 |
| :--- | :--- | ---: | ---: | ---: |
| runc / c7i.4xlarge(VM) | 보상 대기 = GPU 유휴(s) | 26.92 | 0.69 | -97% |
| | T2 할당 p99 | 22,084ms | 0 | -100% |
| | 스텝 합계 | 37.10s | **11.48s** | **-69%** |
| | GPU 유휴 비율 | 73% | **6%** | |
| gVisor / c7i.4xlarge(VM) | 보상 대기(s) | 23.62 | 10.96 | -54% |
| | 스텝 합계 | 33.88s | 19.90s | -41% |
| | GPU 유휴 비율 | 70% | 53% | |
| EC2 Nitro Sandbox | 보상 대기(s) | 19.78 | 10.48 | -47% |
| | 스텝 합계 | 29.78s | 19.00s | -36% |
| | GPU 유휴 비율 | 66% | 51% | |
| c5.metal 프로파일 | | (측정 중) | | |

**남은 병목 (Straggler)**: 재사용 후 gVisor·Nitro 는 실행 p99 가 4~4.7초, 일부 스텝의 보상 대기가 실행 타임아웃(10초)에 붙었습니다. 모델이 생성한 코드 중 무한 루프·과도한 연산이 있는 스텝에서 그 1개가 스텝 전체를 붙잡는 현상입니다. 생성 결과가 샘플링마다 달라서 runc 실행에서는 이런 스텝이 거의 나오지 않았으므로, 런타임 간 차이로 해석하면 안 됩니다. → 타임아웃 단축·조기 컷오프·[비동기 롤아웃](bottlenecks/async-rollout-architecture.md)이 다음 처방입니다.

> Nitro 웜 claim(baseline) 은 K=64 로 돌려 워밍업 스텝에서 64건이 실패했습니다(노드 용량 ~60 < 64). 이후 스크립트는 Nitro 의 풀 52·K 48 로 제한합니다. 표의 값은 실패가 없던 step≥1 기준입니다.

---

## 5. 동기식 vs 큐 기반 비동기식 — GPU 가동률과 CPU 필요량

(측정 중 — runc-metal, 세션 재사용, staleness 0/1 × K = 64/32/16/8)

산정식과 아키텍처는 [async-rollout-architecture.md](bottlenecks/async-rollout-architecture.md) 참고. 지금까지의 동기식 측정에서 얻은 값:

| 프로파일 | 모드 | GPU 가동률 | 처리량(rollout/s) | 롤아웃당 샌드박스 점유 W | 롤아웃당 CPU c | 필요 동시 샌드박스 L=λW | 실사용 vCPU λ×c |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| runc-vm | 웜 claim | 29% | 1.88 | 9.79s | 0.106s | 18.4 | 0.20 |
| runc-vm | 재사용 | 64% | 3.97 | 0.70s | 0.080s | 2.8 | 0.32 |
| gvisor-vm | 웜 claim | 28% | 1.79 | 9.47s | 0.161s | 16.9 | 0.29 |
| gvisor-vm | 재사용 | 55% | 3.57 | 1.39s | 0.503s | 5.0 | 1.79 |
| nitro | 재사용 (K=48) | 57% | 3.61 | 0.57s | 0.105s | 2.1 | 0.38 |

- 할당이 빠르면(재사용) 롤아웃당 샌드박스 점유 시간 W 가 10초 → 0.6~1.4초로 줄어 **필요 동시 샌드박스 수가 1/4~1/7** 이 됩니다.
- 실제 CPU 사용량(λ×c)은 1~2 vCPU 수준으로 작습니다. 이 워크로드(MBPP 테스트)는 **CPU 연산이 아니라 할당·대기 시간이 샌드박스를 붙잡는 구조**라, 노드 vCPU 보다 웜 풀 크기·동시 실행 상한이 먼저 한계가 됩니다.
- gVisor 는 롤아웃당 CPU 가 runc 의 약 6배(0.50s vs 0.08s) — Sentry 가 syscall 을 처리하는 비용이 CPU 시간으로 잡힙니다.

---

## 6. GPU 샌드박스 — runc vs gVisor nvproxy

(측정 예정 — `src/08-run-gpu-sandbox.sh`. Nitro Sandbox 는 GPU 미지원)

---

## 7. EC2 세대별 헤드리스 게임 엔진 로직 성능

2xlarge(8 vCPU), 3회 중앙값, 괄호는 c5 대비 속도 배수(클수록 빠름). 상세: [workshop/07-engine-generations.md](workshop/07-engine-generations.md)

| 인스턴스 | Godot 물리 | GDScript 틱 | Bullet 물리 | C# 엔티티 | C# A* | C# GC | 빌드 1코어 | 빌드 8코어 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| c5 (Cascade Lake) | 7.25s (×1.00) | 0.230s (×1.00) | 10.44s (×1.00) | 0.180s (×1.00) | 0.821s (×1.00) | 0.285s (×1.00) | 28.5s (×1.00) | 48.5s (×1.00) |
| c6i (Ice Lake) | 5.81s (×1.25) | 0.164s (×1.40) | 7.52s (×1.39) | 0.123s (×1.47) | 0.670s (×1.23) | 0.202s (×1.41) | 23.4s (×1.22) | 38.8s (×1.25) |
| c7i (Sapphire Rapids) | 5.36s (×1.35) | 0.131s (×1.75) | 6.51s (×1.60) | 0.094s (×1.92) | 0.627s (×1.31) | 0.191s (×1.49) | 21.6s (×1.32) | 34.1s (×1.42) |
| c8i (Granite Rapids) | 4.55s (×1.60) | **0.114s (×2.03)** | 5.77s (×1.81) | 0.084s (×2.14) | 0.495s (×1.66) | 0.170s (×1.67) | 18.4s (×1.55) | 27.4s (×1.77) |
| c6g (Graviton2) | 9.08s (×0.80) | 0.327s (×0.70) | 12.24s (×0.85) | 0.264s (×0.68) | 0.887s (×0.93) | 0.330s (×0.86) | 40.5s (×0.70) | 42.4s (×1.14) |
| c7g (Graviton3) | 7.16s (×1.01) | 0.236s (×0.98) | 8.45s (×1.24) | 0.135s (×1.34) | 0.646s (×1.27) | 0.195s (×1.46) | 30.2s (×0.94) | 31.3s (×1.55) |
| c8g (Graviton4) | 5.46s (×1.33) | 0.189s (×1.22) | 7.33s (×1.42) | 0.108s (×1.67) | 0.578s (×1.42) | 0.165s (×1.73) | 24.2s (×1.18) | 24.4s (×1.99) |
| c9g (Graviton 최신) | **3.53s (×2.06)** | 0.144s (×1.60) | **4.74s (×2.20)** | **0.077s (×2.34)** | **0.446s (×1.84)** | **0.120s (×2.38)** | **16.5s (×1.73)** | **17.1s (×2.83)** |

c9g 가 8개 중 7개 항목에서 최고(GDScript 만 c8i). c6g 는 단일 코어 작업에서 c5 보다 느립니다.

---

## 7.5 이미지 기동 — SOCI 사용/미사용

큰 이미지(pytorch, 압축 3.4GB)의 pull 은 관리형(SOCI 미사용) 59~62초, Auto Mode(SOCI 동작) 56~59초로 거의 같았고, 디스크 처리량을 125 → 1000MB/s 로 올리자 35~38초(-40%)가 됐습니다. 병목은 압축 해제·디스크 쓰기입니다. RL 스텝(웜 풀 claim·세션 재사용)에는 이미지 pull 이 없어 영향이 없습니다. 상세: [soci-benchmark.md](soci-benchmark.md)

---

## 8. 측정 시 유의사항

- GPU 는 L40S 1장입니다. T1(생성)·T6(업데이트) 절대값은 B300 등 대형 GPU 에서 훨씬 짧아지고, 그만큼 **GPU 유휴 비율은 더 커집니다**(샌드박스 시간은 그대로).
- c7i(VM) 프로파일의 RL 측정 중 일부는 c5.metal 벤치마크와 동시에 실행되어 드라이버 파드(CPU)를 공유했습니다. 샌드박스 노드는 분리돼 있어 실행 시간 영향은 작지만, T1 에 수 % 의 노이즈가 있을 수 있습니다.
- 노드가 프로파일마다 1대(Nitro 4대)라 대규모(수백~수천 개) 동시성은 측정 범위 밖입니다. 스케일 시 컨트롤 플레인(`kube-apiserver`)·게이트웨이 병목은 [bottleneck-solutions.md](bottlenecks/bottleneck-solutions.md) 참고.
- Kata-FC 는 devmapper thin-pool(loop 파일)을 씁니다. 운영 환경에서는 전용 블록 디바이스를 권장합니다.
