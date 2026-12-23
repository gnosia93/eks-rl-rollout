# Post-Training RL 샌드박스 환경의 병목 원인과 해결 방안

Post-training 강화학습(RL) 환경에서 수백 ~ 수천 개의 마이크로 VM 샌드박스를 동시에 실행할 때 GPU Bubble 의 원인과 해결 방안을 정리한 가이드입니다. 어느 구간이 병목인지 먼저 계측하려면 [GPU 유휴 병목 진단 가이드](gpu-bubble-diagnosis.md)를, 이 저장소의 실측 수치는 [benchmark-results.md](../benchmark-results.md)를 참고하세요.

---

## Part 1. 네트워크 병목이 발생하는 5가지 원인

일반 웹 서비스와 달리 RL 롤아웃 워크로드는 **수천 개의 마이크로VM이 동일한 타이밍에 일제히 통신을 시도하는 버스트(Burst) 패턴** 과 **하드웨어 격리 아키텍처 자체의 구조적 제약** 이 겹치면서 병목이 발생합니다.

### 1. 마이크로VM의 가상 네트워크 오버헤드 (`vsock` / `TAP` / `virtio`)
* **원인:** 일반 컨테이너(`runc`)는 호스트 커널의 네트워크 스택을 그대로 공유하지만, Firecracker나 AWS Nitro Sandboxes는 보안 격리를 위해 게스트 VM과 호스트 OS 사이에 가상 통신 통로(`vsock`, `TAP`, `virtio-net`)를 한 겹 더 둡니다.
* **영향:** 멀티턴(Multi-turn) 강화학습처럼 액션 1개 전송 → 게임 상태 1프레임 수신 을 초당 수십 번씩 수천 개 VM이 동시에 주고받으면, 가상 인터페이스의 **초당 패킷 처리(PPS) 한계**와 CPU 인터럽트 부하가 급증해 지연(Latency)이 튑니다.
* **Nitro Sandboxes 제약:** AWS Nitro Sandboxes는 노이즈 방지를 위해 샌드박스당 **기본값으로** 네트워크 대역폭 **100Mbps**, 패킷 처리량 **1,500 pps**, overlay 디스크 **400Mbps(50MBps)** 와 IOPS 상한이 걸려 있어, 데이터 교환이 잦은 시뮬레이터에서는 이 제한이 곧바로 병목이 됩니다. 해제 방법은 Part 2-3 참고.

### 2. 스텝 동기화 버스트(Thundering Herd)와 게이트웨이 집중
* **원인:** RL 학습 스텝이 시작되거나 끝나는 순간, 수천 개의 워커가 동일한 밀리초(ms) 단위로 동시에 요청과 응답을 쏟아냅니다.
* **영향:** 모든 트래픽이 `ALB/NLB` → `OpenSandbox Ingress Gateway` → 각 샌드박스의 `execd`를 거치므로, 소수의 인그레스 게이트웨이 파드에 동시 연결과 스트리밍 응답(로그·상태 데이터)이 몰리면서 **게이트웨이 CPU 포화, 리눅스 소켓 백로그(`somaxconn`) 초과, NAT 포트 고갈**로 인한 패킷 재전송(TCP Retransmission)과 대기 지연이 발생합니다.

### 3. 페이로드 크기 문제 (게임 상태·관측 데이터·빌드 로그)
* **원인:** 텍스트만 오가는 일반 코딩 테스트와 달리, 게임 시뮬레이터 RL에서는 매 턴마다 맵 좌표, 주변 객체 상태, 미니맵 텐서, 혹은 수 MB에 달하는 컴파일·크래시 로그를 샌드박스 밖의 RL 트레이너(GPU 클러스터)로 전송합니다.
* **영향:** 대용량 데이터가 HTTP/JSON 형태로 인그레스 게이트웨이를 통과하면서 네트워크 대역폭뿐만 아니라 양쪽 끝단의 직렬화/역직렬화 CPU 시간까지 잡아먹습니다.

