# 0. 사전 준비

## 필요 도구
| 도구 | 확인 명령 | 비고 |
| :--- | :--- | :--- |
| AWS CLI v2 | `aws --version` | `aws sts get-caller-identity` 로 자격 증명 확인 |
| eksctl ≥ 0.230 | `eksctl version` | EKS 1.36 지원 버전 |
| kubectl ≥ 1.34 | `kubectl version --client` | |
| Helm ≥ 3.14 (v4 가능) | `helm version` | OCI 차트(kata-deploy) 설치에 필요 |
| git, openssl, python3 | | 리포트 생성은 표준 라이브러리만 사용 |

## 권한·쿼터
- EKS/EC2/CloudFormation/IAM/VPC 생성 권한
- EC2 서비스 쿼터(ap-northeast-2)
  - Running On-Demand **G and VT** instances ≥ 8 vCPU (g6e.2xlarge)
  - Running On-Demand **Standard** instances ≥ 192 vCPU (c7i.metal-24xl 96 + c7i.4xlarge 16 + m7i.xlarge×3 12 + Nitro c7i.4xlarge 최대 4대 64)
  - 7단계(세대별 엔진)까지 하면 +64 vCPU (2xlarge × 8)

```bash
aws service-quotas get-service-quota --region ap-northeast-2 --service-code ec2 --quota-code L-DB2E81BA  # G/VT
aws service-quotas get-service-quota --region ap-northeast-2 --service-code ec2 --quota-code L-1216C47A  # Standard
```

## 저장소 구조
```
src/
├── 01-create-cluster.sh … 09-run-soci-bench.sh, 99-cleanup.sh   # 워크샵 단계별 실행 스크립트
├── sync-code.sh                     # 코드 → ConfigMap(rl-code) 동기화
├── infra/
│   ├── cluster.yaml                 # eksctl 클러스터 정의 (관리형 노드 그룹 4개 + Auto Mode)
│   ├── profiles.env                 # 샌드박스 런타임 프로파일 정의 (9개)
│   ├── runtimes/                    # gVisor·gVisor-GPU 설치 DS, devmapper DS, kata-deploy values, Nitro NodePool
│   └── opensandbox/render.sh        # 프로파일별 server values + Pool CR(Custom Resource, 쿠버네티스 사용자 정의 리소스) 생성
├── k8s/                             # 드라이버 파드, RBAC
├── bench/sandbox_bench.py           # 런타임 마이크로 벤치마크 (T2~T5)
├── rl/grpo_sandbox.py               # GRPO 학습 루프 + T1~T6 계측
├── engine-bench/ · gpu-bench/ · soci-bench/   # 7·8·9단계
└── analysis/report.py               # jsonl → Markdown 표
```
