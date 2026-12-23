# 6. 결과 분석 및 병목 튜닝

```bash
cd src
./06-report.sh      # 드라이버 파드의 jsonl → src/results/ 복사 + results/report.md 생성
```

`results/report.md` 에 생기는 표:

| 표 | 원본 | 보는 법 |
| :--- | :--- | :--- |
| 1. 생성(할당) 지연 | bench.jsonl | 콜드 vs 웜 풀, 동시성별 p50/p99 |
| 2. 실행 시간 | bench.jsonl | 같은 노드의 runc 대비 배수로 런타임 오버헤드 판단 |
| 3. 동시성 확장성 | bench.jsonl | c=1 → 64 로 갈 때 wall-clock 이 선형 이상으로 늘면 공유 자원 포화 |
| 4. RL 구간 분해 + 판정 | rl.jsonl | 가장 큰 구간과 [진단 가이드](../bottlenecks/gpu-bubble-diagnosis.md) 기준 판정 |
| 튜닝 전/후 | 두 TAG | `baseline` 대비 변화율 |
| 동기 vs 비동기 | rl.jsonl summary | GPU 가동률, 처리량, 필요 동시 샌드박스(L=λW), 실사용 vCPU |
| 세대별 엔진 | engine.jsonl | 7단계 |
| GPU 샌드박스 | gpu.jsonl | 8단계 |

## 병목 판정 → 처방 (이 실습에서 실제로 밟은 순서)

| 순서 | 관찰 | 판정 | 처방 | 결과 |
| :--- | :--- | :--- | :--- | :--- |
| 1 | 벤치 동시 16개부터 wall-clock 급증, 디스크 쓰기가 대부분 | 노드 루트 디스크 공유 포화 | `SCRATCH=tmpfs` (작업 디렉터리 메모리화) | 동시 64개 70초 → 4 ~ 5초 |
| 2 | RL 보상 대기 20 ~ 67초, T2 p99 18 ~ 67초 | 웜 풀 고갈 (할당 병목) | `MODES=reuse` (세션 재사용) | RL 스텝 -39 ~ 80% |
| 3 | 재사용 후 일부 스텝 보상 대기가 10초에 붙음 | Straggler (실행 타임아웃) | 비동기 큐(`PIPELINES=1`) / 타임아웃 단축 | GPU 60% → 96% |

## 결과를 저장소에 남기기

```bash
git add src/results/*.jsonl
```

저장소 루트의 [benchmark-results.md](../benchmark-results.md) 가 이 단계의 결과를 정리한 문서입니다.
