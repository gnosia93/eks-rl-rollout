# 1. EKS 클러스터 생성

```bash
cd src
./01-create-cluster.sh          # 약 20~25분
```

## 무엇을 만드나 (`src/infra/cluster.yaml`)

| 노드 그룹 | 인스턴스 | 수 | 라벨 / 테인트 | 용도 |
| :--- | :--- | ---: | :--- | :--- |
| system | m7i.xlarge | 3 | `role=system` | OpenSandbox server ×9, controller, CoreDNS |
| gpu | g6e.2xlarge (L40S 48GB) | 1 | `role=gpu`, taint `nvidia.com/gpu` | 드라이버 파드 (모델 생성 T1 + GRPO 업데이트 T6) |
| sandbox-cpu | c7i.4xlarge | 1 | `role=sandbox, sandbox-class=cpu`, taint `sandbox=true` | runc-vm / runc-userns / gvisor-vm |
| sandbox-metal | c7i.metal-24xl | 1 | `sandbox-class=metal`, taint `sandbox=true` | runc/gvisor-metal, kata-qemu, kata-fc, kata-clh (`/dev/kvm`) |
| (Auto Mode) nitro-sandbox | c7i.4xlarge | 0→4 | `sandbox-class=nitro`, taint `sandbox=true` | EC2 Nitro Sandbox (`isolated-sandbox`) — 2단계에서 NodePool 정의 |
| gen-* (선택) | c5/c6i/c7i/c8i/c6g/c7g/c8g/c9g .2xlarge | 0 | `gen=<세대>`, taint `gen-bench` | 7단계 엔진 세대 비교 (`infra/gen-nodegroups.yaml`) |

설계 포인트
- **모든 노드를 ap-northeast-2a 한 AZ 에 배치** — 드라이버 ↔ 샌드박스 간 Cross-AZ 지연(T3)과 요금을 없앤다.
- **샌드박스 노드에 taint** — 측정 대상 노드에 다른 파드가 섞이지 않게 한다.
- **베어메탈은 c7i.metal-24xl** — VM 노드(c7i.4xlarge)와 같은 CPU(Xeon 8488C Sapphire Rapids)라 VM/베어메탈·런타임 차이만 비교된다. 처음 c5.metal(Cascade Lake)로 쟀을 때는 세대 차이(CPU 27 ~ 31%)가 섞였다.
- **system 노드는 3대** — 프로파일마다 server 가 하나씩(9개) 떠서 2대로는 `Insufficient cpu` 로 Pending 이 났다.
- **`autoModeConfig.enabled: true`** — EC2 Nitro Sandbox 는 관리형 노드 그룹에서 쓰려면 커스텀 AMI + Nitro Enclaves 설정이 필요해서, Auto Mode NodePool 로만 띄운다.

## 확인

```bash
kubectl get nodes -L role,sandbox-class,node.kubernetes.io/instance-type
```

```
NAME                 STATUS   ROLE     SANDBOX-CLASS   INSTANCE-TYPE
ip-10-0-..           Ready    system                   m7i.xlarge     (×3)
ip-10-0-..           Ready    gpu                      g6e.2xlarge
ip-10-0-..           Ready    sandbox  cpu             c7i.4xlarge
ip-10-0-..           Ready    sandbox  metal           c7i.metal-24xl
```

## 트러블슈팅
| 증상 | 원인 / 조치 |
| :--- | :--- |
| `InsufficientInstanceCapacity` (c7i.metal-24xl, g6e) | 2a 용량 부족. 잠시 후 재시도하거나 `cluster.yaml` 의 AZ 를 바꾼다 (전 노드 동일 AZ 유지) |
| `VcpuLimitExceeded` | 0단계 서비스 쿼터 확인 (G/VT ≥ 8, Standard ≥ 120 + nitro 64) |