### 4. 클러스터 분리(GPU 클러스터 ↔ CPU EKS)로 인한 통신 지연
* **원인:** B300 같은 대규모 GPU 학습 클러스터와 CPU 샌드박스용 EKS 클러스터를 별도로 분리해 운영할 경우, 두 클러스터 간 트래픽이 VPC 피어링, Transit Gateway, 또는 외부 ALB를 경유하게 됩니다.
* **영향:** 클러스터 경계를 넘나드는 홉(Hop)과 인증·프록시 계층이 추가되고, 특히 가용 영역 간(Cross-AZ) 트래픽이 발생하면 왕복 지연(RTT)이 늘어나고 막대한 데이터 전송 비용까지 발생합니다.

### 5. Kubernetes API 서버 및 `etcd` 병목 (제어 평면 네트워크)
* **원인:** 매 스텝마다 `BatchSandbox`로 1,000개를 생성하고 끝날 때마다 1,000개를 삭제(`kill`)하면 EKS 컨트롤 플레인(`kube-apiserver`, `etcd`)에 초당 수천 건의 파드 생성·상태 변경·삭제 이벤트가 쏟아집니다.
* **영향:** API 서버 응답이 느려지면서 웜 풀(Warm Pool)에서 파드를 바인딩해 주는 속도 자체가 수 초씩 밀리게 됩니다.

---

## Part 2. 네트워크 병목 완화를 위한 아키텍처 최적화 방안

### 1. CPU/GPU 단일 클러스터 통합 및 라우팅 경로 최적화

#### ① GPU/CPU 클러스터 통합 (Single EKS Cluster + Multi-NodePool)
* **문제:** GPU 클러스터와 CPU EKS 클러스터가 분리되어 있으면 클러스터 간 네트워크 게이트웨이·VPC 피어링·크로스 AZ 지연이 구조적으로 발생합니다.
* **해결:** **하나의 EKS 클러스터 안에 B300 GPU 노드 풀과 CPU 샌드박스 노드 풀(AWS Nitro Sandboxes)을 통합 구성**합니다.
  * **Flat Network 직접 통신:** 동일한 AWS VPC CNI 네트워크 평면을 공유하므로 GPU 학습 파드와 CPU 샌드박스 파드가 외부 ALB나 클러스터 간 프록시 없이 **파드 IP로 직접 통신(Direct Pod IP)**할 수 있어 네트워크 왕복 지연(RTT)을 획기적으로 줄일 수 있습니다.
  * **Same-AZ 및 Placement Group 배치:** GPU 노드 풀과 CPU 샌드박스 노드 풀을 **동일 가용 영역(Single-AZ)**에 배치해 Cross-AZ 지연과 데이터 전송 비용을 0으로 만듭니다.
  * **노드 및 보안 격리 필수 조건:**
    * GPU 노드 풀에는 `nvidia.com/gpu=true:NoSchedule` Taint를 걸어 샌드박스 파드가 GPU 노드에 침범하지 못하도록 격리합니다.
    * `NetworkPolicy`를 통해 샌드박스 파드에서 GPU 노드 대역으로의 역방향 접근을 차단합니다.
    * 단일 `kube-apiserver` 부하 방지를 위해 아래 4번의 **세션 재사용(`reset()`)** 패턴을 함께 적용합니다(수만 파드 이상 초대형 팜으로 확장 시에만 CPU 클러스터 분리 검토).

#### ② 외부 ALB 제거 → Direct Pod IP 또는 내부 NLB 전환
* **동일 클러스터 통합 시 (최적):** VPC CNI의 파드 IP 직접 라우팅을 활용해 인그레스 게이트웨이 병목을 우회하고 롤아웃 워커가 샌드박스 파드의 `execd`와 직접 통신합니다.
* **게이트웨이 경유가 필요한 경우:** L7 파싱 오버헤드가 있는 ALB 대신 L4 **Internal NLB**를 앞단에 두고, 뒤단의 `OpenSandbox Ingress Gateway` 파드를 수평 확장(HPA)합니다.

