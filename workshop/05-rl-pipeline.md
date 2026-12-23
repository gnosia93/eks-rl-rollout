# 5. RL(GRPO) 파이프라인 구간별 측정

실제 RL 학습 루프를 돌리며 스텝을 T1 ~ T6 로 나눠 잽니다.

- 모델: Qwen2.5-Coder-0.5B-Instruct (드라이버 파드가 처음 실행 시 내려받음, 약 1GB)
- 데이터: MBPP(sanitized) — 문제 8개 × 응답 8개 = 스텝당 롤아웃 64개
- 보상: 샌드박스 안에서 생성 코드 + assert 테스트 실행, 통과 1 / 실패 0 (실행 타임아웃 10초)

```bash
cd src
./05-run-rl.sh runc-vm gvisor-vm nitro                    # 롤아웃마다 웜 풀 claim (baseline)
MODES=reuse TAG=tuned-reuse ./05-run-rl.sh runc-vm         # 세션 재사용 (튜닝)
MODES=reuse PIPELINES="0 1" KS="64 32 16 8" TAG=async ./05-run-rl.sh runc-metal   # 동기 vs 비동기, K 스윕
MODES=reuse JAIL=bwrap TAG=tuned-reuse-bwrap STEPS=5 ./05-run-rl.sh runc-vm   # 세션 재사용 + 롤아웃별 bubblewrap
```

| 환경변수 | 기본값 | 의미 |
| :--- | :--- | :--- |
| `MODES` | `warm` | `cold`(매번 생성) / `warm`(매번 웜 풀 claim 후 kill) / `reuse`(K 개를 잡아 두고 재사용) |
| `PIPELINES` | `0` | staleness 목록. 0 = 동기식, 1 = 큐 기반 비동기식 |
| `KS` | `64` (nitro 48) | 동시 실행 샌드박스 상한 목록 |
| `STEPS` | `6` | 학습 스텝 (첫 스텝은 워밍업으로 집계 제외) |
| `TAG` | `baseline` | 결과 라벨 |
| `JAIL` | `none` | `bwrap` = 세션 재사용 위에서 롤아웃마다 bubblewrap(새 /tmp, 읽기 전용 rootfs, 네트워크 차단). 샌드박스에 bubblewrap 이 없으면 apt 로 설치 |

## 구간 정의

| 구간 | 내용 | 자원 |
| :--- | :--- | :--- |
| T1 생성 | 64개 코드 생성 | GPU |
| T2 할당 | `Sandbox.create` (웜 풀 claim / 콜드 생성) | 컨트롤 플레인 + 샌드박스 노드 |
| T3+T4 실행 | 코드 전송 + 실행 + 결과 수신 | 샌드박스 |
| T5 정리 | kill (재사용 모드는 작업 파일 삭제) | 샌드박스 |
| T6 업데이트 | GRPO 업데이트 | GPU |
| gpu_wait | GPU 가 보상을 기다린 시간 | — |

## 출력 예

```
[runc-vm/warm/sync/K=64] step=1 T1=8.4s reward=26.92s gpu_wait=26.92s T6=1.6s r=0.30 cpu/rollout=0.172s err=0
[runc-vm/reuse/sync/K=64] step=1 T1=8.8s reward=0.69s gpu_wait=0.69s T6=1.6s r=0.28 cpu/rollout=0.080s err=0
SUMMARY {"type": "summary", "gpu_util": 0.96, "rollouts_per_sec": 5.94, ...}
```

`reward` 가 `T1 + T6` 보다 훨씬 길면 GPU 가 놀고 있다는 뜻입니다.

## 실측 요약
- 웜 claim: GPU 유휴 66 ~ 87% — 풀 고갈로 T2 p99 18 ~ 67초
- 세션 재사용: GPU 유휴 6 ~ 53% — 남은 것은 Straggler(10초 타임아웃)
- 비동기(S=1): GPU 가동률 60% → 96%, 처리량 +52%

상세: [benchmark-results.md §4 ~ 5](../benchmark-results.md#4-병목-2--rl-샌드박스-할당웜-풀-고갈--세션-재사용-전후)

## 트러블슈팅
| 증상 | 원인 / 조치 |
| :--- | :--- |
| reuse 시작 시 `POD_READY_TIMEOUT` | K 개를 한꺼번에 claim 하는데 풀이 덜 찼음 → 스크립트가 `available ≥ K` 까지 기다림 (반영됨). nitro 는 노드 용량( ~ 60) 때문에 K=48 |
| 실행이 죽은 뒤 다음 실행이 claim 못함 | 이전 실행이 잡은 샌드박스가 남음 → 실패 시 반납하도록 수정됨. 남아 있으면 4단계 트러블슈팅 참고 |
| `ModuleNotFoundError: sandbox_bench` | ConfigMap 마운트 경로 문제 → `sys.path` 에 스크립트 디렉터리 추가 (반영됨) |
| 드라이버 OOM / CUDA OOM | `--max-new-tokens`(320) 또는 `--group-size`(8) 축소 |
