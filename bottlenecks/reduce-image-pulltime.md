
# EKS/EC2에서 ECR 이미지 Pull 시간 줄이기

## 1. VPC 엔드포인트와 Pull 속도

VPC 엔드포인트는 다운로드를 빠르게 하는 기능이 아니라 **인터넷 경로 없이 사설 경로로 AWS 서비스에 접속하게 하는 기능**입니다. NAT 게이트웨이를 거치든 엔드포인트를 거치든 같은 리전의 AWS 네트워크 안에서 오가므로 속도 차이는 보통 크지 않습니다.

### 엔드포인트를 붙이는 게 의미 있는 경우

- **인터넷 경로가 없는 프라이빗 서브넷**: 엔드포인트가 없으면 이미지를 아예 받을 수 없습니다.
- **NAT 비용 절감**: NAT 게이트웨이는 처리한 데이터 GB당 요금을 받습니다. S3 게이트웨이 엔드포인트를 쓰면 이미지 데이터 대부분이 무료 경로로 갑니다.

### ECR에 필요한 엔드포인트

| 엔드포인트 | 유형 | 역할 |
|---|---|---|
| `com.amazonaws.<리전>.ecr.api` | 인터페이스 | 인증 토큰 발급 등 API 호출 |
| `com.amazonaws.<리전>.ecr.dkr` | 인터페이스 | Docker 레지스트리 통신 (매니페스트) |
| `com.amazonaws.<리전>.s3` | **게이트웨이** (무료) | 실제 이미지 레이어 다운로드. ECR은 레이어를 S3에 저장함 |

이미지 데이터 대부분은 S3로 받으므로 S3 게이트웨이 엔드포인트가 가장 중요합니다. 무료이니 NAT를 쓰더라도 붙여 두는 것이 좋습니다.

인터페이스 엔드포인트 설정 시 참고 사항:

- 서비스별로 **VPC당 하나**만 만들고, 인스턴스가 있는 **AZ마다 서브넷 하나씩** 선택합니다.
- **프라이빗 DNS**를 활성화합니다.
- 엔드포인트 보안 그룹에서 VPC CIDR로부터의 **443 인바운드**를 허용합니다.
- 요금은 엔드포인트 수 × AZ 수 기준의 시간당 요금 + 데이터 처리량입니다.

---

## 2. 큰 이미지의 Pull 속도를 빠르게 하는 방법

큰 이미지의 다운로드 시간은 **네트워크 전송**과 **압축 해제·디스크 쓰기** 두 단계에서 결정됩니다. 실제로는 압축 해제와 디스크 쓰기가 병목인 경우가 많습니다.

### 2.1 이미지 자체를 줄이기 (효과가 가장 큼)

- 멀티 스테이지 빌드로 빌드 도구와 캐시를 최종 이미지에서 제외합니다.
- `slim`, `distroless` 같은 작은 베이스 이미지를 사용합니다.
- 모델 파일처럼 큰 데이터는 이미지에 넣지 말고, 실행 시 S3에서 받거나 EFS에 둡니다.
- 레이어 순서를 정리합니다. 잘 안 바뀌는 것(OS, 라이브러리)은 아래에, 자주 바뀌는 것(앱 코드)은 위에 두면 재배포할 때 바뀐 레이어만 받습니다.

### 2.2 네트워크 경로

- 인스턴스와 **같은 리전**의 ECR을 사용합니다. 다른 리전에서 쓴다면 ECR 리전 간 복제(replication)를 설정합니다.
- 네트워크 대역폭이 큰 **인스턴스 타입**을 선택합니다. 작은 인스턴스는 "최대 N Gbps" 버스트 방식이라 지속 대역폭이 낮습니다.
- S3 게이트웨이 엔드포인트로 레이어 다운로드가 NAT를 거치지 않게 합니다.

### 2.3 디스크와 압축 해제

- EBS gp3의 **처리량(throughput)과 IOPS를 올립니다**. gp3 기본값 125 MB/s는 큰 이미지 압축 해제 시 병목이 되기 쉽습니다.
- 인스턴스 스토어(NVMe)가 있는 타입이면 컨테이너 저장 경로를 그쪽에 둡니다.
- 레이어를 **zstd 압축**으로 빌드하면 gzip보다 압축 해제가 빠릅니다.
  ```bash
  docker buildx build --output type=image,compression=zstd,... .
  ```

