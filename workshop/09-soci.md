# 9. (선택) SOCI 사용/미사용 이미지 기동 비교

관리형 노드 그룹(AL2023)과 Auto Mode(Bottlerocket) 노드에서 **노드에 캐시되지 않은 이미지**를 처음 받아 실행하는 시간을 비교합니다.

```bash
cd src
./09-run-soci-bench.sh     # A(cpu) · B(nitro) · C(soci-fast) 동시 측정, 약 5분 → results/soci.jsonl
```

| 조건 | 노드 | 루트(임시) 스토리지 |
| :--- | :--- | :--- |
| A `cpu` | 관리형 AL2023 (SOCI 설치돼 있으나 containerd 미연결) | gp3 125MB/s |
| B `nitro` | Auto Mode (soci-snapshotter 동작) | 125MB/s (NodeClass 기본) |
| C `soci-fast` | Auto Mode | 1000MB/s · 16000 IOPS (스크립트가 NodeClass/NodePool 생성) |
| A2 `soci-off-fast` | 관리형 AL2023, SOCI 끔 | gp3 1000MB/s · 16000 IOPS |
| D `soci-pp` | 관리형 AL2023, **SOCI 병렬 pull/unpack** (`FastImagePull: true`) | gp3 125MB/s |
| E `soci-pp-fast` | 관리형 AL2023, **SOCI 병렬 pull/unpack** | gp3 1000MB/s · 16000 IOPS |

> 모든 조건 c7i.4xlarge (Xeon Platinum 8488C, 16 vCPU / 32GiB) · ap-northeast-2a

## 병렬 pull 켬/끔 비교 (관리형 AL2023)

Auto Mode 노드는 Bottlerocket 전용이라 SOCI 설정을 바꿀 수 없습니다. 병렬 pull 의 효과만 보려면 관리형 노드에서 켜고 끕니다.
`soci-bench/managed-nodegroups.sh` 가 시작 템플릿(디스크 사양 + 아래 NodeConfig)과 노드 그룹 3개를 만듭니다.

```yaml
# 시작 템플릿 사용자 데이터 (MIME multipart, EKS 의 NodeConfig 와 병합됨)
apiVersion: node.eks.aws/v1alpha1
kind: NodeConfig
spec:
  featureGates:
    FastImagePull: true     # containerd snapshotter=soci, parallel_pull_unpack 켜짐
```

```bash
cd src
./soci-bench/managed-nodegroups.sh up                          # 약 5분
python3 soci-bench/run.py soci-off-fast soci-pp soci-pp-fast    # 약 5분 → results/soci.jsonl
./soci-bench/managed-nodegroups.sh down                        # 노드 그룹·시작 템플릿 삭제
```

켜졌는지 확인: 노드의 `/etc/containerd/config.toml` 에 `snapshotter = "soci"`, `/etc/soci-snapshotter-grpc/config.toml` 에 `[pull_modes.parallel_pull_unpack] enable = true`.

이미지: python slim(45MB) · dotnet sdk(340MB) · pytorch cuda(3.4GB), 크기대마다 태그 2개.

결과와 해석(효과 없는 워크로드, RL 과의 관계): [soci-benchmark.md](../soci-benchmark.md)

- 이미지는 노드에 한 번 받으면 캐시되므로 같은 노드에서 다시 잴 수 없습니다.
- `soci-fast` NodePool 의 빈 노드는 5분 뒤 자동 정리됩니다. 노드풀 자체를 지우려면 `kubectl delete nodepool soci-fast && kubectl delete nodeclass soci-fast`.
