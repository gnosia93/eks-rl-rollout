# Bottlenecks

| 문서 | 내용 |
| :--- | :--- |
| [gpu-bubble-diagnosis.md](gpu-bubble-diagnosis.md) | GPU 유휴(Bubble)의 4가지 병목 구간 분석, 진단 매트릭스, 스텝 구간(T1 ~ T6) 프로파일링·메트릭, 5단계 진단 체크리스트, 의사결정 요약 |
| [bottleneck-solutions.md](bottleneck-solutions.md) | 네트워크 병목(가상 NIC·게이트웨이·페이로드·클러스터 분리·API 서버) 및 비네트워크 병목(스토리지·Tail Latency·CPU 경합·GPU 파이프라인) 원인과 해결 방안 |
| [async-rollout-architecture.md](async-rollout-architecture.md) | 동기식 vs 큐 기반 비동기 롤아웃 구조, GPU 가동률 개선 폭과 필요 CPU(샌드박스 수·vCPU) 산정식 |

실측 수치는 저장소 루트의 [benchmark-results.md](../benchmark-results.md)를 참고하세요.
