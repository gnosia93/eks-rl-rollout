# 큐 기반 비동기 롤아웃 아키텍처: GPU를 얼마나 더 쓸 수 있고, CPU는 얼마나 더 필요한가

동기식 RL 루프에서는 GPU가 "생성 → **샌드박스 보상 대기** → 업데이트"를 순서대로 처리하므로, 보상 대기 시간 동안 GPU가 그대로 놉니다(GPU Bubble).
큐 기반 비동기 구조는 **GPU 작업(생성·업데이트)과 CPU 작업(샌드박스 실행·채점)을 큐로 분리해 겹쳐 실행**합니다.

> 실측 코드: [`src/rl/grpo_sandbox.py`](../src/rl/grpo_sandbox.py) (`--staleness`, `--max-inflight`), 실행: [`src/05-run-rl.sh`](../src/05-run-rl.sh)
> 실측 결과: [benchmark-results.md](../benchmark-results.md#4-동기식-vs-큐-기반-비동기식--gpu-가동률과-cpu-필요량)

---

## 1. 아키텍처

### 1.1 동기식 (현재 일반적인 구조)

```mermaid
sequenceDiagram
    participant G as GPU (정책 모델)
    participant S as CPU 샌드박스 ×64
    loop 매 스텝
        G->>G: T1 생성 (배치 k)
        G->>S: 64개 롤아웃 실행 요청
        Note over G: GPU 유휴 (Bubble)
        S-->>G: 보상 64개
        G->>G: T6 업데이트 (배치 k)
    end
```

```
GPU  : [T1 생성 k ][ ··········· 대기 ··········· ][T6 k][T1 생성 k+1][ ······ 대기 ······ ][T6 k+1]
CPU  :             [ 샌드박스 할당·실행·채점 k   ]                    [ 샌드박스 k+1        ]
```

### 1.2 큐 기반 비동기식 (staleness = 1)

```mermaid
flowchart LR
    subgraph GPU["GPU 노드 (g6e) — 트레이너 프로세스"]
        GEN["① 생성 루프<br/>배치 k, k+1, … 연속 생성"]
        UPD["④ 학습<br/>보상이 준비된 배치부터 업데이트<br/>(최대 S 스텝 지난 샘플)"]
    end
    Q1[["롤아웃 큐<br/>(code, prompt, logprob)"]]
    Q2[["보상 큐<br/>(reward, stats)"]]
    subgraph CPU["CPU 샌드박스 플릿 (OpenSandbox)"]
        W1["보상 워커<br/>동시 실행 상한 K"]
        SB1["sandbox"]; SB2["sandbox"]; SB3["sandbox …"]
    end
    GEN -- 논블로킹 enqueue --> Q1 --> W1
    W1 --> SB1 & SB2 & SB3
    W1 -- ③ 채점 결과 --> Q2 --> UPD
    UPD -. 가중치 갱신 .-> GEN
```

```
GPU  : [T1 k][T1 k+1][T6 k][T1 k+2][T6 k+1][T1 k+3][T6 k+2] …   ← 대기 없이 연속 가동
CPU  :       [ 샌드박스 k ][ 샌드박스 k+1 ][ 샌드박스 k+2 ] …    ← 항상 한 배치 이상 실행 중
```

| 항목 | 동기식 | 큐 비동기식 |
| :--- | :--- | :--- |
| GPU 대기 | 매 스텝 보상 대기 전체 | 보상 시간 > GPU 시간인 경우의 차이만큼만 |
| 스텝 시간 | T1 + T_reward + T6 | max(T1 + T6, T_reward) |
| 정책 신선도 | on-policy | 최대 S 스텝 지난 정책의 샘플 (off-policy, 보통 S=1~2) |
| 필요 조건 | — | 보상 처리량이 생성 처리량을 따라가야 함 → **CPU(샌드박스) 용량 증가** |

### 1.3 EKS 배치

```mermaid
flowchart TB
    subgraph EKS["EKS 클러스터 (단일 AZ)"]
        subgraph GN["GPU NodePool"]
            T["트레이너 Pod<br/>생성 + 학습"]
        end
        subgraph SYS["System NodePool"]
            OS["OpenSandbox server / controller"]
            RQ["(대규모 시) 큐: Redis Streams / SQS"]
        end
        subgraph CN["Sandbox NodePool (Karpenter / Auto Mode)"]
            P["웜 풀 Pool CR (bufferMin ≥ K)"]
            S1["sandbox × K"]
        end
    end
    T -- 롤아웃 enqueue --> RQ
    RQ -- 보상 워커가 pull --> S1
    T -- create/claim --> OS --> P --> S1
```

단일 트레이너 프로세스 안에서는 **스레드 + asyncio 큐**로 충분합니다(이 저장소의 구현). 롤아웃 워커를 여러 파드로 수평 확장할 때는 Redis Streams·SQS 같은 외부 큐로 분리합니다.

---

## 2. CPU가 얼마나 더 필요한가 — 산정식

비동기식에서 GPU를 놀리지 않으려면 **샌드박스 쪽 처리량이 GPU의 롤아웃 생성 속도를 따라가야** 합니다.

| 기호 | 의미 | 측정 위치 |
| :--- | :--- | :--- |
| λ | GPU가 만들어 내는 롤아웃 처리량 (rollout/s) = 배치 크기 ÷ (T1 + T6) | `rollouts_per_sec` |
| W | 롤아웃 1개가 샌드박스를 점유하는 시간 (할당 + 실행 + 정리) | `sandbox_sec_per_rollout` |
| c | 롤아웃 1개가 샌드박스 안에서 실제로 쓰는 CPU-초 | `cpu_sec_per_rollout` (getrusage) |

1. **필요 동시 샌드박스 수 (리틀의 법칙)**: `L = λ × W`
   - 웜 풀 크기(`bufferMin`)와 동시 실행 상한 K는 최소 L 이상이어야 합니다.
2. **필요 vCPU (실제 연산량)**: `vCPU_busy = λ × c`
3. **노드에 잡아야 하는 vCPU**: `vCPU_node = max(L × 샌드박스당 vCPU 할당, vCPU_busy ÷ 목표 가동률(0.7))`
   - 샌드박스당 할당: runc/gVisor/Kata는 파드 requests, **Nitro Sandbox는 requests를 물리 코어 단위로 올림**(Intel SMT 인스턴스에서 1 vCPU 요청 → 2 vCPU)
4. **K 스윕으로 실측 검증**: K를 줄여 가며 GPU 가동률이 꺾이는 지점 K* 가 실제 필요 동시 샌드박스 수입니다.

> 주의: W에는 웜 풀 claim·kill 시간이 포함됩니다. 할당이 느린 구성(웜 풀 고갈)에서는 W가 커져 L이 급증합니다.
> 세션 재사용(`reuse`)으로 할당·정리를 없애면 W ≈ 실행 시간이 되어 필요 샌드박스 수가 크게 줄어듭니다.

---

## 3. 실측 결과 요약

[benchmark-results.md](../benchmark-results.md#4-동기식-vs-큐-기반-비동기식--gpu-가동률과-cpu-필요량) 의 표를 참고하세요.
