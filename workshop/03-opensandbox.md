# 3. OpenSandbox 설치 (1.3.1)

```bash
./03-install-opensandbox.sh     # 약 15분 (드라이버 이미지 pull + pip 설치 포함)
```

## 구성

```
opensandbox-system ns                       opensandbox ns (샌드박스 파드)        rl-bench ns
┌───────────────────────────┐              ┌───────────────────────────┐        ┌──────────────┐
│ osb-base (CRD)            │              │ Pool: pool-<profile>      │        │ driver (GPU) │
│ osb-controller            │──reconcile──►│ BatchSandbox: 샌드박스 1개 │◄─execd─│  REST → svc  │
│ opensandbox-<profile> ×9  │◄─────REST────┼───────────────────────────┼────────│              │
└───────────────────────────┘              └───────────────────────────┘        └──────────────┘
```

- **server 를 프로파일마다 1개** 둔다. `[secure_runtime]`(runtimeClassName) 과 batchsandbox 템플릿(nodeSelector)이 서버 단위 설정이기 때문.
  `infra/profiles.env` 의 표가 프로파일 정의이고, `infra/opensandbox/render.sh` 가 `out/values-<p>.yaml`, `out/pool-<p>.yaml` 을 만든다.
- **웜 풀(Pool CR: Custom Resource, 쿠버네티스 사용자 정의 리소스)** 은 측정할 때만 띄운다 (4·5단계 스크립트가 apply → 측정 → delete). 9개를 동시에 띄우면 노드가 모자란다.
  풀 템플릿에도 `runtimeClassName` 을 직접 넣어야 한다 (서버 설정이 풀에는 적용되지 않음).
- API 키는 클러스터 안에서 `openssl rand` 로 만들어 Secret 으로만 둔다 (저장소에 없음).
- 드라이버 파드: `pytorch/pytorch:2.7.1-cuda12.6` + `opensandbox==1.3.1`, 코드는 ConfigMap `rl-code`(`./sync-code.sh`)로 마운트, 결과는 GPU 노드 hostPath `/var/lib/rl-results`.

| 프로파일 | RuntimeClass | 노드 |
| :--- | :--- | :--- |
| runc-vm | (없음) | c7i.4xlarge |
| runc-userns | (없음) + `hostUsers: false` | c7i.4xlarge |
| gvisor-vm | gvisor | c7i.4xlarge |
| runc-metal | (없음) | c7i.metal-24xl |
| gvisor-metal | gvisor | c7i.metal-24xl |
| kata-qemu | kata-qemu | c7i.metal-24xl |
| kata-fc | kata-fc | c7i.metal-24xl |
| kata-clh | kata-clh | c7i.metal-24xl |
| nitro | isolated-sandbox | c7i.4xlarge (Auto Mode) |

## 스모크 테스트

```bash
kubectl -n rl-bench exec driver -- python /code/sandbox_bench.py --profiles \
  runc-vm=http://opensandbox-runc-vm.opensandbox-system.svc:80 --mode cold --concurrency 1 --repeat 1 --out /tmp/smoke.jsonl
```

## 트러블슈팅
| 증상 | 원인 / 조치 |
| :--- | :--- |
| `osb-base` 설치 시 namespace 충돌 | 차트의 fast-sandbox 네임스페이스 생성을 끈다 (`--set fastSandbox.namespaces.*=false`, 반영됨) |
| server 파드 Pending (`Insufficient cpu`) | system 노드 3대 필요 (`eksctl scale nodegroup --name system --nodes 3`) |
| `sync-code.sh` 가 멈춤 | `kubectl exec` 에 `-i` 가 없으면 stdin 비교가 끝나지 않는다 (반영됨) |
| claim 이 `POD_READY_TIMEOUT` / `no pod found` | 풀 크기가 노드 용량보다 큼 → 초과분 Pending. nitro 는 풀 52·동시성 48 로 제한 (반영됨) |