### 2. 인그레스 게이트웨이(`OpenSandbox Ingress Gateway`) 및 커널 튜닝

#### ① 게이트웨이 수평 확장 및 리소스 분리
* 게이트웨이 파드를 일반 샌드박스 워커 노드가 아닌 **전용 시스템 노드 풀(Management Node Group)**에 배치해 시뮬레이터 CPU 부하와 격리합니다.
* 동시 실행 샌드박스 1,000개당 최소 게이트웨이 파드 4 ~ 8개 이상으로 분산 배치하고, Connection Keep-Alive(HTTP/2 또는 gRPC 멀티플렉싱)를 활성화해 매 스텝 TCP 3-way 핸드셰이크 비용을 제거합니다.

#### ② 워커 노드 및 게이트웨이 리눅스 커널 네트워크 파라미터(`sysctl`) 튜닝
DaemonSet 또는 노드 부트스트랩으로 아래 값을 상향 조정합니다.

```bash
# 소켓 수신 대기열 및 동시 연결 한도 확장
net.core.somaxconn = 65535
net.ipv4.tcp_max_syn_backlog = 65535
net.core.netdev_max_backlog = 32768

# 임시 포트(Ephemeral Port) 범위 확장 및 TIME_WAIT 빠른 재사용
net.ipv4.ip_local_port_range = 1024 65535   # 노드에서 Listen 중인 서비스 포트와 겹치지 않는지 확인
net.ipv4.tcp_tw_reuse = 1
net.ipv4.tcp_fin_timeout = 15

# 소켓 송수신 버퍼 크기 상향 (대용량 상태/로그 전송 대비)
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
```

### 3. 마이크로VM 네트워크(AWS Nitro Sandboxes / Firecracker) 병목 해소

#### ① Nitro Sandboxes 기본 대역폭·PPS 제한 확인 및 상향
* **주의점:** AWS Nitro Sandboxes는 샌드박스당 기본 네트워크 대역폭(**100Mbps**), 패킷 처리량(**1,500 pps**), overlay 디스크(**50MBps** + IOPS) 상한이 기본으로 켜져 있습니다.
* **조치:** 멀티턴 게임 RL처럼 초당 수십 회 이상 액션을 주고받거나 디스크를 많이 쓰는 워크로드에서는 파드(웜 풀 템플릿) 어노테이션으로 항목별 상한을 끕니다. 이 저장소의 `SCRATCH=tmpfs` 튜닝 풀이 이 설정을 씁니다(`src/infra/opensandbox/render.sh`).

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
* **밀도 주의:** VM 은 requests 를 물리 코어 단위로 올려 잡습니다(Intel SMT 인스턴스에서 1 vCPU → 2 vCPU). 실측에서 c7i.4xlarge 1대에 샌드박스가 약 15개 들어갔고, 이를 넘는 웜 풀은 Pending 으로 남아 claim 이 `POD_READY_TIMEOUT` 으로 실패했습니다.

#### ② 인스턴스 네트워크 대역폭(ENA) 확보
* 워커 노드에 100개 이상의 마이크로VM이 집적될 경우 노드 자체의 NIC 대역폭이 포화될 수 있으므로, 최소 **25Gbps ~ 100Gbps급 네트워크 대역폭을 지원하는 ENA(Elastic Network Adapter) 인스턴스**(예: `c8g.16xlarge`, `c7i.16xlarge` 이상)를 선택합니다.

### 4. 애플리케이션 및 RL 워크플로우 레벨 통신 최적화

