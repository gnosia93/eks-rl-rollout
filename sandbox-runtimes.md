# 샌드박스 런타임별 아키텍처 · 장단점 · 제한사항

RL 롤아웃 샌드박스로 쓸 수 있는 격리 방식을 **"신뢰할 수 없는 코드가 호스트 커널에 얼마나 가까이 닿는가"** 기준으로 정리합니다.
각 항목의 실측값은 이 저장소에서 같은 조건으로 측정한 결과입니다([benchmark-results.md](benchmark-results.md)).

| 격리 수준 | 런타임 | 샌드박스 코드가 닿는 커널 | 이 저장소 프로파일 |
| :--- | :--- | :--- | :--- |
| 1 (약함) | runc (기본 컨테이너) | 호스트 커널 (직접) | runc-vm, runc-metal |
| 1+ | runc + 사용자 네임스페이스 (`hostUsers: false`) | 호스트 커널 (직접), 단 컨테이너 root = 호스트 비특권 UID | runc-userns |
| 2 | gVisor (`runsc`) | 사용자 공간 커널 Sentry → 호스트 커널 (제한된 syscall) | gvisor-vm, gvisor-metal |
| 3 (강함) | Kata Containers (QEMU / Firecracker / Cloud Hypervisor) | 게스트 커널 (VM 안) → 하이퍼바이저(KVM) | kata-qemu, kata-fc, kata-clh |
| 3 (강함) | EC2 Nitro Sandbox | 게스트 커널 (VM 안) → Nitro 하이퍼바이저 | nitro |
| 덧대기 | bubblewrap (프로세스 수준, 세션 재사용 위) | 바깥 런타임과 같음 + 롤아웃별 네임스페이스 | `JAIL=bwrap` |

> 측정 환경: VM = c7i.4xlarge, 베어메탈 = c7i.metal-24xl (둘 다 Intel Xeon Platinum 8488C Sapphire Rapids), Nitro = c7i.4xlarge (Auto Mode). 루트 디스크 gp3 3000 IOPS / 125MB/s. 배수는 같은 CPU 세대의 runc-metal 대비입니다.

---

## 1. runc — 기본 컨테이너

### 아키텍처

```
┌──────────── 노드 (EC2) ─────────────────────────────────┐
│  containerd ─ containerd-shim-runc-v2 ─ runc            │
│                                          │ clone()      │
│   ┌──────── 컨테이너 (프로세스) ─────────┐ │              │
│   │ python sol.py                       │◄┘              │
│   └──────────┬──────────────────────────┘                │
│              │ syscall (직접)                             │
│   ┌──────────▼──────────────────────────────────────┐   │
│   │ 호스트 리눅스 커널                                 │   │
│   │ namespaces(pid/net/mnt/uts/ipc/user) · cgroups     │   │
│   │ seccomp · capabilities · AppArmor/SELinux          │   │
│   └────────────────────────────────────────────────────┘   │
│   rootfs: overlayfs (노드 루트 디스크의 containerd 스냅샷)   │
└──────────────────────────────────────────────────────────┘
```

컨테이너는 **격리된 "보기"를 가진 일반 프로세스**입니다. 네임스페이스로 보이는 범위를, cgroup 으로 쓸 수 있는 자원을, seccomp·capabilities 로 쓸 수 있는 syscall·권한을 제한합니다. 커널은 호스트와 공유합니다.

### 장점
- 가장 빠르고 가볍다: 콜드 생성 1.2 ~ 1.5초(실측), 메모리 오버헤드 거의 없음, 네이티브 CPU·I/O
- 모든 Kubernetes 기능(hostPath, 특권 모드, 모든 볼륨, GPU 등)과 호환
- 운영 노하우·도구가 가장 많음

### 단점
- **커널 취약점 하나로 호스트 탈출이 가능**합니다. 수백 ~ 수천 개의 모델 생성 코드를 실행하는 RL 에서는 공격 표면이 큽니다.
- 같은 노드의 샌드박스들이 **커널 자원(페이지 캐시, 디스크 I/O, 커널 락)을 공유**해 노이지 네이버가 생깁니다.

### 제한사항·주의점
- Kubernetes 기본값에서는 seccomp 가 꺼져 있습니다(`Unconfined`). 최소한 `seccompProfile: RuntimeDefault`, `allowPrivilegeEscalation: false`, capabilities drop, 비루트 실행을 적용해야 합니다. 가능하면 사용자 네임스페이스(`hostUsers: false`)도 켭니다.
- **실측된 병목**: 쓰기가 노드 루트 EBS 로 모여 동시 16개부터 포화(128MB 쓰기 × 16 = 20초 스텝, 동시 64개는 70초). 작업 디렉터리를 `emptyDir: {medium: Memory}` 로 바꾸자 68 ~ 70초 → 3.1 ~ 5.1초. 같은 CPU 세대에서 VM(c7i.4xlarge)과 베어메탈(c7i.metal-24xl)의 실행 속도는 1% 안팎으로 같았습니다(tmpfs 조건).

### 적합한 경우
신뢰할 수 있는 코드(자체 빌드 도구, 내부 시뮬레이터)만 실행하거나, 격리보다 처리량이 중요하고 다른 방어 계층(네트워크 정책, 전용 노드)이 있는 경우.

### 1.1 runc + 사용자 네임스페이스 (`hostUsers: false`)

```yaml
spec:
  hostUsers: false        # 파드마다 사용자 네임스페이스 생성 (Kubernetes 1.33+ 기본 활성)
```

컨테이너 안의 UID 0(root)이 호스트에서는 파드마다 다른 **비특권 UID 범위**로 매핑됩니다(실측 `/proc/self/uid_map` = `0 3128950784 65536`). 컨테이너가 탈출하더라도 호스트에서는 아무 권한 없는 사용자이고, 파드끼리도 UID 가 겹치지 않습니다. 컨테이너 안의 capabilities 도 그 네임스페이스 안에서만 유효합니다.

