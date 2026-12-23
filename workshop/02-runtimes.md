# 2. 샌드박스 런타임 설치

```bash
./02-install-runtimes.sh        # 약 15분
kubectl get runtimeclass
```

```
NAME               HANDLER            
gvisor             runsc              
kata-qemu          kata-qemu          
kata-fc            kata-fc            
isolated-sandbox   isolated-sandbox   # EKS 1.36 가 제공 (EC2 Nitro Sandbox)
```

## 런타임별 설치 방식

| 런타임 | 격리 방식 | 설치 | 노드 |
| :--- | :--- | :--- | :--- |
| runc | 리눅스 네임스페이스/cgroup (호스트 커널 공유) | 기본 | 전체 |
| gVisor (`runsc` release-20261223.0) | 사용자 공간 커널(Sentry)이 syscall 가로챔 | `infra/runtimes/gvisor.yaml` DaemonSet 이 바이너리 복사 + containerd 설정 추가 후 재시작 | cpu, metal |
| Kata-QEMU (4.5.0) | 파드마다 QEMU MicroVM (게스트 커널) | `kata-deploy` Helm 차트 | metal (`/dev/kvm` 필요) |
| Kata-Firecracker (4.5.0) | 파드마다 Firecracker MicroVM | `kata-deploy` + **devmapper thin-pool** (`infra/runtimes/devmapper.yaml`) | metal |
| EC2 Nitro Sandbox | Nitro 하이퍼바이저 위 경량 VM (EKS 관리형) | 설치 없음. `nitro-nodepool.yaml` (Auto Mode NodePool) 만 적용 | nitro (Auto Mode) |

왜 metal 인가: c7i.4xlarge 같은 가상 인스턴스는 중첩 가상화를 지원하지 않아 `/dev/kvm` 이 없다 → Kata 는 `.metal` 에서만 동작한다.
Nitro Sandbox 는 반대로 **가상 인스턴스에서** AWS 가 VM 격리를 제공한다.

## 동작 확인

```bash
for rc in gvisor kata-qemu kata-fc; do
  kubectl run t-$rc --rm -i --restart=Never --image=busybox \
    --overrides="{\"spec\":{\"runtimeClassName\":\"$rc\",\"nodeSelector\":{\"sandbox-class\":\"metal\"},\"tolerations\":[{\"key\":\"sandbox\",\"operator\":\"Exists\"}]}}" \
    -- uname -r
done
# gvisor   → 4.4.0          (gVisor 가 흉내내는 커널 버전)
# kata-*   → 6.18.62         (게스트 커널: 호스트와 다르면 VM 격리 OK)
```

## 트러블슈팅
| 증상 | 원인 / 조치 |
| :--- | :--- |
| kata-fc 파드 `failed to ... content digest ... not found` | containerd 가 압축 해제 후 레이어 원본을 지워 devmapper 스냅샷터가 다시 풀지 못함 → `devmapper.yaml` 이 `discard_unpacked_layers = false` 로 바꾼다 (반영됨) |
| kata-fc 파드 `snapshotter devmapper not found` | devmapper DS 보다 kata-deploy 가 먼저 설치됨 → 스크립트 순서대로 재실행 |
| gvisor 파드 `no runtime for "runsc"` | containerd v3 설정 경로는 `plugins.'io.containerd.cri.v1.runtime'` — 설치 DS 로그 확인 |
| nitro 파드 Pending | Auto Mode NodePool 미적용 또는 `limits.cpu`(64) 소진. 샌드박스 1개가 **최소 2 vCPU(코어 단위)** 를 차지해 노드당 ~15개 |