### 2.4 병렬 다운로드 설정

- Docker는 기본적으로 레이어를 3개씩만 동시에 받습니다. `/etc/docker/daemon.json`에서 늘릴 수 있습니다.
  ```json
  { "max-concurrent-downloads": 10 }
  ```
- 큰 레이어 하나보다 적당한 크기의 레이어 여러 개가 병렬 다운로드에 유리합니다.
- EKS에서는 kubelet의 `serializeImagePulls: false`로 여러 이미지를 동시에 받게 할 수 있습니다.

### 2.5 아예 기다리지 않기

- **SOCI(지연 로딩)**: ECS Fargate, ECS on EC2, EKS에서 지원합니다. 이미지를 다 받기 전에 컨테이너를 시작하고 필요한 파일만 먼저 받습니다.
- **미리 받아 두기**: 3장 참고.

**우선순위**: 이미지 크기 줄이기 → SOCI 또는 사전 캐싱 → EBS 처리량과 인스턴스 대역폭

---

## 3. 이미지를 미리 받아 두는 방법

### 3.1 AMI에 넣어 두기 (가장 빠름)

1. 임시 EC2를 띄웁니다.
2. 이미지를 받습니다.
   ```bash
   aws ecr get-login-password --region ap-northeast-2 | \
     docker login --username AWS --password-stdin <계정ID>.dkr.ecr.ap-northeast-2.amazonaws.com
   docker pull <계정ID>.dkr.ecr.ap-northeast-2.amazonaws.com/my-app:v1
   ```
3. 이 인스턴스로 AMI를 만듭니다 (EC2 콘솔 → 작업 → 이미지 생성).

반복 작업은 **EC2 Image Builder** 또는 **Packer**로 자동화합니다.

- 장점: 시작이 가장 빠릅니다.
- 단점: 이미지 버전이 바뀔 때마다 AMI를 다시 만들어야 합니다. 잘 안 바뀌는 베이스 레이어만 넣고 앱 레이어는 실행 시 받는 방식이 흔합니다.

### 3.2 인스턴스가 뜰 때 받기 (user data)

시작 스크립트에 `docker pull`을 넣어 두면 서비스 트래픽을 받기 전에 이미지를 받아 둡니다. 시작 시간이 빨라지지는 않지만 실제 작업 시점에는 이미 받아져 있습니다.

### 3.3 미리 띄워 두기 (Auto Scaling 웜 풀)

Auto Scaling 그룹의 **웜 풀(warm pool)** 로 이미지를 받은 인스턴스를 중지 상태로 대기시켜 둡니다. 확장 시 켜기만 하므로 다운로드 시간이 없습니다. 중지 상태에서는 EBS 요금만 나옵니다.

### 3.4 환경별 방법

| 환경 | 방법 |
|---|---|
| ECS on EC2 | 에이전트 설정에 `ECS_IMAGE_PULL_BEHAVIOR=prefer-cached` 지정 시 노드에 이미 있는 이미지를 다시 받지 않음 |
| EKS | 대상 이미지를 쓰는 DaemonSet으로 모든 노드에 미리 받음 (3.5 참고) |
| EKS + Bottlerocket | 이미지를 담은 EBS 스냅샷을 노드의 데이터 볼륨으로 사용 (3.6 참고) |
| ECS Fargate | 노드 캐시 불가. SOCI 사용 |

### 고르는 기준

- 확장 속도가 중요하고 이미지가 잘 안 바뀜 → AMI 또는 웜 풀, Bottlerocket 스냅샷
- 이미지가 자주 바뀜 → user data pull 또는 DaemonSet pre-puller
- Fargate → SOCI

---

### 3.5 DaemonSet 방식 (EKS)

DaemonSet은 모든 노드에 파드를 하나씩 띄웁니다. 이 파드가 대상 이미지를 쓰게 하면 각 노드의 kubelet이 이미지를 받아 캐시해 둡니다. 이후 앱 파드가 그 노드에 배치되면 다운로드 없이 바로 시작합니다.