| 실측 (c7i.4xlarge, runc 대비) | runc | runc + userns |
| :--- | ---: | ---: |
| 콜드 생성 c=1 p50 | 1.45s | 1.48s |
| 웜 claim c=1 p50 | 422ms | 260ms |
| CPU 연산 / Syscall / 보상 검증 (tmpfs, ms) | 474 / 241 / 234 | 473 / 241 / 233 |
| 동시 64개 스텝 (기본 → tmpfs) | 70.1s → 5.1s | 77.7s → 5.0s |
| RL 웜 claim → 세션 재사용 GPU 가동률 | 29% → 64% | 26% → 54% (Straggler 편차 범위) |

- **성능 비용이 사실상 0** 입니다. 실행 시간은 tmpfs 조건에서 1ms 이내로 같았습니다.
- **막아 주는 것**: 컨테이너 탈출 후 호스트 root 권한 획득, 잘못된 마운트·권한 설정으로 인한 호스트 파일 변조, 파드 간 UID 충돌.
- **막지 못하는 것**: 커널 취약점(커널은 그대로 공유). 오히려 비특권 사용자가 사용자 네임스페이스 안에서 쓸 수 있는 커널 기능(일부 네트워크·마운트 경로)이 늘어나 커널 공격 표면이 넓어지는 면이 있어, 일부 배포판은 비특권 userns 를 제한합니다. 자원 고갈(fork bomb·디스크)·네트워크 egress 는 별도로 막아야 합니다.
- **언제 "답"인가**: 단일 테넌트 사내 학습에서 모델 생성 코드를 채점하는 경우, `hostUsers: false` + `seccompProfile: RuntimeDefault` + egress 차단 + 읽기 전용 rootfs + 리소스 limit 조합은 비용 대비 효과가 가장 큰 기본값입니다. 멀티 테넌트·외부 사용자 코드·네트워크와 도구를 쓰는 에이전트 태스크·규제 요건이 있으면 gVisor 나 VM(Nitro·Kata)이 필요합니다.
- 제약: 호스트 경로 볼륨의 소유권이 매핑 UID 로 보이므로 hostPath·일부 볼륨에서 권한 문제가 날 수 있습니다(idmap 마운트를 지원하는 파일시스템 필요). containerd 2.x + 커널 6.3 이상 권장.

### 1.2 세션 재사용 + bubblewrap (롤아웃별 프로세스 격리)

세션 재사용은 할당 비용을 없애지만 **같은 샌드박스를 여러 롤아웃이 차례로 씁니다.** 이전 롤아웃이 남긴 파일·프로세스가 다음 롤아웃의 채점에 영향을 주지 않도록, 샌드박스 안에서 롤아웃마다 bubblewrap 으로 한 번 더 감쌉니다(`src/rl/grpo_sandbox.py --jail bwrap`).

```
bwrap --unshare-user --unshare-ipc --unshare-net --unshare-uts --unshare-cgroup-try \
      --die-with-parent --new-session --ro-bind / / --tmpfs /tmp --bind /w /w \
      --dev /dev --ro-bind /proc /proc --chdir /w  python run.py
```

- 롤아웃마다: 새 `/tmp`(tmpfs), 읽기 전용 rootfs, 네트워크 없음, 작업 디렉터리 `/w` 만 쓰기 가능.
- 컨테이너 안에서는 새 `/proc` 마운트가 허용되지 않아 PID 네임스페이스 없이 `/proc` 을 읽기 전용 바인드했습니다.

| 실측 (runc-vm, 세션 재사용, K=64) | 격리 없음 | bubblewrap |
| :--- | ---: | ---: |
| 단독 실행 1회 오버헤드 | — | +2.5ms (7.9 → 10.4ms) |
| 롤아웃 실행 p50 (동시 64개) | 0.43s | **0.94 ~ 0.99s** |
| 무한 루프 없는 스텝의 보상 대기 | 0.68 ~ 0.69s | 1.24 ~ 1.29s |
| GPU 가동률 | 64% | 58% |

- 동시 64개에서 롤아웃당 +0.5초가 붙었습니다. 롤아웃마다 네트워크 네임스페이스를 만들고 지우는 비용(커널에서 직렬화됨)으로 추정되며, `--unshare-net` 을 빼거나 샌드박스 수준 NetworkPolicy 로 대신하면 줄어들 것으로 봅니다(미측정).
- 그래도 롤아웃마다 claim/kill 하는 방식(GPU 가동률 29%)보다 훨씬 낫고, 바깥 격리(gVisor·Nitro·Kata)와 겹쳐 쓰는 2중 방어로 적합합니다.

---

## 2. gVisor (`runsc`) — 사용자 공간 커널

### 아키텍처

```
┌──────────── 노드 (EC2) ─────────────────────────────────────────┐
│  containerd ─ containerd-shim-runsc-v1 ─ runsc                  │
│                                                                  │
│   ┌──────── 샌드박스 ─────────────────────────────────────────┐ │
│   │  python sol.py  (애플리케이션)                              │ │
│   │        │ syscall  ── platform(systrap) 가 가로챔             │ │
│   │  ┌─────▼──────────────────────────────────────────────┐    │ │
│   │  │ Sentry : Go 로 구현한 리눅스 커널 (사용자 공간)        │    │ │
│   │  │  - syscall·파일시스템·메모리 관리·시그널 직접 구현      │    │ │
│   │  │  - netstack : 자체 TCP/IP 스택                       │    │ │
│   │  │  - rootfs 쓰기 계층: 내부 overlay (메모리 기반)        │    │ │
│   │  └─────┬───────────────────────────┬──────────────────┘    │ │
│   │        │ 제한된 호스트 syscall        │ 파일 접근             │ │
│   │        │ (seccomp 로 다시 제한)       ▼ (gofer/directfs)     │ │
│   └────────┼───────────────────────────────────────────────────┘ │
│   ┌────────▼──────────────────────────────────────────────────┐ │
│   │ 호스트 리눅스 커널                                           │ │
│   └────────────────────────────────────────────────────────────┘ │
└──────────────────────────────────────────────────────────────────┘
```

