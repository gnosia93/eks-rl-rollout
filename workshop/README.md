# Workshop: EKS 위 OpenSandbox 런타임별 Post-training RL 파이프라인 성능·병목 측정

이 워크샵은 **하나의 EKS 클러스터에 GPU(트레이너)와 CPU/베어메탈(샌드박스) 노드를 함께 구성**하고,
OpenSandbox의 여러 샌드박스 런타임(runc · runc + 사용자 네임스페이스 · gVisor · Kata-QEMU / Firecracker / Cloud Hypervisor · EC2 Nitro Sandbox)에서
**GRPO 강화학습 루프를 직접 돌려 구간별 병목(T1 ~ T6)을 측정**하는 실습입니다.

```
┌─────────────────────────── EKS: rl-sandbox (ap-northeast-2a, Same-AZ) ───────────────────────────┐
│                                                                                                    │
│  [gpu] g6e.2xlarge (L40S)          [system] m7i.xlarge x3            [sandbox-cpu] c7i.4xlarge     │
│  ┌──────────────────────┐          ┌──────────────────────────┐      ┌──────────────────────────┐ │
│  │ driver pod           │  REST    │ opensandbox-<profile>    │      │ runc-vm/userns/gvisor-vm  │ │
│  │  - Qwen2.5-Coder-0.5B├─────────►│ server x9 (프로파일별)     │      └──────────────────────────┘ │
│  │  - GRPO 루프 (T1,T6)  │          │ controller (Pool/Batch)  │      [sandbox-metal] c7i.metal-24xl│
│  │  - 벤치마크 드라이버    │  execd   └──────────────────────────┘      ┌──────────────────────────┐ │
│  │                      ├──────────────────────────────────────────► │ runc/gvisor-metal,        │ │
│  └──────────────────────┘   (Pod IP 직접 통신: T3)                     │ kata-qemu/fc/clh MicroVM  │ │
│                                                                       └──────────────────────────┘ │
└────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

## 진행 순서

| 단계 | 문서 | 스크립트 | 소요 시간 |
| :--- | :--- | :--- | ---: |
| 0 | [사전 준비](00-prerequisites.md) | - | 10분 |
| 1 | [EKS 클러스터 생성](01-cluster.md) | `src/01-create-cluster.sh` | 25분 |
| 2 | [샌드박스 런타임 설치](02-runtimes.md) | `src/02-install-runtimes.sh` | 15분 |
| 3 | [OpenSandbox 설치](03-opensandbox.md) | `src/03-install-opensandbox.sh` | 15분 |
| 4 | [런타임 마이크로 벤치마크](04-sandbox-bench.md) | `src/04-run-bench.sh` | 40분 |
| 5 | [RL(GRPO) 파이프라인 구간별 측정](05-rl-pipeline.md) | `src/05-run-rl.sh` | 40분 |
| 6 | [결과 분석 및 병목 튜닝](06-analysis.md) | `src/06-report.sh` | 20분 |
| 7 | (선택) [EC2 세대별 헤드리스 엔진 벤치](07-engine-generations.md) | `src/07-run-engine-bench.sh` | 30분 |
| 8 | (선택) [GPU 샌드박스 (runc vs gVisor nvproxy)](08-gpu-sandbox.md) | `src/08-run-gpu-sandbox.sh` | 20분 |
| 9 | (선택) [SOCI 사용/미사용 이미지 기동 비교](09-soci.md) | `src/09-run-soci-bench.sh` | 10분 |
| 99 | [정리(클러스터 삭제)](99-cleanup.md) | `src/99-cleanup.sh` | 15분 |

> 비용 참고 (서울 리전 온디맨드, 대략): g6e.2xlarge ≈ $2.2/h, c7i.metal-24xl ≈ $4.8/h, c7i.4xlarge ≈ $0.8/h,
> m7i.xlarge×3 ≈ $0.8/h, Nitro 노드(c7i.4xlarge, 웜 풀이 있을 때만 1 ~ 4대) ≈ $0.8/h/대, EKS 컨트롤 플레인 $0.10/h, NAT GW 별도.
> **전체 약 $9 ~ 12/h** — 실습 후 반드시 99단계로 삭제하세요.

측정 결과 요약은 저장소 루트의 [benchmark-results.md](../benchmark-results.md)에 있습니다.
