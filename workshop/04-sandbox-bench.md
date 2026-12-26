# 4. 런타임 마이크로 벤치마크

샌드박스 런타임마다 **생성(할당) · 실행 · 정리** 시간을 같은 워크로드로 잽니다. RL 루프 없이 샌드박스만 측정하므로, 이후 RL 결과의 원인을 분리하는 기준선이 됩니다.

```bash
cd src
./04-run-bench.sh                  # 9개 프로파일 전체 (약 80분)
./04-run-bench.sh runc-vm kata-fc  # 일부만
```

## 무엇을 하나 (`bench/sandbox_bench.py`)

프로파일마다:

1. **콜드**: 풀 없이 이미지로 새로 생성 — 동시 1개, 16개 (`CONC_COLD`)
2. **웜**: 웜 풀(Pool CR: Custom Resource, 쿠버네티스 사용자 정의 리소스, 72개) 을 만들고 claim — 동시 1, 16, 64개 (`CONC_WARM`, nitro 는 1, 16, 48)
3. 각 샌드박스에서 순서대로 실행: 빈 명령(RTT) → CPU 연산 → syscall 집약 → 디스크 쓰기 128MB(fsync) → RL 보상 검증(MBPP 정답 + 테스트) → kill
4. 웜 풀 삭제 (다음 프로파일과 노드 자원 겹침 방지)

반복 3회(`REPEAT`), 결과는 드라이버 파드의 `/results/bench.jsonl` 에 쌓입니다.

| 환경변수 | 기본값 | 의미 |
| :--- | :--- | :--- |
| `CONC_COLD` | `1,16` | 콜드 동시성 |
| `CONC_WARM` | `1,16,64` (nitro `1,16,48`) | 웜 동시성 |
| `REPEAT` | `3` | 반복 |
| `TAG` | `baseline` | 결과 라벨 (튜닝 전/후 비교) |
| `SCRATCH=tmpfs` | — | `/tmp` 를 메모리(emptyDir)로 둔 풀 사용, nitro 는 스로틀 해제 어노테이션 추가 |
| `WARM_ONLY=1` | — | 콜드 측정 생략 |

## 출력 예

```
[runc-vm/warm] c=16 rep=0 ok=16/16 wall=19.93s claim_p50=0.412s reward_p50=0.242s
[kata-fc/warm] c=64 rep=0 ok=64/64 wall=4.12s claim_p50=1.066s reward_p50=0.257s
```

## 병목 튜닝 전/후 (디스크 I/O)

첫 측정에서 runc·Kata-QEMU 의 동시 16개 스텝이 20초(64개는 70초)로 튀었습니다. 원인은 샌드박스 쓰기가 노드 루트 EBS(125MB/s)를 함께 쓰는 것이었습니다. `/tmp` 를 메모리로 옮겨 다시 잽니다.

```bash
SCRATCH=tmpfs WARM_ONLY=1 TAG=tuned-tmpfs ./04-run-bench.sh runc-vm runc-metal kata-qemu kata-fc nitro
```

결과: 동시 64개 스텝 70초 → 3.7 ~ 5.1초 ([benchmark-results.md §3](../benchmark-results.md#3-병목-1--동시-실행-시-디스크-io-포화--tmpfs-전후)).

## 트러블슈팅
| 증상 | 원인 / 조치 |
| :--- | :--- |
| claim 이 `POD_READY_TIMEOUT` | 풀이 노드 용량보다 큼(초과분 Pending) 또는 고갈 후 재생성이 60초를 넘김. `kubectl -n opensandbox get pool` 로 `AVAILABLE` 확인 |
| 이전 실행이 죽은 뒤 풀 `ALLOCATED` 가 줄지 않음 | 죽은 실행이 잡고 있던 BatchSandbox 가 남음. 그 실행이 만든 것만 골라 삭제: `kubectl -n opensandbox get batchsandbox --sort-by=.metadata.creationTimestamp` |
| Kata-FC 풀 재충전이 매우 느림 (64개 2분) | loop 파일 기반 devmapper. 운영은 전용 블록 디바이스 권장 |