애플리케이션의 syscall 을 호스트 커널이 아니라 **Sentry(사용자 공간에서 도는 별도 커널 구현)** 가 처리합니다. Sentry 자신도 소수의 호스트 syscall 만 쓰도록 seccomp 로 묶여 있어, 애플리케이션이 호스트 커널의 취약점에 직접 닿지 않습니다. VM 이 아니므로 KVM 이 필요 없고 일반 EC2 인스턴스에서 동작합니다.

### 장점
- **일반 VM 인스턴스에서 동작**하면서 runc 보다 훨씬 강한 격리 (베어메탈 불필요)
- 기동이 빠르다: 콜드 생성 1.4 ~ 2.3초, 웜 claim 0.27 ~ 0.31초(실측)
- 컨테이너처럼 가볍다: 게스트 커널·VM 메모리 오버헤드가 없음
- 파일 쓰기가 빠르다(실측 128MB 쓰기 280 ~ 297ms, runc 의 1/6 ~ 1/11). rootfs 쓰기를 내부 overlay 에서 처리해 노드 루트 디스크 포화를 피함
- GPU 지원: `nvproxy` 로 NVIDIA 드라이버 ioctl 을 중계 (§5)

### 단점
- **syscall·I/O 가 많을수록 느려진다**: syscall 을 Sentry 가 대신 처리하는 비용. 실측(Python 워크로드)에서 실행 시간은 runc 와 비슷했지만, **VM 인스턴스(c7i.4xlarge)에서 롤아웃당 CPU 사용량이 runc 의 약 6배**(0.50초 vs 0.08초)였습니다. 같은 CPU 의 베어메탈(c7i.metal-24xl)에서는 0.11초 vs 0.09초(×1.2)로 차이가 작았습니다. VM 에서는 같은 처리량에 CPU 가 더 필요할 수 있습니다.
- 리눅스와 100% 같지 않다: 일부 syscall·`/proc`·`/sys` 항목이 없거나 다르게 동작. 대부분의 언어 런타임·빌드 도구는 동작하지만, 저수준 도구(일부 프로파일러, eBPF, 커널 모듈, 특수 ioctl)는 안 될 수 있습니다.
- 네트워크가 자체 스택(netstack)을 거쳐 고PPS 워크로드에서 오버헤드가 생길 수 있습니다.

### 제한사항·주의점
- 메모리 기반 overlay 는 **샌드박스 메모리를 소비**합니다. 큰 파일을 쓰는 워크로드는 메모리 한도를 넉넉히 주거나 볼륨을 따로 마운트하세요.
- 특권 컨테이너·호스트 네트워크·커널 기능(iptables, 모듈 로드)을 요구하는 이미지는 동작하지 않을 수 있습니다.
- NAT 기반 egress 정책 도구와 충돌할 수 있습니다(OpenSandbox egress 사이드카 등과 함께 쓸 때 확인 필요).
- containerd v2(설정 version 3)에서는 런타임 경로가 `plugins.'io.containerd.cri.v1.runtime'` 입니다 (설치: [`src/infra/runtimes/gvisor.yaml`](src/infra/runtimes/gvisor.yaml)).

### 적합한 경우
**VM 인스턴스에서 runc 보다 강한 격리가 필요한 대부분의 코드 실행 RL.** 베어메탈 없이 바로 적용할 수 있는 가장 현실적인 선택입니다. syscall 이 매우 많은 워크로드(대규모 빌드, 파일 수만 개 처리)는 실측으로 확인 후 적용합니다.

---

## 3. Kata Containers — 파드마다 MicroVM

### 아키텍처

```
┌──────────── 노드 (c7i.metal-24xl, /dev/kvm) ───────────────────────────┐
│  containerd ─ containerd-shim-kata-v2 ──┬── VMM 프로세스                │
│                                          │ (QEMU / Firecracker / CLH)    │
│   ┌──────── 게스트 VM (파드 1개) ──────────▼─────────────────────────┐ │
│   │  python sol.py                                                   │ │
│   │        │ syscall                                                 │ │
│   │  ┌─────▼──────────────────────┐   ┌──────────────────────────┐ │ │
│   │  │ 게스트 리눅스 커널 (6.18.x)  │   │ kata-agent (컨테이너 관리) │ │ │
│   │  └─────┬──────────────────────┘   └───────────┬──────────────┘ │ │
│   │        │ virtio 장치                            │ vsock (ttRPC)  │ │
│   └────────┼────────────────────────────────────────┼────────────────┘ │
│            ▼ 하드웨어 가상화 (VT-x)                    ▼ shim 과 통신      │
│   ┌──────────────────────────────────────────────────────────────────┐ │
│   │ 호스트 리눅스 커널 + KVM                                            │ │
│   └──────────────────────────────────────────────────────────────────┘ │
│   rootfs 전달: QEMU·CLH = virtio-fs (호스트 디렉터리 공유)                │
│               Firecracker = 블록 디바이스 (devmapper 스냅샷터 필요)        │
└────────────────────────────────────────────────────────────────────────┘
```

파드마다 **전용 경량 VM** 을 띄우고 그 안에서 컨테이너를 실행합니다. 샌드박스 코드는 게스트 커널만 보며, 호스트와는 하드웨어 가상화 경계로 분리됩니다. Kubernetes 에서는 RuntimeClass 만 바꾸면 되도록 CRI 와 VMM 을 연결해 주는 것이 Kata 의 역할입니다.

