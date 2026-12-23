# Post-Training RL 샌드박스 병목 구간 측정을 위한 프로파일링·메트릭 지표 가이드

B300 GPU 유휴 시간(Bubble)의 정확한 원인을 찾기 위해 **RL 학습 스텝을 6개 세부 구간(Phase)으로 분해하여 타임스탬프를 찍고, 각 구간별 핵심 메트릭과 임계치(Threshold)로 병목을 판별**하는 실무 프로파일링 가이드입니다.

---

## 1. End-to-End RL 스텝 구간별 타임스탬프 분해 (Step Breakdown)

RL 트레이너(Python)와 OpenSandbox SDK 호출부에 아래 6개 구간의 소요 시간(`T1` ~ `T6`)을 로깅하여 전체 스텝 시간(`T_total`) 중 어느 구간이 가장 큰 비중을 차지하는지 먼저 분리합니다.

```text
[T_total: 전체 1 RL Step 시간]
 ├── T1. GPU Action/Token Generation   : 정책 모델이 액션·코드 배치(예: 1,024개)를 추론하는 시간
 ├── T2. Sandbox Claim / Allocation    : SDK create() 호출 후 웜 풀에서 파드를 할당받는 시간
 ├── T3. Network Request & Gateway     : 실행 페이로드가 인그레스/네트워크를 통과해 샌드박스에 도달하는 시간
 ├── T4. Sandbox Execution (CPU/Disk)  : MicroVM 내부에서 시뮬레이터·빌드·테스트가 실제 돌아가는 순수 연산 시간
 ├── T5. Response Return & K8s Cleanup : 결과 페이로드 수신 + 파드 종료(kill)/초기화(reset) 완료 시간
 └── T6. GPU Gradient Update (Learner) : 수집된 보상으로 모델 가중치를 업데이트하는 시간
```

### 구간별 1차 병목 판별 기준
* **`T1` 또는 `T6` 비중이 70% 이상:** 샌드박스 인프라 문제가 아니라 **GPU 추론 길이 편차(CoT Tail) 또는 학습 파이프라인 병목**입니다.
* **`T2`가 500ms 이상 튐:** **웜 풀(Warm Pool) 고갈(Cold Start)** 또는 **K8s API 서버(`kube-apiserver`) 지연**입니다.
* **`T3 + T5` 합산이 전체 롤아웃의 30% 이상:** **네트워크·인그레스 게이트웨이·직렬화 병목**입니다.
* **`T4`의 평균(P50)이 큼:** **CPU 코어 부족, 중첩 가상화(Nested Virtualization), 또는 디스크/맵 로딩 병목**입니다.
* **`T4`의 평균(P50)은 짧은데 P99(최대치)만 수십 배 큼:** **Tail Latency(Straggler / 무한 루프) 병목**입니다.

---

## 2. 영역별 핵심 모니터링 메트릭 및 판별 임계치

### ① GPU 가동률 및 파이프라인 메트릭 (NVIDIA DCGM / PyTorch Profiler)
| 메트릭명 | 측정 대상 | 정상 기준 | 병목 의심 임계치 및 원인 |
| :--- | :--- | :--- | :--- |
| **`DCGM_FI_PROF_GR_ENGINE_ACTIVE`** | B300 GPU 텐서/연산 코어 활성 비율 | **> 80%** | **< 50%:** CPU 롤아웃 대기(GPU Bubble)로 GPU가 유휴 상태 |
| **`rollout_straggler_ratio` (`P99 / P50`)** | 배치 내 가장 느린 샘플과 중앙값의 시간 비율 | **< 1.5x** | **> 3.0x:** 소수의 느린 에피소드(Straggler)가 전체 배치를 블로킹 중 |
| **`vllm_generation_tail_latency`** | 배치 내 최장 토큰 생성 시간 | 일정함 | 긴 CoT 샘플 일부가 GPU 추론 완료를 지연시킴 |

