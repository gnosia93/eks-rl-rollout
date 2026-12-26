# OpenSandbox 아키텍처

OpenSandbox 자체가 어떻게 나뉘어 있고 요청이 어떤 경로로 흐르는지 정리한 문서입니다.
EKS 배포와 RL 적용 방법은 [OpenSandbox 아키텍처 및 EKS RL 적용 가이드](../opensandbox-eks-rl-guide.md) 를 보세요.

> **출처** (2026-12 기준 `main` 브랜치)
> - [alibaba/OpenSandbox README](https://github.com/alibaba/OpenSandbox)
> - [docs/architecture/index.md](https://github.com/alibaba/OpenSandbox/blob/main/docs/architecture/index.md)
> - [docs/architecture/control-plane/operator.md](https://github.com/alibaba/OpenSandbox/blob/main/docs/architecture/control-plane/operator.md)
>
> 이 저장소의 측정은 OpenSandbox **1.3.1** 로 했습니다. 아래 내용 중 일부(Fast Sandbox, Credential Vault 등)는 그 이후 버전 문서 기준이라 1.3.1 에는 없을 수 있습니다.

---

## 1. 한눈에 보기

OpenSandbox 는 다음 다섯 덩어리로 이루어집니다.

1. 클라이언트: SDK, CLI, MCP, 콘솔
2. OpenAPI 프로토콜
3. 생명주기 서버(제어 평면) 1개
4. 교체 가능한 런타임 백엔드: Docker, Kubernetes, Fast Sandbox
5. 샌드박스 안팎의 데이터 평면 컴포넌트: `execd`, Ingress, Egress

핵심 설계는 **트래픽을 세 갈래로 나누는 것**입니다. 생성·삭제 같은 관리 트래픽은 서버를 거칩니다. 명령 실행과 파일 전송 같은 실행 트래픽은 **서버를 거치지 않고** 샌드박스로 바로 갑니다. 그래서 실행 부하가 아무리 커져도 제어 평면이 병목이 되지 않습니다.

![](https://github.com/gnosia93/eks-rl-rollout/blob/main/images/opensandbox-arch.jpg)

> [!TIP]
> #### Fast Sandbox 요약
> - **정체**: 별도 제품이 아니라 OpenSandbox 런타임 백엔드 중 하나입니다. Kubernetes 위에서 돌고, EKS 에도 올릴 수 있습니다.
>   - 본체는 외부 fast-sandbox 프로젝트의 특정 커밋을 고정해 가져옵니다.
>   - 1.3.1 Helm 차트에 `fast-sandbox` 하위 차트로 들어 있고, 기본값은 꺼짐입니다.
>   - 이 저장소는 설치하지 않았습니다.
> - **구조**: 미리 띄워 둔 **Fastlet 파드 하나 안에 Firecracker microVM 을 여러 개**(문서상 최대 800개) 배치합니다.
>   - 샌드박스마다 K8s 파드를 스케줄링하지 않아서 apiserver 부하가 없습니다.
>   - Kata-FC 는 VM 하나마다 파드 하나라는 점이 다릅니다.
>   - CRD 는 `sandbox.fast.io`, 배치는 FastPath gRPC 가 맡습니다.
> - **성능 (OpenSandbox 벤치마크 기준)**: `release-1.3.0-rc.4`, 알리바바 클라우드 ACK 베어메탈 2대, 템플릿·Fastlet 사전 준비 조건입니다.
>   - 생성 API 응답(`t_api_ack`) P50 65.3 ms, `execd` 첫 응답(`t_first_ping`) P50 76.0 ms
>   - 동시 생성 32개 이상에서는 HTTP 429 실패가 많았습니다.
>   - 이 저장소의 T2(claim, 0.26 ~ 0.42초)와 비교할 대상은 `t_first_ping` 입니다.
> - **EKS 요구사항**:
>   - KVM 노드(`c7i.metal-24xl` 같은 베어메탈 또는 중첩 가상화), `/dev/kvm`·`/dev/net/tun`
>   - 커널 5.10 이상, cgroup v2, XFS `reflink=1` 상태 디렉토리
>   - 컴패니언 이미지 직접 빌드(`build-fast-sandbox.sh`)와 레지스트리 Secret
> - **검토 시점**: 롤아웃마다 새 VM 수준 격리가 필요한데, 파드 생성 지연과 apiserver 부하가 병목일 때 검토합니다.

| 트래픽 | 경로 | 하는 일 |
| :--- | :--- | :--- |
| ① 생명주기 관리 | 클라이언트 → Lifecycle Server → 런타임 | 생성, 조회, 연장, 일시정지·재개, 스냅샷, 삭제 |
| ② 실행·서비스 접근 | 클라이언트 → (Ingress 또는 호스트 포트) → `execd`·앱 포트 | 명령 스트리밍, 파일 API, PTY, Jupyter, 앱 포트 |
| ③ 아웃바운드 제어 | 워크로드 → Egress → 외부 | DNS·nftables 정책 적용, 자격 증명 주입 |

---

## 2. 구성 요소

### 2.1 클라이언트

| 구성 요소 | 패키지 | 용도 |
| :--- | :--- | :--- |
| Python SDK | `opensandbox` | RL 학습 코드에서 주로 사용 |
| JS/TS SDK | `@alibaba-group/opensandbox` | |
| Java/Kotlin SDK | `com.alibaba.opensandbox:sandbox` | |
| C#/.NET SDK | `Alibaba.OpenSandbox` | |
| Go SDK | | |
| Code Interpreter SDK | | 코드 인터프리터 전용 헬퍼 |
| CLI | `osb` (`opensandbox-cli`) | 수동 조작, 디버깅 |
| MCP 서버 | `opensandbox-mcp` | MCP 클라이언트에 샌드박스 생성, 명령 실행, 파일 조작을 도구로 제공 |
| Developer Console | | 웹 UI + BFF (선택) |

SDK 는 OpenAPI 스펙으로 생성한 클라이언트 위에 손으로 짠 헬퍼(준비 완료 대기, 웜 클라이언트 풀 등)를 얹은 구조입니다. 웜 클라이언트 풀은 여러 프로세스가 나눠 쓸 수 있도록 Redis 로 조율하는 기능도 있습니다.

### 2.2 프로토콜 (`specs/`)

모든 동작은 OpenAPI 스펙이 먼저 정의합니다(contract-first). 스펙은 네 가지입니다.

- 생명주기 API
- 진단 API
- `execd` 실행 API
- Egress 정책·Vault API

이 스펙만 구현하면 **직접 만든 런타임도 붙일 수 있습니다**.

### 2.3 Lifecycle Server (제어 평면)

`opensandbox-server` 는 FastAPI 서비스이고 `~/.sandbox.toml` 로 설정합니다(`init-config` 로 생성). 서버가 맡는 일은 네 가지입니다.

- 인증 (API 키)
- 멀티테넌트 범위 지정
- 엔드포인트 정보 생성
- 스냅샷·템플릿 메타데이터 관리

서버는 런타임 내부 구현과 분리되어 있습니다. 중요한 원칙이 하나 더 있는데, **샌드박스의 현재 상태를 DB 에 따로 저장하지 않습니다**. Docker 컨테이너, K8s CR(Custom Resource, 쿠버네티스 사용자 정의 리소스), microVM 같은 런타임 리소스가 곧 상태의 원본입니다. DB(SQLite 또는 PostgreSQL)에는 스냅샷과 템플릿 정보만 들어갑니다.

### 2.4 런타임 백엔드

어느 백엔드를 쓰든 생명주기 API 는 하나로 같습니다.

| 백엔드 | 설정 / 선택 방법 | 동작 방식 |
| :--- | :--- | :--- |
| **Docker** | `runtime.type = "docker"` | Docker Engine API 를 직접 호출합니다. 서버 시작 시 `execd` 를 준비해 두고, 샌드박스 포트는 호스트에 매핑된 `execd` 리버스 프록시 포트 하나로 묶어 내보냅니다. `networkPolicy` 가 있으면 네트워크 네임스페이스를 공유하는 egress 컨테이너를 붙입니다. 스냅샷은 로컬 OCI 이미지 commit 으로 만듭니다. |
| **Kubernetes** | `image` / `snapshotId` 로 생성 | 파드 생명주기를 워크로드 제공자에게 맡깁니다. 기본값은 `batchsandbox`(OpenSandbox 자체 컨트롤러, `Pool` 웜 풀, 레지스트리 기반 스냅샷)이고, `agent-sandbox` 를 쓸 수도 있습니다. Egress 는 `NET_ADMIN` 권한 사이드카로 붙고, 인바운드는 Ingress Gateway 를 거칩니다. |
| **Fast Sandbox** | `templateId` 로 생성, ID 가 `fsb-` 로 시작 | `CompositeSandboxService` 가 요청을 `FastSandboxService` 로 보냅니다. `FastSandboxService` 는 FastPath gRPC 로 미리 띄워 둔 **Fastlet** 파드 안에 Firecracker microVM 을 배치합니다. 샌드박스마다 K8s 파드를 스케줄링하지 않으며, OpenSandbox 벤치마크(`release-1.3.0-rc.4`, 알리바바 클라우드 ACK 베어메탈 2대, 템플릿·Fastlet 사전 준비) 기준으로 생성 API 응답(`t_api_ack`) P50 65.3 ms, `execd` 첫 응답까지(`t_first_ping`) P50 76.0 ms 이고, Fastlet 하나당 microVM 은 최대 800개입니다. 동시 생성 32개 이상에서는 HTTP 429 실패가 많았습니다. 이 저장소의 T2(claim)는 `execd` 준비까지 기다리므로 비교 대상은 `t_first_ping` 입니다. 디스크는 OverlayBD 를 씁니다. |

격리 수준은 컨테이너 런타임으로 고릅니다. 일반 컨테이너(`runc`) 외에 gVisor, Kata, Firecracker, 기밀 컴퓨팅용 PeerPods 를 쓸 수 있습니다. 런타임별 비교는 [sandbox-runtimes.md](../sandbox-runtimes.md) 에 있습니다.

### 2.5 Kubernetes Operator (`kubernetes/`)

Kubebuilder 형태의 Go 오퍼레이터이고, API 그룹은 `sandbox` / `v1alpha1` 입니다. 리컨사일러 세 개가 레이블과 어노테이션만으로 서로 조율합니다.

| 리컨사일러 | 책임 |
| :--- | :--- |
| `BatchSandboxReconciler` | 샌드박스 생명주기. 전용 파드를 만들거나 웜 파드를 가져오고, 태스크를 보내고, `expireTime` 을 지키고, pause/resume 을 처리합니다. |
| `PoolReconciler` | 웜 용량 유지. 대기 중인 샌드박스에 파드를 배정하고, 스케일 속도를 조절하고, 템플릿 리비전을 롤아웃하고, 반납된 파드를 재활용합니다. |
| `SandboxSnapshotReconciler` | 노드 로컬 commit `Job` 을 띄워 컨테이너 rootfs(선택적으로 QEMU VM 상태)를 OCI 레지스트리에 스냅샷합니다. |

**`BatchSandbox`** (샌드박스 묶음)

- `replicas`: 만들 샌드박스 수 (기본 1)
- 생성 방식: Pod `template`(+ 레플리카별 `shardPatches`) 또는 `poolRef` 로 웜 `Pool` 에서 가져오기
- `expireTime`: 절대 시각으로 지정하는 삭제 시점
- `pause: true|false`: 스냅샷 기반 일시정지·재개 (단일 레플리카만 가능)
- `taskTemplate` / `shardTaskPatches`: 파드 안 태스크 실행기가 돌릴 작업. `preStart`/`postStop` 훅이 있고, 끝난 뒤 파드를 유지(`Retain`)할지 반납(`Release`)할지 정합니다.
- 상태: `Pending` → `Succeed` / `Pausing` → `Paused` → `Resuming` / `Completed` / `Failed`. 인프라 상태와 태스크 실행 카운터는 따로 기록합니다.

**`Pool`** (웜 풀). 스케줄링, kubelet 승인, 이미지 pull 같은 콜드 스타트 비용을 없애기 위한 리소스입니다.

| 필드 | 의미 |
| :--- | :--- |
| `bufferMin` .. `bufferMax` | 아직 배정되지 않았고 `Running`·`Ready` 상태인 파드 수의 범위 |
| `poolMin` .. `poolMax` | 풀이 가진 전체 파드 수(사용 중, 시작 중, 배정됨 포함)의 범위 |
| `maxUnavailable` | 스케일링과 템플릿 롤아웃 속도 제한 |
| `recycleStrategy` | 반납된 파드 처리 방식. `Delete`(새 파드로 교체, 기본값), `Restart`(제자리 재시작), `Noop`(그대로 재사용) |

**`SandboxSnapshot`**. 실행 중인 `BatchSandbox` 를 대상으로 하며, pause/resume 과 공개 스냅샷 양쪽에 쓰입니다. 형식은 두 가지입니다.

- `rootfs-v1`: 컨테이너의 쓰기 가능한 rootfs
- `qemu-v1`: 게스트 메모리와 디바이스 상태

```mermaid
sequenceDiagram
    participant S as Lifecycle Server
    participant BS as BatchSandbox CR
    participant BR as BatchSandboxReconciler
    participant PR as PoolReconciler
    participant P as Pool (웜 파드)

    S->>BS: 생성 (poolRef 지정)
    BR->>PR: 파드 배정 요청 (레이블/어노테이션)
    PR->>P: 버퍼 파드 하나 배정
    PR-->>BS: sandbox.opensandbox.io/alloc-status 기록
    BR->>P: 태스크 계약으로 entrypoint/env 주입
    PR->>P: 백그라운드로 버퍼 다시 채움
```

**웜 풀의 제약.** 풀의 파드는 요청이 오기 전에 이미 떠 있습니다. 그래서 요청마다 다른 `entrypoint`·`env` 는 파드 스펙을 바꾸지 못하고, 배정 후 태스크 계약으로 주입합니다. 커스텀 `volumes` 나 `networkPolicy` 사이드카처럼 파드 스펙에 들어가야 하는 설정은 **`Pool` 템플릿에 미리** 넣어 두어야 합니다.

**Pause 흐름.** 원래 노드에 commit `Job` 이 뜨고, 스냅샷이 `Succeed` 가 되면 파드를 반납해 컴퓨트와 풀 슬롯을 비웁니다. Resume 하면 commit 된 이미지로 파드를 다시 만들고, 샌드박스 ID 는 그대로 유지됩니다.

### 2.6 샌드박스 데이터 평면

| 구성 요소 | 포트 | 역할 |
| :--- | :--- | :--- |
| `execd` | `44772` | 샌드박스 안에서 도는 실행 데몬. 명령 스트리밍, 파일 API, 세션, PTY, Jupyter(선택)를 제공합니다. 기본으로 init 모드로 켜지고, 권한 축소와 격리 세션은 선택해서 켭니다. |
| Egress | `18080` | 아웃바운드 정책을 적용합니다. 컨테이너는 샌드박스마다 사이드카 하나, microVM 은 Fastlet 마다 공유 프로세스 하나입니다. |
| Node Agent | | 노드 단위로 로그·감사 기록을 영구 수집합니다. |

### 2.7 네트워크와 보안

- **Ingress Gateway**: 서명된 라우트 토큰으로 인바운드 트래픽을 샌드박스에 라우팅합니다. Docker 는 대신 호스트 포트 매핑을 씁니다.
- **Egress**: FQDN, CIDR, 포트 단위로 필터링합니다. 플랫폼 공통 규칙(`deny.always`, `allow.always`, 포트 상한)이 먼저 적용되고, 그 위에 샌드박스별 규칙이 적용됩니다. Forward 모드로 상위 프록시에 넘길 수도 있습니다.
- **Credential Vault**: 지정한 호스트로 가는 TLS 를 Egress 에서 종료하고 인증 헤더를 붙입니다. **API 키가 샌드박스 안에 들어가지 않습니다.**
- **유휴 자동 일시정지**: 쓰지 않는 샌드박스를 멈춰 두었다가 접근이 오면 깨웁니다.
- **Fail-closed**: API 키 누락, 허용되지 않은 bind mount, 초기화되지 않은 egress 규칙, 검증되지 않은 네임스페이스 같은 경우 열어 두지 않고 바로 실패시킵니다.

---

## 3. 요청 흐름: 생성부터 삭제까지

```mermaid
sequenceDiagram
    participant C as 클라이언트 (SDK)
    participant S as Lifecycle Server
    participant R as 런타임 백엔드
    participant G as Ingress Gateway
    participant E as execd (샌드박스 안)

    C->>S: POST /v1/sandboxes (image | snapshotId | templateId, 리소스, TTL, networkPolicy)
    S->>S: 가드레일 검사
    S->>R: 컨테이너 / CR / microVM 배치 생성
    S-->>C: Pending (비동기 반환)
    C->>S: 폴링 또는 준비 완료 헬퍼로 대기
    S-->>C: Running + execd 헬스체크 통과
    C->>S: GET /v1/sandboxes/{id}/endpoints/44772
    S-->>C: 엔드포인트 + 헤더 (OpenSandbox-Ingress-To, X-EXECD-ACCESS-TOKEN)
    C->>G: 명령 실행 / 파일 업로드 (SSE, WebSocket)
    G->>E: 전달 (Lifecycle Server 거치지 않음)
    E-->>C: stdout / stderr 스트림
    C->>S: DELETE (또는 expiresAt 만료)
```

1. **생성 요청**: `POST /v1/sandboxes` 에 `image`, `snapshotId`, `templateId` 중 하나와 리소스 한도, TTL, 볼륨, `networkPolicy` 를 넣어 보냅니다.
2. **비동기 생성**: 서버는 가드레일을 검사한 뒤 런타임에 생성을 맡기고 바로 `Pending` 을 돌려줍니다.
3. **준비 대기**: `Running` 상태가 되고 `execd` 헬스체크가 통과하면 쓸 수 있습니다.
4. **엔드포인트 조회**: `GET /v1/sandboxes/{sandboxId}/endpoints/{port}` 로 주소와 접근 헤더를 받습니다. 포트는 `execd` 44772, Egress 18080, 또는 앱 포트입니다.
5. **실행**: 이후 실행 트래픽은 Lifecycle Server 를 거치지 않고 샌드박스로 바로 갑니다.
6. **수명 관리**: 샌드박스마다 절대 시각 `expiresAt` 이 있습니다. 명시적으로 연장하거나, 접근할 때 자동 연장(Renew-on-Access)할 수 있습니다. Pause/Resume 과 스냅샷으로 상태를 남긴 채 컴퓨트를 비울 수 있습니다.

---

## 4. 설계 원칙

| 원칙 | 내용 |
| :--- | :--- |
| Contract-first | 동작은 OpenAPI 스펙이 정의하고, SDK 는 생성 코드 위에 헬퍼를 얹습니다. |
| 관심사 분리 | 제어 평면은 리소스와 테넌시만 맡고, 데이터 경로는 `execd`·Ingress·Egress 가 맡습니다. |
| 통일된 API | 모든 런타임이 같은 API 를 쓰고, 실행은 각 런타임의 고유 방식을 씁니다. |
| 런타임 리소스가 상태의 원본 | 현재 상태를 DB 에 복제하지 않습니다. |
| Fail-closed | 보안 설정이 빠지면 열어 두지 않고 실패시킵니다. |

---

## 5. 이 저장소(RL 롤아웃) 관점에서 볼 점

- **이 저장소는 Ingress Gateway 를 쓰지 않고 파드 IP 로 `execd` 에 직접 붙습니다.** 트래픽 경로는 둘로 나뉩니다.
  - 생성·삭제·엔드포인트 조회는 K8s Service `opensandbox-<profile>.opensandbox-system.svc:80`, 즉 Lifecycle Server 로 갑니다.
  - 명령 실행·파일 전송은 샌드박스 **파드 IP:44772** 로 갑니다.

  이렇게 되는 이유는 세 가지입니다.
  - `03-install-opensandbox.sh` 가 Ingress Gateway 를 설치하지 않고, 서버 설정(`render.sh`)에도 `[ingress]` 가 없습니다.
  - 그래서 1.3.1 서버의 `batchsandbox_provider.get_endpoint_info()` 는 Ingress 주소 대신 파드 IP 를 돌려줍니다.
  - SDK 의 `use_server_proxy` 기본값이 `False` 이고, 이 저장소 코드도 켜지 않습니다. 따라서 서버 프록시도 거치지 않습니다.

  결과적으로 GPU 노드의 드라이버 파드가 VPC CNI 네트워크로 샌드박스 파드에 바로 붙습니다. [bottleneck-solutions.md](../bottlenecks/bottleneck-solutions.md) 의 "Direct Pod IP" 구성과 같습니다. 단, 클러스터 밖에서 붙어야 한다면 Ingress Gateway(또는 Internal NLB)가 필요합니다.
- **실행 트래픽은 kube-apiserver 를 거치지 않습니다.** 일반적인 샌드박스 플랫폼처럼 실행 트래픽은 샌드박스 안 `execd` 로 바로 갑니다. `kubectl exec` 처럼 kube-apiserver 를 거치지 않으므로, 동시 실행이 늘어도 제어 평면은 부담을 받지 않습니다. 실제 병목은 롤아웃마다 claim/kill 을 반복해 웜 풀이 고갈되는 것(T2 p99 18 ~ 26초)과 샌드박스 안 디스크 I/O 에서 생겼습니다. 자세한 내용은 [key-findings.md](../key-findings.md) 에 있습니다.
- **웜 풀은 `Pool` CR 입니다.** 이 저장소의 측정도 프로파일마다 서버 하나에 `Pool` CR 하나를 썼습니다. tmpfs `/tmp` 같은 파드 스펙 변경은 `Pool` 템플릿에 넣어야 합니다(2.5 의 웜 풀 제약 참고).
- **`recycleStrategy` 가 재사용 비용을 정합니다.** 기본값 `Delete` 는 반납할 때마다 파드를 새로 만듭니다. 롤아웃 사이 격리가 덜 엄격해도 된다면 `Restart`·`Noop` 이나 SDK 쪽 세션 재사용이 훨씬 쌉니다.
- **Fast Sandbox 는 생성 지연을 다른 차원으로 줄입니다.** 샌드박스마다 파드를 스케줄링하지 않고 Fastlet 안에 microVM 을 배치하므로, 롤아웃마다 샌드박스를 새로 만들어야 하는 강한 격리 요구가 있을 때 검토할 만합니다. 단, 이 저장소에서는 측정하지 않았습니다.

### 5.1 장애 감지와 복구 (`reuse` 모드)

샌드박스를 오래 재사용하면 실행 도중 파드가 죽는 경우를 처리해야 합니다. 핵심은 **사용자 코드의 실패**와 **인프라 장애**를 구분하는 것입니다. 앞의 것은 보상 0 으로 학습에 넣고, 뒤의 것은 복구한 뒤 다시 실행합니다.

**OpenSandbox 가 제공하는 장치 (1.3.1 소스 기준)**

| 장치 | 동작 | 위치 |
| :--- | :--- | :--- |
| `execd` SSE ping | 명령이 실행되는 동안 결과 스트림에 **3초마다 ping** 을 보냅니다. 출력이 없는 긴 명령도 스트림이 살아 있음을 알립니다. | `components/execd/pkg/web/controller/sse.go` (`ssePingInterval`) |
| SDK 스트림 읽기 타임아웃 | 스트림에 아무 데이터(ping 포함)도 오지 않는 시간이 `max(request_timeout, 30초)` 를 넘으면 `ReadTimeout` 을 냅니다. | SDK `transport/__init__.py` (`sse_timeout`) |
| SDK 연결 타임아웃 | TCP 연결이 `request_timeout` 안에 안 되면 실패합니다. | 같은 곳 |

즉 별도로 개발하지 않아도 **작업 길이와 상관없는 핫빗**이 있습니다. 다만 이 저장소는 `ConnectionConfig(request_timeout=300초)` 를 써서 ping 공백 허용과 연결 대기가 모두 300초가 됩니다. 그래서 SDK 만으로는 장애를 늦게 알아채고, 아래의 실행 상한을 따로 둡니다.

**실패 종류별 처리**

| 상황 | `execd` | 클라이언트가 받는 것 | 이 저장소의 처리 |
| :--- | :--- | :--- | :--- |
| 사용자 코드 실패 (예외, segfault, 자기 프로세스만 OOM, 테스트 실패) | 살아 있음 | 명령 정상 종료 + 0 이 아닌 종료 코드 | **보상 0** (학습에 포함) |
| 사용자 코드가 실행 제한을 넘김 (무한 루프 등) | 살아 있음 | 래퍼의 `timeout` 이 끊음 → 명령 정상 종료 | **보상 0** |
| 파드 삭제·노드 장애·네트워크 단절 | 없음 / 닿지 않음 | 연결 실패, ping 끊김, 응답 없음 | 복구 후 재실행 |
| `execd` 프로세스만 종료 | 없음 | 연결 거부 | 복구 후 재실행 |

**복구 흐름** (`src/rl/grpo_sandbox.py` 의 `_one_reuse()`)

1. **실행 상한으로 감지**: 실행 요청을 `asyncio.wait_for(..., timeout=exec_timeout + 15)` 로 감쌉니다. 사용자 코드는 샌드박스 안에서 `exec_timeout`(기본 10초) 에 끊기므로, 그 + 15초 안에 응답이 없으면 인프라 장애로 봅니다. 핫빗이 아니라 **실행 제한에 맞춰 정해지는 전체 응답 상한**이어서, `--exec-timeout` 을 늘리면 함께 늘어납니다.
2. **같은 ID 로 재접속** (최대 10초): `Sandbox.connect(id)` 가 서버에 엔드포인트를 다시 묻습니다. 샌드박스는 살아 있고 접속 정보만 바뀐 경우(파드 IP 변경, `execd` 재시작으로 토큰 변경)에 해결됩니다.
3. **교체**: 재접속이 안 되면 그 ID 를 kill 하고 웜 풀에서 **새 ID** 의 샌드박스를 받습니다. 같은 ID 로 새 파드가 뜨기를 기다리지 않습니다. EKS 테스트에서 지운 파드는 다시 만들어지지 않았습니다.
4. **처음부터 재실행**: 같은 코드를 새 샌드박스에서 다시 실행합니다. 중간부터 이어 가는 것이 아닙니다.
5. 세 번 모두 실패하면 보상을 `None` 으로 기록하고 advantage 계산에서 뺍니다. 교체본은 큐에 돌려 넣어 동시 샌드박스 수 K 를 유지합니다.

EKS 장애 주입 결과(파드 삭제 165초 → 36초, `execd` 종료 4 ~ 11초)는 [bottleneck-solutions.md](../bottlenecks/bottleneck-solutions.md) 의 통합 vs 분리 블록에 있습니다.

> [!WARNING]
> **사용자 코드가 샌드박스 자체를 망가뜨리는 경우는 구분이 애매합니다.** 예를 들어 `kill -9 -1` 로 `execd` 를 죽이거나, 포크 폭탄으로 PID 를 고갈시키거나, 컨테이너 전체를 OOM 으로 만드는 경우입니다. 이 저장소에서는 사용자 코드가 `execd` 와 같은 컨테이너, 같은 root 권한으로 돌아서 이런 일이 가능합니다. `--jail bwrap` 도 PID 네임스페이스는 분리하지 않습니다.
>
> 이때는 핫빗이 끊겨 인프라 장애로 분류되고, 지금 코드는 같은 코드를 새 샌드박스에서 두 번 더 실행한 뒤 "학습에서 제외"로 처리합니다. 그 결과 두 가지 문제가 생깁니다.
> - 교체할 때마다 웜 풀이 소모됩니다.
> - **보상 해킹 위험이 있습니다.** 실패할 코드라도 샌드박스를 죽이면 0점이 아니라 제외가 되므로, 모델이 그쪽으로 학습될 수 있습니다.
>
> 대응 방법은 두 가지이고, 둘 다 아직 구현하지 않았습니다.
> - 같은 코드가 서로 다른 샌드박스에서 연속으로 인프라 장애를 내면 코드 탓으로 보고 0점을 줍니다.
> - 사용자 코드를 비특권 사용자로 실행하거나 cgroup·`ulimit` 으로 프로세스 수와 메모리를 제한해, `execd` 를 건드리지 못하게 합니다.

**긴 작업에 쓸 때**: 빌드나 시뮬레이션처럼 한 번 실행이 몇 분 이상이면, 실행 상한 방식은 장애 감지도 그만큼 늦습니다. `request_timeout` 을 30초 정도로 낮추면 SDK 의 ping 감시만으로 작업 길이와 상관없이 약 30초 안에 장애를 잡습니다. 단, `request_timeout` 은 생성(claim) 같은 관리 API 에도 같이 적용되므로, 웜 풀이 고갈돼 claim 이 오래 걸리면 실패할 수 있습니다. 이 조정은 EKS 에서 확인하지 않았습니다.