| VMM | 특징 | 실측 (c7i.metal-24xl, runc-metal 대비) |
| :--- | :--- | :--- |
| **QEMU** | 기능이 가장 많음(장치 핫플러그, virtio-fs, VFIO GPU 패스스루). 대신 무겁고 부팅이 느림 | 콜드 4.6초, claim 0.26초, **syscall ×2.16, CPU ×1.26 ~ 1.53**, 디스크 1,760ms |
| **Firecracker** | Rust 로 만든 최소 VMM(장치 몇 개만 에뮬레이션). 빠르고 가벼움. virtio-fs·핫플러그·패스스루 없음 | 콜드 3.2초, claim 0.26초, CPU ×1.02 ~ 1.08, syscall ×0.89, 디스크 366ms. **풀 재충전 117 ~ 166초, 풀 고갈 시 생성 실패** |
| **Cloud Hypervisor** | 둘의 중간 (virtio-fs·핫플러그 지원, Rust). devmapper 불필요 | 콜드 4.6초, claim 0.27초, **syscall ×2.29, CPU ×1.26 ~ 1.48**, 디스크 1,474ms, 풀 재충전 32초 |

- **Cloud Hypervisor 는 성능이 Kata-QEMU 와 거의 같았습니다.** 기대했던 "Firecracker 처럼 가볍다"는 결과는 나오지 않았습니다. 같은 virtio-fs 로 rootfs 를 공유하고 같은 게스트 커널을 쓰기 때문으로 보입니다. Kata-FC 의 빠른 syscall·디스크는 VMM 이 가벼워서라기보다 **블록 디바이스 rootfs(devmapper)** 덕분입니다.
- 대신 CLH 는 devmapper 없이 동작하고 풀 재충전이 빠르며(32초 vs FC 117 ~ 166초), RL 웜 claim 에서 실패가 없었습니다(FC 112/256 실패). 운영 안정성은 CLH·QEMU 쪽이 낫습니다.
- 설치: [`src/infra/runtimes/kata-values.yaml`](src/infra/runtimes/kata-values.yaml) 의 `shims.clh` (RuntimeClass `kata-clh`).

### 장점
- **하드웨어 수준 격리**: 게스트 커널이 뚫려도 하이퍼바이저 경계가 남음
- 샌드박스마다 커널이 따로라 커널 자원(페이지 캐시·락) 노이지 네이버가 적음
- 리눅스 호환성이 사실상 완전 (진짜 리눅스 커널이 VM 안에서 동작)
- Kata-FC 는 실측에서 runc 와 거의 같은 실행 속도 + 가장 빠른 웜 claim + 블록 디바이스 rootfs 덕에 디스크 I/O 도 빠름(366ms)

### 단점
- **`/dev/kvm` 이 필요 → EC2 에서는 `.metal` 인스턴스**가 필요합니다(일반 가상 인스턴스에는 KVM 이 노출되지 않음). 베어메탈은 단위가 크고(c7i.metal-24xl 96 vCPU) 비쌉니다.
- 콜드 생성이 느림(3.2 ~ 4.6초) → 웜 풀이 사실상 필수
- 파드마다 게스트 커널·agent·VMM 메모리 오버헤드 (RuntimeClass `overhead` 로 반영 필요)
- Kata-QEMU·CLH 는 virtio-fs 로 rootfs 를 공유해서 **쓰기가 결국 호스트 디스크로 가며**, runc 와 같은 디스크 포화 병목이 그대로 나타났습니다(동시 64개 69 ~ 73초 → tmpfs 로 3.9초).

### 제한사항·주의점
- `hostNetwork`, 특권 컨테이너, 일부 볼륨 유형(호스트 장치, 일부 hostPath 동작)이 제한되거나 다르게 동작합니다.
- **Firecracker 는 virtio-fs 를 지원하지 않아** devmapper 같은 블록 스냅샷터가 필요합니다. 이 저장소는 loop 파일로 thin-pool 을 만들었고, containerd 의 `discard_unpacked_layers = false` 설정이 없으면 이미지 레이어를 찾지 못해 실패했습니다([`src/infra/runtimes/devmapper.yaml`](src/infra/runtimes/devmapper.yaml)). 운영에서는 전용 블록 디바이스(로컬 NVMe/EBS)를 권장합니다. 새 노드에서는 노드 합류 직후 containerd 설정이 다시 써지며 이 값이 true 로 돌아간 사례가 있어, DaemonSet 이 30초마다 확인해 되돌리게 했습니다.
- kata-deploy 4.x 는 DaemonSet 이 아니라 helm 실행 시점의 노드에 설치 Job 을 보냅니다. **metal 노드를 추가·교체하면 `helm upgrade kata-deploy` 를 다시 실행**해야 합니다.
- Firecracker 는 장치 핫플러그가 없어 **VM 크기(CPU·메모리)가 생성 시점에 고정**되고, GPU 패스스루를 지원하지 않습니다.
- Kubernetes 의 Kata 경로에서는 **Firecracker VM 스냅샷 복원을 파드 생성에 쓸 수 없습니다.** 스냅샷 기반 초고속 기동(수십 ms)은 Firecracker 를 직접 제어하는 별도 오케스트레이션의 영역입니다.

### 적합한 경우
최고 수준 격리가 필요하고 베어메탈을 운영할 수 있는 경우. 실행 속도를 원하면 **Kata-FC**(단, 풀을 넉넉히 + 세션 재사용), devmapper 없이 안정적으로 운영하려면 **Kata-CLH**, GPU 패스스루나 특수 장치가 필요하면 **Kata-QEMU**.

---

## 4. EC2 Nitro Sandbox — Nitro 하이퍼바이저 위 경량 VM

### 아키텍처

```
┌──────────── EC2 인스턴스 (일반 가상 인스턴스, 예: c7i.4xlarge) ──────────┐
│  kubelet ─ containerd ─ (EKS 제공 런타임, RuntimeClass: isolated-sandbox)│
│                                                                         │
│   ┌──────── 샌드박스 VM (파드 1개) ──────┐  ┌──────── 샌드박스 VM ──────┐ │
│   │  python sol.py                      │  │  …                       │ │
│   │  게스트 커널                          │  │                          │ │
│   │  vCPU = requests 를 코어 단위로 올림   │  │                          │ │
│   └──────────────┬──────────────────────┘  └────────────┬─────────────┘ │
│                  │  (중첩 가상화 아님)                       │               │
└──────────────────┼─────────────────────────────────────────┼─────────────┘
                   ▼                                          ▼
        ┌───────────────────────────────────────────────────────────────┐
        │ AWS Nitro 하이퍼바이저 / Nitro 카드  ← 샌드박스 VM 을 1단계 게스트로 실행 │
        └───────────────────────────────────────────────────────────────┘
```