```yaml
apiVersion: apps/v1
kind: DaemonSet
metadata:
  name: image-prepuller
  namespace: kube-system
spec:
  selector:
    matchLabels:
      app: image-prepuller
  template:
    metadata:
      labels:
        app: image-prepuller
    spec:
      # 1) 대상 이미지를 init 컨테이너로 실행해서 노드에 받아 둠
      initContainers:
        - name: prepull-my-app
          image: <계정ID>.dkr.ecr.ap-northeast-2.amazonaws.com/my-app:v1
          imagePullPolicy: IfNotPresent
          command: ["sh", "-c", "true"]   # 아무 일도 안 하고 바로 종료
          resources:
            requests:
              cpu: 10m
              memory: 16Mi
        # 이미지가 여러 개면 init 컨테이너를 더 추가
      # 2) 파드가 계속 살아 있도록 아주 가벼운 컨테이너 하나를 둠
      containers:
        - name: pause
          image: public.ecr.aws/eks-distro/kubernetes/pause:3.9
          resources:
            requests:
              cpu: 1m
              memory: 8Mi
      # 3) taint가 있는 노드에도 배치되도록 허용
      tolerations:
        - operator: Exists
```

```bash
kubectl apply -f image-prepuller.yaml
kubectl -n kube-system get ds image-prepuller   # READY 수가 노드 수와 같아지면 완료
```

#### 구조를 이렇게 만든 이유

- **init 컨테이너로 받음**: 실행 후 바로 종료되므로 노드 자원을 거의 쓰지 않습니다.
- **pause 컨테이너를 둠**: DaemonSet 파드가 계속 실행 중이어야 새 노드가 추가될 때도 자동으로 이미지를 받습니다.
- **`tolerations: Exists`**: taint가 걸린 노드(GPU 등)에도 배치되게 합니다. 특정 노드 그룹에만 받으려면 `nodeSelector`를 사용합니다.

#### 주의할 점

- **셸이 없는 이미지**: distroless처럼 `sh`가 없으면 이미지 안의 실행 파일로 바로 종료되는 명령을 지정합니다 (예: `["/app/my-binary", "--version"]`).
- **ECR 권한**: 노드 IAM 역할에 `AmazonEC2ContainerRegistryReadOnly` 정책이 필요합니다.
- **pause 이미지 접근**: 노드가 인터넷에 나갈 수 없으면 pause 이미지를 자기 계정 ECR에 복사해서 사용합니다.
- **버전 변경**: 앱을 `v2`로 올리기 **전에** DaemonSet 태그를 먼저 `v2`로 바꾸면 모든 노드가 미리 새 이미지를 받습니다.
- **디스크 정리**: 디스크가 부족하면 kubelet이 쓰지 않는 이미지를 지울 수 있으므로 루트 볼륨을 넉넉히 잡습니다.

#### 한계

새 노드가 뜰 때는 DaemonSet 파드도 그때 이미지를 받기 시작합니다. 앱 파드가 거의 동시에 배치되면 시간이 줄지 않습니다. 오토스케일링 시 새 노드에서 빠른 시작이 목표라면 AMI 방식이나 Bottlerocket 스냅샷 방식이 더 적합합니다.

---

### 3.6 Bottlerocket 스냅샷 방식 (EKS)

Bottlerocket은 디스크가 두 개로 나뉘어 있습니다.

- **OS 볼륨** (`/dev/xvda`): 운영체제
- **데이터 볼륨** (`/dev/xvdb`): 컨테이너 이미지 저장

데이터 볼륨에 이미지를 받아 둔 뒤 EBS 스냅샷으로 만들고, 새 노드를 띄울 때 그 스냅샷으로 데이터 볼륨을 만들면 노드가 뜨는 순간 이미지가 이미 들어 있습니다. AMI는 AWS 제공 Bottlerocket AMI를 그대로 쓰므로 OS를 직접 관리할 필요가 없습니다.

#### 1단계: 스냅샷 만들기