#### ① 세션 재사용(Session Reuse / In-Place Reset) 패턴 도입
* **기존 방식:** 1 에피소드 종료 → `sandbox.kill()` (파드 삭제) → 웜 풀에서 새 파드 바인딩 (K8s API 및 네트워크 재연결 부하 유발)
* **최적화 방식:** 한 번 할당받은 샌드박스를 바로 버리지 않고, **샌드박스 내부 시뮬레이터 프로세스에 `reset()` 명령만 전송해 메모리 상에서 맵/상태를 초기화한 뒤 20 ~ 50 에피소드를 연속 실행**합니다. 단일 클러스터 환경에서 `kube-apiserver` 부하와 네트워크 핸드셰이크를 크게 줄여주는 핵심 기법입니다.
* **실측:** 롤아웃마다 claim/kill 하던 것을 재사용으로 바꾸자 runc 기준 보상 대기 26.9초 → 0.69초, GPU 유휴 73% → 6%, RL 스텝 37.1초 → 11.5초(-69%)가 됐습니다. Nitro Sandbox 에서도 VM 스냅샷은 지원하지 않지만 **같은 샌드박스를 계속 쓰는 재사용은 그대로 가능**합니다.

#### ② 페이로드 경량화 및 대용량 로그 우회
* **바이너리 직렬화:** 매 턴 주고받는 게임 관측 데이터(State)와 액션은 JSON 텍스트 대신 **MessagePack, Protobuf, 또는 압축된 NumPy 바이너리**로 직렬화해 패킷 크기와 직렬화 CPU 시간을 줄입니다.
* **Out-of-Band(대역 외) 로그/리플레이 저장:** 에피소드 전체 리플레이 영상이나 수 MB에 달하는 컴파일·크래시 로그는 OpenSandbox API 응답(Control/Data 채널)으로 실어 나르지 않고, 샌드박스 내부에서 **S3 또는 공유 EFS/FSx로 직접 비동기 업로드**한 뒤 API로는 **보상 스칼라 값(Float)과 S3 경로만 반환**합니다.

---

## Part 3. 네트워크 병목 원인별 해결 매트릭스 및 적용 우선순위 요약

| 병목 원인 | 핵심 해결책 | 적용 난이도 | 기대 효과 |
| :--- | :--- | :--- | :--- |
| **클러스터 분리 · 크로스 AZ 지연 & L7 ALB 큐잉** | **CPU/GPU 단일 EKS 클러스터 통합(노드 풀 분리) · Same-AZ 배치** + **Direct Pod IP / Internal NLB** 전환 | 중간 (인프라 설정) | 클러스터 간 프록시 제거, 네트워크 RTT 최소화 및 Cross-AZ 비용 0원 |
| **K8s API 부하 & TCP 재연결 지연** | **세션 재사용(`reset()`)**으로 파드 수명 주기 연장 (20 ~ 50회 연속 실행) | 낮음 (코드 수정) | `kube-apiserver` 부하·핸드셰이크 감소 (실측 RL 스텝 -69%) |
| **대용량 페이로드 직렬화·전송 지연** | **바이너리 직렬화(MsgPack/Protobuf)** + **대용량 로그 S3 직접 업로드** | 낮음 (코드 수정) | API 응답 지연 및 게이트웨이 대역폭 부하 대폭 축소 |
| **소켓 고갈 & 패킷 드롭** | 워커/게이트웨이 노드 **`sysctl` 커널 파라미터 튜닝** 및 HTTP/2 Keep-Alive | 중간 (인프라 설정) | 수천 개 동시 버스트 요청 시 TCP 재전송 방지 |
| **가상 네트워크(vsock/virtio) PPS 한계** | Nitro Sandboxes **대역폭/PPS 쿼터 상향** 및 **25Gbps+ ENA 인스턴스** 채택 | 중간 ~ 높음 (런타임 설정) | 고빈도 멀티턴 시뮬레이터의 패킷 스로틀링 제거 |

---

## Part 4. 비(非)네트워크 병목 원인과 해결 방안

네트워크 외에도 GPU 클러스터를 유휴 상태로 만드는 4가지 핵심 영역과 구간별 최적화 전략입니다.

### 1. 스토리지 및 이미지 I/O 병목 (Disk / Container Image Pull)