EKS 1.36+ 에서 파드에 `runtimeClassName: isolated-sandbox` 만 지정하면, 파드가 **Nitro 하이퍼바이저가 직접 관리하는 경량 VM** 으로 실행됩니다. 일반 EC2 안에서 VM 을 또 띄우는 중첩 가상화가 아니라, 인스턴스와 같은 계층의 하드웨어 격리를 받습니다. 그래서 **베어메탈 없이 VM 수준 격리**가 됩니다.

클러스터에 기본 제공되는 RuntimeClass 는 nodeSelector `eks.amazonaws.com/nitro-sandbox=true` 와 파드 오버헤드(메모리 256Mi)를 갖습니다.

### 장점
- **일반 가상 인스턴스에서 VM 수준 격리** (Kata 처럼 `.metal` 이 필요 없음)
- 실행 속도가 네이티브 수준: 실측 CPU ×1.14, syscall ×1.02, 보상 검증 ×1.01 (같은 CPU 세대 c7i.metal runc 대비)
- 웜 claim 0.28초, 정리(kill) 18ms 로 빠름
- EKS 관리형: 런타임 설치·업그레이드를 직접 하지 않음. VPC CNI·Pod Identity·볼륨 등 EKS 기능 유지

### 단점
- **콜드 생성이 가장 느림**: 실측 6.9초 (노드가 새로 떠야 하면 수십 초) → 웜 풀 필수
- **VM 크기가 물리 코어 단위로 올림**: Intel(SMT) 에서는 1 vCPU 를 요청해도 2 vCPU(`nproc=2`). c7i.4xlarge(16 vCPU) 1대에 약 15개만 들어갔습니다. vCPU = 물리 코어인 Graviton 이 밀도 면에서 유리합니다.
- **기본 스로틀**: 샌드박스당 네트워크 100Mbps / 1,500pps, overlay 디스크 50MBps + IOPS 상한. 실측 128MB 쓰기 1,102ms → 스로틀 해제 + tmpfs 로 267ms.

### 제한사항
- **GPU 미지원** (GPU 샌드박스는 §5 의 방식 사용)
- **VM 스냅샷·일시정지/재개 미지원**, 메모리 오버커밋 불가(메모리는 고정 할당)
- 노드당 밀도 상한: 노드 vCPU × 5
- 관리형 노드 그룹에서 쓰려면 커스텀 AMI + Nitro Enclaves 설정이 필요 → **EKS Auto Mode NodePool** 로 쓰는 것이 간단합니다([`src/infra/runtimes/nitro-nodepool.yaml`](src/infra/runtimes/nitro-nodepool.yaml)).
- 풀 크기가 노드 용량을 넘으면 초과분이 Pending 으로 남고, claim 이 `POD_READY_TIMEOUT` 으로 실패합니다(실측: 풀 94개 요청 → 60개만 실행).
- 스로틀 해제는 파드 어노테이션으로 항목별 지정:

```yaml
metadata:
  annotations:
    sandbox.amazonaws.com/ingress-bandwidth: "disabled"
    sandbox.amazonaws.com/egress-bandwidth: "disabled"
    sandbox.amazonaws.com/ingress-packets-per-second: "disabled"
    sandbox.amazonaws.com/egress-packets-per-second: "disabled"
    sandbox.amazonaws.com/overlay-disk-bandwidth: "disabled"
    sandbox.amazonaws.com/overlay-disk-iops: "disabled"
```

### 적합한 경우
**VM 수준 격리가 필요하지만 베어메탈을 운영하고 싶지 않은 경우.** 세션 재사용과 웜 풀을 함께 쓰면 느린 콜드 생성이 문제되지 않습니다. 무거운 환경을 스냅샷으로 복원해야 하는 경우에는 맞지 않습니다.

---

## 5. GPU 가 필요한 샌드박스

화면 픽셀을 관측으로 쓰는 게임 RL(오프스크린 렌더링)이나 GPU 코드를 채점하는 경우 샌드박스 안에서도 GPU 가 필요합니다.

| 방식 | 구조 | 격리 | 제한사항 |
| :--- | :--- | :--- | :--- |
| runc + NVIDIA Container Toolkit | 호스트 드라이버를 컨테이너에 그대로 노출 | 약함 (호스트 커널 + GPU 드라이버 공유) | 가장 간단·빠름. 비신뢰 코드에는 부적합 |
| **gVisor nvproxy** | Sentry 가 NVIDIA 드라이버 ioctl 을 검사·중계 | 중간 ~ 강함 | 지원되는 드라이버 버전·기능만 동작(일부 CUDA 기능 미지원 가능). 설정: [`src/infra/runtimes/gvisor-gpu.yaml`](src/infra/runtimes/gvisor-gpu.yaml) |
| Kata-QEMU + VFIO 패스스루 | GPU 1장을 VM 에 통째로 할당 | 강함 | `.metal` + IOMMU 필요, GPU 단위로만 분할(공유 불가), 설정이 복잡. Firecracker 는 미지원 |
| EC2 Nitro Sandbox | — | — | **GPU 미지원** |