### ② 샌드박스 생명주기 및 웜 풀 메트릭 (OpenSandbox / Kubernetes)
| 메트릭명 | 측정 대상 | 정상 기준 | 병목 의심 임계치 및 원인 |
| :--- | :--- | :--- | :--- |
| **`opensandbox_pool_available_replicas`** | 즉시 할당 가능한 유휴 웜 풀 파드 수 | **항상 > 배치 크기 × 1.2** | **0에 근접:** 웜 풀 크기 부족으로 콜드 스타트(신규 VM 부팅) 발생 중 |
| **`sandbox_claim_latency_ms` (`T2`)** | 요청 후 샌드박스 바인딩까지 걸린 시간 | **< 50ms** | **> 500ms:** 웜 풀 고갈 또는 `kube-apiserver` 처리 지연 |
| **`apiserver_request_duration_seconds`** | EKS API 서버의 Pod 생성/삭제 응답 시간 | **< 100ms** | **> 1s:** 매 스텝 대량 `create/kill`로 컨트롤 플레인 과부하 (세션 `reset()` 필요) |

### ③ CPU 노드 및 MicroVM 연산 메트릭 (Prometheus Node Exporter / cAdvisor)
| 메트릭명 | 측정 대상 | 정상 기준 | 병목 의심 임계치 및 원인 |
| :--- | :--- | :--- | :--- |
| **`node_cpu_seconds_total` (System / IRQ 비중)** | 커널·가상화 인터럽트 CPU 점유율 | **< 10%** | **> 25%:** 중첩 가상화 오버헤드 또는 과도한 네트워크 패킷 인터럽트 |
| **`node_load1 / vCPU_count`** | 노드 코어당 실행 대기 큐 길이 | **< 0.8** | **> 1.2:** 노드 내 샌드박스 과밀 집적(Bin-packing)으로 CPU 경합 발생 |
| **`container_fs_reads_bytes_total` / IOPS** | 샌드박스 내부 디스크 읽기 지연 | 일정함 | 노드 스케일아웃 직후 급증 시 대용량 게임 에셋/이미지 I/O 병목 |

### ④ 네트워크 및 게이트웨이 메트릭 (Ingress Gateway / Linux `netstat`)
| 메트릭명 | 측정 대상 | 정상 기준 | 병목 의심 임계치 및 원인 |
| :--- | :--- | :--- | :--- |
| **`ingress_gateway_upstream_latency_ms`** | 게이트웨이에서 샌드박스 전달 지연 | **< 10ms** | **> 100ms:** 게이트웨이 파드 CPU 포화 또는 스텝 버스트 큐잉 지연 |
| **`node_netstat_Tcp_RetransSegs`** | 초당 TCP 패킷 재전송 발생 건수 | **0에 가까움** | 급증 시 `somaxconn` 초과, 게이트웨이 버퍼 오버플로우, 또는 NIC 포화 |
| **`nitro_sandbox_network_throttled_packets`** | 샌드박스당 대역폭(100Mbps)/PPS(1,500) 제한 초과 | **0** | 발생 시 Nitro Sandboxes 기본 네트워크 쿼터 상향 필요 |

---

## 3. 실무 프로파일링 실행 절차 (3단계 진단법)

1. **1단계 — 타임스탬프 계측 (1일 소요):**
   * RL 트레이너 코드에 `T1`~`T6` 구간별 P50, P95, P99 로깅을 추가하고 10스텝만 돌려 가장 큰 비중을 차지하는 구간을 특정합니다.
2. **2단계 — 인프라·커널 병목 분리 (1일 소요):**
   * `T4`(실행 시간)가 길다면 **샌드박스 1개만 단독 실행했을 때의 시간**과 **1,000개 동시 실행했을 때의 시간**을 비교합니다.
   * 단독 실행도 느리면 **코드/시뮬레이터 자체 최적화 또는 단일 코어 클럭 상향**이 필요하고, 동시 실행 때만 느려지면 **중첩 가상화 제거(Nitro Sandbox), 노드 집적률 완화(75% 제한), 또는 네트워크/디스크 I/O 튜닝**이 정답입니다.
3. **3단계 — 튜닝 전후 비교 검증 (A/B 벤치마크):**
   * 한 번에 여러 설정을 바꾸지 말고, ① **95% Straggler 컷오프** → ② **세션 재사용(`reset()`)** → ③ **백엔드 런타임(Nitro Sandbox) 전환** 순으로 하나씩 적용하며 `DCGM_FI_PROF_GR_ENGINE_ACTIVE`(GPU 가동률) 상승폭을 측정합니다.