* **원인:** 게임 클라이언트 바이너리나 언리얼/유니티 빌드 환경은 일반 파이썬 이미지(수백 MB)와 달리 **수 GB ~ 수십 GB**에 달합니다. 새로운 노드가 스케일아웃될 때 ECR에서 이미지를 당겨오거나, MicroVM 내부에서 맵/에셋 파일을 읽고 쓸 때 EBS IOPS 및 처리량 한계에 부딪힙니다.
* **영향:** 웜 풀(Warm Pool)이 고갈되어 급하게 새 샌드박스를 띄울 때 이미지 풀과 디스크 로딩에 수십 초가 걸리며 전체 RL 스텝이 멈춥니다.
* **해결책:**
  * **AMI 사전 베이킹(Pre-baking) & SOCI Lazy Loading:** 자주 쓰는 베이스 이미지를 커스텀 EKS 노드 AMI에 미리 구워두거나, AWS SOCI(Seekable OCI)를 적용해 전체 이미지를 다 받지 않고 필요한 파일만 즉시 로드합니다.
  * **샌드박스 작업 디렉터리를 노드 루트 디스크에서 분리 (실측된 병목):** runc·Kata-QEMU 샌드박스의 쓰기는 노드 루트 EBS(gp3 기본 125MB/s)를 모든 샌드박스가 나눠 씁니다. 128MB 쓰기 작업을 동시 16개만 돌려도 스텝이 20초(동시 64개 70초)까지 늘었고, 대부분이 디스크 대기였습니다. 작업 디렉터리(`/tmp`)를 `emptyDir: {medium: Memory}` 로 바꾸거나 로컬 NVMe 를 쓰면 해소됩니다(전/후 비교는 [benchmark-results.md](../benchmark-results.md)). gVisor 는 기본 overlay 가 메모리라 처음부터 빨랐습니다(메모리 사용량은 늘어남).
  * **로컬 NVMe 인스턴스 스토어 및 공유 스토리지 활용:** 공용 읽기 전용 게임 맵/에셋은 샌드박스마다 EBS에 중복 복사하지 않고 **읽기 전용 공유 FSx for Lustre / EFS**를 마운트하거나, 고속 로컬 **NVMe 인스턴스 스토어**(`c8gd`, `c7id` 등)를 임시 디스크로 활용합니다.

### 2. Tail Latency (꼬리 지연 / Straggler 문제)

* **원인:** 1,000개의 병렬 롤아웃 중 990개는 1초 만에 끝나는데, **단 10개가 무한 루프 코드 생성, 게임 물리 엔진 교착, 특정 맵 버그로 30초를 끄는 현상**입니다. (진단 방법은 [GPU 유휴 병목 진단 가이드](gpu-bubble-diagnosis.md) 참고)
* **영향:** 동기식(Synchronous) RL 학습 루프에서는 가장 늦게 끝나는 1% 때문에 B300 GPU 전체가 29초를 놀게 됩니다. (실무에서 가장 흔히 겪는 숨은 병목입니다.)
* **실측:** 세션 재사용으로 할당 병목을 없앤 뒤 gVisor 프로파일에서는 일부 스텝의 보상 대기가 실행 타임아웃(10초)에 붙어, 평균 보상 대기 11초·GPU 유휴 53% 가 남았습니다. 할당 병목 다음에는 Straggler 가 바로 드러납니다.
* **해결책:**
  * **엄격한 실행 타임아웃(Hard TTL) 및 95% 조기 컷오프(Straggler Cancellation):** 전체 배치의 90 ~ 95%가 완료되면 나머지 지연 샌드박스는 즉시 강제 종료(`kill`)하고 타임아웃 페널티 보상을 부여합니다.
  * **비동기(Async / Off-policy) 롤아웃 버퍼링:** 롤아웃 워커가 끝나는 대로 리플레이 버퍼(Queue)에 쌓아두고, GPU 트레이너는 버퍼에 배치가 차는 즉시 다음 학습 스텝을 진행하도록 파이프라인을 분리합니다.