AWS 샘플 스크립트 [aws-samples/bottlerocket-images-cache](https://github.com/aws-samples/bottlerocket-images-cache)를 사용합니다. 스크립트 동작 순서:

1. Bottlerocket EC2 인스턴스를 띄웁니다.
2. **SSM Run Command**로 이미지를 받습니다.
3. 인스턴스를 중지하고 데이터 볼륨의 스냅샷을 만듭니다.
4. 인스턴스를 삭제합니다.

```bash
git clone https://github.com/aws-samples/bottlerocket-images-cache/
cd bottlerocket-images-cache/

export AWS_PROFILE=admin
./snapshot.sh \
  -r ap-northeast-2 \
  -a /aws/service/bottlerocket/aws-k8s-1.31/x86_64/latest/image_id \
  -s 100 \
  <계정ID>.dkr.ecr.ap-northeast-2.amazonaws.com/my-app:v1,<계정ID>.dkr.ecr.ap-northeast-2.amazonaws.com/other:v2
```

마지막에 `snap-xxxxxxxx` 형태의 스냅샷 ID가 출력됩니다.

| 옵션 | 의미 | 기본값 |
|---|---|---|
| `-r` | 리전 | 환경 변수 |
| `-a` | Bottlerocket AMI의 SSM 경로 | `aws-k8s-1.27` (**클러스터 버전에 맞게 지정**) |
| `-s` | 스냅샷 크기(GiB) | 50 |
| `-i` | 스냅샷 생성용 인스턴스 타입 | m5.large |
| `-sn`, `-sg` | 서브넷, 보안 그룹 | 기본 VPC |
| `-p` | 퍼블릭 IP 부여 | true |
| `-e`, `-k` | 스냅샷 암호화, KMS 키 | 암호화 안 함 |
| `-op` | 스냅샷 ID를 SSM 파라미터에 저장 | 저장 안 함 |

주의할 점:

- 스크립트는 **SSM으로 인스턴스를 제어**합니다. 프라이빗 서브넷(`-sn`)을 지정하면 NAT 또는 SSM VPC 엔드포인트(`ssm`, `ssmmessages`, `ec2messages`)가 필요합니다.
- ARM 노드(Graviton)는 `-a` 경로의 `x86_64`를 `arm64`로 바꾸고 `-i`도 ARM 인스턴스 타입으로 지정합니다.

#### 2단계: 노드에 스냅샷 연결하기

**EKS 관리형 노드 그룹 / 자체 관리형 노드**: 시작 템플릿에서 `/dev/xvdb`에 스냅샷 ID를 지정합니다.

```bash
aws ec2 create-launch-template \
  --launch-template-name bottlerocket-cached \
  --launch-template-data '{
    "BlockDeviceMappings": [{
      "DeviceName": "/dev/xvdb",
      "Ebs": {
        "SnapshotId": "snap-xxxxxxxx",
        "VolumeSize": 100,
        "VolumeType": "gp3",
        "DeleteOnTermination": true
      }
    }]
  }'
```

노드 그룹 생성 시 이 시작 템플릿을 지정하고, AMI 유형은 Bottlerocket(`BOTTLEROCKET_x86_64` 등)으로 선택합니다.

**Karpenter** (v1 API):

```yaml
apiVersion: karpenter.k8s.aws/v1
kind: EC2NodeClass
metadata:
  name: bottlerocket-cached
spec:
  amiSelectorTerms:
    - alias: bottlerocket@latest
  blockDeviceMappings:
    - deviceName: /dev/xvdb        # 반드시 /dev/xvdb
      ebs:
        volumeSize: 100Gi
        volumeType: gp3
        snapshotID: snap-xxxxxxxx
  # role, subnetSelectorTerms, securityGroupSelectorTerms 등은 기존 설정 그대로
```

#### 운영할 때 주의할 점

- **이미지 버전이 바뀌면 스냅샷을 새로 만들어야 합니다.** 배포 파이프라인에 `snapshot.sh` 실행과 시작 템플릿(또는 EC2NodeClass) 갱신을 넣어 둡니다. `-op` 옵션으로 SSM 파라미터에 최신 스냅샷 ID를 저장하면 참조하기 쉽습니다.
- 스냅샷에 없는 이미지 버전으로 배포하면 평소처럼 ECR에서 받습니다. 실패하지는 않고 느려지기만 합니다.
- **첫 읽기 지연**: 스냅샷으로 만든 EBS 볼륨은 처음 읽는 블록을 S3에서 가져오므로 첫 접근이 느릴 수 있습니다. 그래도 ECR에서 받아 압축을 푸는 것보다 보통 훨씬 빠릅니다. 이 지연까지 없애려면 EBS **Fast Snapshot Restore**를 켤 수 있지만 AZ별 시간당 요금이 큽니다.
- 오래된 스냅샷은 삭제해 스토리지 요금이 쌓이지 않게 합니다.