측정: [`src/08-run-gpu-sandbox.sh`](src/08-run-gpu-sandbox.sh) (runc vs gVisor nvproxy, 결과는 [benchmark-results.md §6](benchmark-results.md#6-gpu-샌드박스--runc-vs-gvisor-nvproxy)).

---

## 6. 한눈에 비교

| 항목 | runc | runc + userns | gVisor | Kata-QEMU | Kata-Firecracker | Kata-CLH | EC2 Nitro Sandbox |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 격리 경계 | 네임스페이스·cgroup | + UID 매핑 | 사용자 공간 커널 | VM (KVM) | VM (KVM) | VM (KVM) | VM (Nitro) |
| 필요한 노드 | 아무 노드 | 아무 노드 (커널 6.3+) | 아무 노드 | `.metal` | `.metal` + 블록 스냅샷터 | `.metal` | 일반 EC2 (Auto Mode) |
| 콜드 생성 (실측 p50) | 1.2 ~ 1.5초 | 1.5초 | 1.4 ~ 2.3초 | 4.6초 | 3.2초 | 4.6초 | 6.9초 |
| 웜 claim (실측 c=1 p50) | 0.26 ~ 0.42초 | 0.26초 | 0.27 ~ 0.31초 | 0.26초 | 0.26초 | 0.27초 | 0.28초 |
| CPU 연산 (runc-metal 대비) | 1.00 (VM 0.99) | 0.95 | 0.96 ~ 1.02 | 1.26 ~ 1.53 | 1.02 ~ 1.08 | 1.26 ~ 1.48 | 1.14 ~ 1.17 |
| Syscall 집약 (runc-metal 대비) | 1.00 | ≈1.0 (tmpfs) | 1.06 | **2.16** | 0.89 | **2.29** | 1.02 |
| 디스크 쓰기 (기본 설정) | 노드 루트 디스크 공유 → 동시 실행 시 포화 | runc 와 같음 | 메모리 overlay → 빠름 | virtio-fs → 노드 디스크 공유, 포화 | devmapper 블록 → 빠름 | virtio-fs → 포화 | 50MBps 스로틀 (해제 가능) |
| 웜 풀 64개 재충전 | 28 ~ 47초 | 40초 | 26 ~ 46초 | 41초 | **117 ~ 166초** | 32초 | 34초 |
| 롤아웃당 CPU 비용 | 낮음 | 낮음 | VM 에서 **높음 (runc 의 약 6배)**, 베어메탈 ×1.2 | 중간 | 낮음 | 중간 | 낮음 (단, 코어 단위 할당) |
| 메모리 오버헤드 | 거의 없음 | 거의 없음 | 작음 | 큼 (게스트 커널 + QEMU) | 중간 | 중간 | 파드당 256Mi + 코어 반올림 |
| 리눅스 호환성 | 완전 | 거의 완전 (hostPath 권한 주의) | 대부분 (일부 syscall·/proc 차이) | 완전 | 완전 | 완전 | 완전 |
| GPU | ✅ | ✅ | ✅ nvproxy | ✅ VFIO | ❌ | ✅ VFIO | ❌ |
| VM 스냅샷 | — | — | (체크포인트 기능 별도) | ❌ (K8s 경로) | ❌ (K8s 경로) | ❌ (K8s 경로) | ❌ |
| 운영 부담 | 낮음 | 낮음 (설정 한 줄) | 중간 (런타임 설치) | 높음 (베어메탈 + Kata) | 높음 (+ devmapper) | 높음 (베어메탈 + Kata) | 낮음 (EKS 관리형) |

> 측정 환경: VM = c7i.4xlarge, 베어메탈 = c7i.metal-24xl (둘 다 Xeon Platinum 8488C), Nitro = c7i.4xlarge (Auto Mode). 범위는 baseline ~ tmpfs 조건. 상세: [benchmark-results.md](benchmark-results.md).

## 7. 선택 가이드

```
비신뢰 코드(모델 생성 코드)를 실행하는가?
 ├─ 아니오 ──────────────────────────────► runc + 사용자 네임스페이스 (+ seccomp/네트워크 정책)
 └─ 예
     ├─ 샌드박스 안에서 GPU 가 필요한가?
     │    ├─ 예 → gVisor nvproxy (일반 GPU 인스턴스) / Kata-QEMU + VFIO (베어메탈, GPU 통째 할당)
     │    └─ 아니오 ↓
     ├─ VM 수준 격리가 필수인가? (멀티 테넌트, 규제, 커널 0-day 대비)
     │    ├─ 예
     │    │   ├─ 베어메탈 운영 가능 → Kata-Firecracker (빠름) / Kata-CLH (안정) / Kata-QEMU (기능)
     │    │   └─ 베어메탈 운영 원치 않음 → EC2 Nitro Sandbox (웜 풀 + 세션 재사용 필수)
     │    └─ 아니오 → 단일 테넌트·egress 차단이면 runc + userns 도 가능, 아니면 gVisor (일반 인스턴스, 바로 적용)
     └─ 무거운 환경을 매번 스냅샷으로 복원해야 하는가?
          └─ 예 → Kubernetes 런타임 경로로는 불가. Firecracker 직접 제어 오케스트레이션 검토
```

어느 런타임을 고르든, 실측에서 **런타임 차이보다 큰 병목은 할당 방식(웜 풀 고갈 → 세션 재사용)과 스토리지 경로(노드 루트 디스크 공유 → tmpfs/NVMe)** 였습니다. 세션 재사용 위에는 롤아웃 간 격리를 위해 bubblewrap 같은 프로세스 샌드박스를 덧댈 수 있습니다(§1.2). 런타임 선택은 격리 요구사항으로 하고, 성능은 이 두 가지를 먼저 해결하세요([gpu-bubble-diagnosis.md](bottlenecks/gpu-bubble-diagnosis.md)).

---

## 8. 이 저장소에서 측정하지 않은 다른 샌드박스

위에서 측정한 것(runc · runc + userns · gVisor · Kata-QEMU / Firecracker / Cloud Hypervisor · Nitro Sandbox · bubblewrap) 외에도 선택지가 있습니다. 아래 표에서 **(측정함)** 으로 표시한 것은 이후 측정해 본문에 옮겼습니다. **Kubernetes 에서 RuntimeClass 로 노출되는 것이면 OpenSandbox 의 `secure_runtime`·Pool 템플릿에 그대로 붙일 수 있고**, 그렇지 않은 것은 별도 오케스트레이션이 필요합니다.

### 8.1 Kubernetes RuntimeClass 로 바로 쓸 수 있는 것

| 종류 | 예 | 격리 방식 | RL 샌드박스 관점 장점 | 제한사항 |
| :--- | :--- | :--- | :--- | :--- |
| Kata 의 다른 VMM | **Cloud Hypervisor (측정함 → §3)**, Dragonball(Kata runtime-rs 내장), StratoVirt | MicroVM (KVM) | Cloud Hypervisor 는 Firecracker 처럼 가볍고 Rust 기반이면서 virtio-fs·핫플러그 지원 → devmapper 없이 쓸 수 있음 | `.metal` 필요(KVM). kata-deploy 의 `shims` 에 추가하면 됨 |
| 기밀 컨테이너 (CoCo) | Kata + AMD SEV-SNP / Intel TDX, Nitro 의 `confidential-sandbox` | MicroVM + **메모리 암호화·원격 증명** | 호스트(클라우드 운영자 포함)도 샌드박스 메모리를 볼 수 없음. 모델 가중치·비공개 데이터를 샌드박스에 넣어야 할 때 | 기동이 더 느리고 지원 하드웨어·인스턴스가 제한됨. 디버깅 어려움 |
| runc + 사용자 네임스페이스 **(측정함 → §1.1)** | `hostUsers: false` (Kubernetes) | 컨테이너 루트 = 호스트 비특권 사용자 | 설정 한 줄로 탈출 시 피해를 크게 줄임. 성능 손실 없음 | 커널 공유는 그대로 (커널 취약점 자체는 막지 못함) |
| 다른 OCI 런타임 | crun, youki | runc 와 동일 (네임스페이스·cgroup) | 기동이 약간 빠르고 메모리 적음 | **격리 수준은 runc 와 같음** — 보안 강화 수단이 아님 |
| 시스템 컨테이너 | Sysbox | 사용자 네임스페이스 + 가상화된 /proc·/sys | 컨테이너 안에서 Docker·systemd 를 비특권으로 실행 (Docker-in-Docker 가 필요한 빌드·테스트 환경) | 커널 공유. VM 수준 격리 아님 |
| WebAssembly | runwasi(containerd-shim-wasmtime / wasmedge), SpinKube | Wasm 런타임의 메모리·기능(WASI) 샌드박스 | **기동 ms 단위**, 메모리 매우 작음, 언어 수준에서 syscall 자체가 없음 | 대상 코드가 Wasm 으로 컴파일 가능해야 함. 임의의 Python 패키지·네이티브 확장·게임 엔진 바이너리는 대부분 불가 |

### 8.2 Kubernetes 런타임이 아닌 것 (별도 오케스트레이션)

| 종류 | 예 | 특징 | RL 에서의 의미 |
| :--- | :--- | :--- | :--- |
| Firecracker 직접 제어 | firecracker-containerd, 자체 VMM 관리 서비스 | **VM 스냅샷 복원으로 수십 ~ 수백 ms 기동**, 메모리 복제(CoW) | 무거운 게임 환경을 초기화된 상태로 스냅샷해 두고 에피소드마다 복원하는 패턴이 가능. 대신 스케줄링·네트워크·이미지 관리를 직접 만들어야 함. AWS Lambda·Fargate 의 기반 기술 |
| 프로세스 수준 샌드박스 | nsjail, **bubblewrap (측정함 → §1.2)**, firejail, seccomp-bpf, Landlock | 하나의 컨테이너/VM 안에서 롤아웃마다 프로세스를 격리 | **한 샌드박스 안에서 여러 롤아웃을 격리 실행** → 세션 재사용과 결합해 할당 비용 없이 롤아웃 간 격리를 확보. 코드 채점(online judge) 시스템에서 널리 쓰는 방식. 바깥 격리(gVisor·VM)와 함께 쓰는 2중 방어로 적합 |
| 유니커널 | Unikraft, Nanos | 애플리케이션 + 최소 커널을 단일 VM 이미지로 | 기동이 매우 빠르고 공격 표면이 작음. 범용 리눅스 도구 체인이 동작하지 않아 코드 실행 RL 에는 부적합한 경우가 많음 |
| Nitro Enclaves | AWS Nitro Enclaves | 부모 인스턴스에서 CPU·메모리를 떼어 만든 격리 VM, **네트워크·영구 스토리지 없음** (vsock 만) | 비밀 처리·증명용. 일반 코드 실행 샌드박스로는 부적합 (Nitro Sandbox 와 다른 기능) |
| 관리형 코드 실행 서비스 | Amazon Bedrock AgentCore Code Interpreter, 상용 코드 샌드박스 API | 서비스가 격리·수명 관리를 대신함 | 운영 부담이 없지만 동시성·지연·비용·이미지 커스터마이즈에 서비스 한도가 있음. 수천 개 동시 롤아웃·같은 AZ 직접 통신이 필요한 대규모 RL 에서는 한도와 네트워크 경로를 먼저 확인 |

### 8.3 오케스트레이션 계층 (런타임이 아님)

| 이름 | 역할 |
| :--- | :--- |
| OpenSandbox (이 저장소) | 샌드박스 생명주기 API + 웜 풀(Pool CR: Custom Resource, 쿠버네티스 사용자 정의 리소스) + execd. 아래 런타임은 RuntimeClass 로 선택 |
| Kubernetes SIG Apps `agent-sandbox` | 에이전트 샌드박스용 표준 CRD(Sandbox, 웜 풀). OpenSandbox 도 백엔드로 지원 |

이들은 "어떤 격리 기술로 실행하느냐"가 아니라 "샌드박스를 어떻게 만들고 할당하느냐"를 담당합니다. 런타임 선택(§1 ~ §5, §8.1)과 독립적으로 고를 수 있습니다.

---

## 9. 노드 유형별 배치 — 왜 gVisor·Kata 는 관리형, Nitro 는 Auto Mode 인가

이 저장소는 한 클러스터에서 **관리형 노드 그룹**(gVisor·Kata·runc·GPU)과 **EKS Auto Mode NodePool**(Nitro Sandbox)을 함께 씁니다. 이렇게 나눈 이유는 "할 수 있는가"의 차이입니다.

| | 관리형 노드 그룹 | Auto Mode |
| :--- | :--- | :--- |
| **gVisor / Kata** | ✅ 이 저장소 구성 | ❌ **사실상 불가** |
| **EC2 Nitro Sandbox** | △ 가능하지만 준비 작업이 큼 (직접 시도하지 않음) | ✅ 이 저장소 구성 (기본 내장) |

### 9.1 gVisor·Kata 를 Auto Mode 에 올릴 수 없는 이유

gVisor·Kata 는 **노드 OS 를 직접 고쳐야** 설치됩니다. 이 저장소의 설치 DaemonSet(`src/infra/runtimes/`)이 하는 일:

1. 호스트에 런타임 바이너리 복사 (`runsc`, `containerd-shim-kata-v2`, 게스트 커널 이미지)
2. `/etc/containerd/config.toml` 에 런타임 핸들러 추가 후 containerd 재시작
3. (Kata-FC) devmapper thin-pool 생성 + containerd 스냅샷터 설정 변경

Auto Mode 노드는 AWS 가 관리하는 잠긴 Bottlerocket 이라 이것이 막혀 있습니다.

- 루트 파일시스템 읽기 전용 + SELinux 강제 — 이 클러스터에서 Auto Mode 노드의 `/etc/containerd` 는 **읽기조차 Permission denied** 였습니다([soci-benchmark.md](soci-benchmark.md) §2).
- SSH·SSM 접속, 커스텀 AMI, 사용자 데이터(user data) 사용 불가
- NodeClass 에 런타임을 추가하는 필드가 없음 (바꿀 수 있는 것은 스토리지·네트워크·보안 그룹 등 정해진 항목뿐)

Kata 는 여기에 `/dev/kvm`(베어메탈)까지 필요합니다. 그래서 gVisor·Kata 는 노드를 자유롭게 구성할 수 있는 **관리형 노드 그룹**(또는 커스텀 AMI 의 자체 관리 노드 / 자체 설치 Karpenter)에 둡니다.

### 9.2 Nitro Sandbox 를 Auto Mode 로 둔 이유

Nitro Sandbox 는 반대로 **AWS 가 노드 이미지에 넣어 둔 기능**입니다.

- 파드에 `runtimeClassName: isolated-sandbox` 만 지정하면 됩니다. 이 RuntimeClass 의 nodeSelector(`eks.amazonaws.com/nitro-sandbox=true`)를 보고 Auto Mode 가 Nitro Sandbox 가 준비된 노드를 띄웁니다.
- 사용자가 할 일은 NodePool 정의 하나입니다([`src/infra/runtimes/nitro-nodepool.yaml`](src/infra/runtimes/nitro-nodepool.yaml)).
- 관리형 노드 그룹에서 쓰려면 Nitro Sandbox 구성요소가 들어간 **커스텀 AMI** 와 **Nitro Enclaves 를 켠 launch template** 을 직접 준비해야 합니다(문서 기준, 이 저장소에서는 시도하지 않음). 런타임 비교가 목적이라 가장 간단한 Auto Mode 를 택했습니다.

### 9.3 운영 관점 차이

| 항목 | gVisor·Kata (관리형) | Nitro Sandbox (Auto Mode) |
| :--- | :--- | :--- |
| 런타임 설치·업그레이드 | 직접 (DaemonSet·Helm, 버전 고정 필요) | AWS 관리 |
| 노드 OS 패치 | 직접 (AMI 업데이트, 노드 그룹 롤링) | AWS 관리 (노드 자동 교체) |
| 세부 튜닝 | 자유 (containerd·커널·스토리지) | NodeClass 항목 범위 안에서만 |
| 스케일링 | 노드 그룹 크기 조정 / Cluster Autoscaler / 자체 Karpenter | NodePool 로 자동 |

### 9.4 같은 클러스터에서 공존시킬 때 주의점

1. **파드 배치를 라벨·taint 로 고정**합니다. nodeSelector 가 없는 파드는 양쪽 어디로든 갈 수 있고, 관리형 노드가 꽉 차면 Auto Mode 내장 `general-purpose` 풀이 노드를 새로 띄울 수 있습니다. 이 저장소는 모든 파드를 `role` / `sandbox-class` 라벨과 `sandbox=true` taint 로 고정했습니다.
2. **애드온·DaemonSet 이 갈립니다.** `aws-node`(VPC CNI)·`kube-proxy` DaemonSet 은 `eks.amazonaws.com/compute-type NotIn auto` 로 Auto Mode 노드를 피하고, Auto Mode 노드는 이 기능을 자체 내장합니다. 직접 설치하는 DaemonSet(gVisor 설치기, devmapper 등)도 nodeSelector 로 관리형 노드에만 가게 해야 합니다.
3. **스토리지·로드밸런서 컨트롤러가 다릅니다.** Auto Mode 의 EBS 프로비저너(`ebs.csi.eks.amazonaws.com`)는 EBS CSI 애드온(`ebs.csi.aws.com`)과 별개라 StorageClass 를 구분해야 하고, 볼륨을 서로 넘겨 쓸 수 없습니다. 로드밸런서도 Auto Mode 내장 컨트롤러와 AWS Load Balancer Controller 를 클래스로 나눕니다.
4. **Karpenter 를 따로 설치했다면** Auto Mode 와 같은 파드를 동시에 프로비저닝하지 않도록 NodePool 을 분리합니다.
5. **IAM**: Auto Mode 노드는 별도 노드 역할(이 클러스터는 eksctl 이 만든 `…AutoModeNodeRole…`)을 씁니다. 관리형 노드 그룹 역할에 붙인 정책이 Auto Mode 노드에는 적용되지 않습니다.