### 3. 단일 노드 내 CPU 경합 및 메모리 대역폭 포화 (Noisy Neighbor)

* **원인:** 한 EC2 노드에 샌드박스 100개를 빽빽하게 집적(Bin-packing)했을 때, 노드 위의 MicroVM들이 **동일한 순간에 일제히 컴파일이나 물리 연산을 시작**하면 노드 전체의 CPU 캐시(L3) 미스, 메모리 대역폭 포화, 컨텍스트 스위칭 폭증이 일어납니다.
* **영향:** 단독 실행 시 1초 걸리던 시뮬레이션이 100개 동시 버스트 실행 시 3 ~ 4초로 급격히 느려집니다.
* **해결책:**
  * **노드 집적률(Headroom) 제한:** 노드 CPU/메모리를 100%까지 채우지 않고 **70 ~ 80% 수준으로 여유분**을 두어 버스트 연산 시 캐시·메모리 대역폭 경합을 완화합니다.
  * **AWS Graviton 인스턴스 채택:** x86 하이퍼스레딩(SMT) 물리 코어 공유로 인한 간섭이 없는 **Graviton(ARM, 예: `c8g`)** 인스턴스를 사용하고, 샌드박스당 전용 vCPU 코어를 보장합니다.

### 4. GPU 측 자체 병목 (Rollout Generation vs. Learner 전환 지연)

* **원인:** CPU 샌드박스가 아무리 빨라도, **B300 GPU 내부에서 추론(Rollout 생성) 모드와 학습(Gradient Update) 모드 간 전환 및 가중치 동기화**가 느리면 전체 파이프라인이 밀립니다.
* **영향:** 특히 모델이 생성하는 추론 토큰 길이(Reasoning/CoT 길이)가 길어질수록 한 샘플은 100토큰, 다른 샘플은 16,000토큰을 생성하면서 **GPU 자체의 추론 Tail Latency**가 발생합니다.
* **해결책:**
  * **추론용 GPU와 학습용 GPU 분리 (Disaggregated Actor-Learner):** B300 노드 풀을 추론(Rollout) 전용과 학습(Learner) 전용으로 나누어, 추론 노드가 롤아웃을 생성해 샌드박스로 넘기는 동안 학습 노드는 이전 배치의 가중치를 동시에 업데이트하도록 파이프라이닝합니다.

---

## Part 5. 비(非)네트워크 병목 구간별 해결 매트릭스

| 구분 | 병목 지점 | 핵심 해결 수단 | 기대 효과 |
| :--- | :--- | :--- | :--- |
| **스토리지 I/O** | 대용량 게임/빌드 이미지 Pull 및 맵 로딩 지연, 샌드박스들이 노드 루트 디스크를 공유 | AMI 사전 베이킹, SOCI Lazy Loading, 작업 디렉터리 tmpfs/로컬 NVMe 분리 | 노드 확장 및 샌드박스 초기화 시간 수십 초 단축, 동시 실행 시 I/O 포화 제거 |
| **실행 편차 (Tail)** | 일부 느린 에피소드(Straggler)가 전체 스텝을 지연 | 95% 조기 컷오프(Early Cutoff) + 비동기 리플레이 버퍼 전환 | 최악의 지연 샘플 대기 시간 제거 (GPU 유휴 최소화) |
| **CPU·메모리 경합** | 동시 버스트 연산 시 노드 L3 캐시·메모리 대역폭 포화 | 노드 집적률 75% 제한 + Graviton 인스턴스(SMT 간섭 제거) | 동시 실행 시 시뮬레이션 연산 속도 일정하게 유지 |
| **GPU 파이프라인** | 긴 토큰 생성 편차 및 추론↔학습 모드 전환 오버헤드 | 추론 전용 GPU와 학습 전용 GPU 분리(Actor-Learner 분리) | GPU 내부 연산 파이프라인 중첩으로 B300 가동률 극대화 |
