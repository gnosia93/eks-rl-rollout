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
kata-clh           kata-clh           
isolated-sandbox   isolated-sandbox   # EKS 1.36 가 제공 (EC2 Nitro Sandbox)
```

## 런타임별 설치 방식

| 런타임 | 격리 방식 | 설치 | 노드 |
| :--- | :--- | :--- | :--- |
| runc | 리눅스 네임스페이스/cgroup (호스트 커널 공유) | 기본 | 전체 |
| gVisor (`runsc` release-20261223.0) | 사용자 공간 커널(Sentry)이 syscall 가로챔 | `infra/runtimes/gvisor.yaml` DaemonSet 이 바이너리 복사 + containerd 설정 추가 후 재시작 | cpu, metal |
| Kata-QEMU (4.5.0) | 파드마다 QEMU MicroVM (게스트 커널) | `kata-deploy` Helm 차트 | metal (`/dev/kvm` 필요) |
| Kata-Firecracker (4.5.0) | 파드마다 Firecracker MicroVM | `kata-deploy` + **devmapper thin-pool** (`infra/runtimes/devmapper.yaml`) | metal |
| Kata-Cloud Hypervisor (4.5.0) | 파드마다 Cloud Hypervisor MicroVM (virtio-fs, devmapper 불필요) | `kata-deploy` (`kata-values.yaml` 의 `shims.clh`) | metal |
| runc + 사용자 네임스페이스 | runc + 파드별 UID 매핑 (`hostUsers: false`) | 설치 없음. 웜 풀 템플릿에 `hostUsers: false` (`render.sh` 가 `*-userns` 프로파일에 넣음) | cpu |
| EC2 Nitro Sandbox | Nitro 하이퍼바이저 위 경량 VM (EKS 관리형) | 설치 없음. `nitro-nodepool.yaml` (Auto Mode NodePool) 만 적용 | nitro (Auto Mode) |

왜 metal 인가: c7i.4xlarge 같은 가상 인스턴스는 중첩 가상화를 지원하지 않아 `/dev/kvm` 이 없다 → Kata 는 `.metal` 에서만 동작한다.
Nitro Sandbox 는 반대로 **가상 인스턴스에서** AWS 가 VM 격리를 제공한다.

## 동작 확인

```bash
for rc in gvisor kata-qemu kata-fc kata-clh; do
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
| 새로 추가·교체한 metal 노드에서 `kata-*` 파드가 `no runtime` | kata-deploy 4.x 는 helm 실행 시점 노드에만 설치 Job 을 보낸다 → `helm upgrade kata-deploy ... -f kata-values.yaml` 재실행 |
| 새 metal 노드에서 kata-fc 가 `content digest ... not found` | 노드 합류 직후 containerd 설정이 다시 써지며 `discard_unpacked_layers` 가 true 로 돌아감 → devmapper DS 가 30초마다 되돌림. 그동안 받은 이미지는 `ctr -n k8s.io images rm` + `content rm` 후 containerd 재시작 |
| userns 파드 확인 | `kubectl exec <pod> -- cat /proc/self/uid_map` → `0 <큰 수> 65536` 이면 적용됨 |
| gvisor 파드 `no runtime for "runsc"` | containerd v3 설정 경로는 `plugins.'io.containerd.cri.v1.runtime'` — 설치 DS 로그 확인 |
| nitro 파드 Pending | Auto Mode NodePool 미적용 또는 `limits.cpu`(64) 소진. 샌드박스 1개가 **최소 2 vCPU(코어 단위)** 를 차지해 노드당 ~15개 |
