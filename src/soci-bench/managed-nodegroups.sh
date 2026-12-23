#!/usr/bin/env bash
# [Step 9 확장] 관리형 AL2023 노드에서 SOCI 병렬 pull/unpack 켬/끔 × 디스크 처리량 비교용 노드 그룹
#   A2. soci-off-fast : SOCI 미사용, gp3 16000 IOPS / 1000MB/s
#   D.  soci-pp       : nodeadm FastImagePull(SOCI 병렬 pull/unpack), gp3 3000 IOPS / 125MB/s
#   E.  soci-pp-fast  : nodeadm FastImagePull,                       gp3 16000 IOPS / 1000MB/s
#   (A. 기존 sandbox-cpu = SOCI 미사용, 125MB/s)
#   모두 c7i.4xlarge · AL2023 · ap-northeast-2a, 노드 1대. 역할·서브넷·SG 는 sandbox-cpu 노드 그룹에서 읽는다.
#   eksctl 이 만드는 시작 템플릿에는 NodeConfig 를 넣을 수 없어서 시작 템플릿 + aws eks create-nodegroup 으로 만든다.
#   사용: ./managed-nodegroups.sh up | down
set -euo pipefail
R=ap-northeast-2; C=rl-sandbox
NG_SRC=$(aws eks describe-nodegroup --region $R --cluster-name $C --nodegroup-name sandbox-cpu --query nodegroup --output json)
ROLE=$(echo "$NG_SRC" | python3 -c "import json,sys;print(json.load(sys.stdin)['nodeRole'])")
SUBNET=$(echo "$NG_SRC" | python3 -c "import json,sys;print(' '.join(json.load(sys.stdin)['subnets']))")
LTSRC=$(echo "$NG_SRC" | python3 -c "import json,sys;print(json.load(sys.stdin)['launchTemplate']['id'])")
SG=$(aws ec2 describe-launch-template-versions --region $R --launch-template-id $LTSRC --versions '$Latest' \
  --query 'LaunchTemplateVersions[0].LaunchTemplateData.SecurityGroupIds[0]' --output text)

# name  fastimagepull  iops  throughput
SPECS="soci-off-fast false 16000 1000
soci-pp true 3000 125
soci-pp-fast true 16000 1000"

userdata() {   # $1 = true|false. EKS 가 자기 NodeConfig 를 덧붙이고 nodeadm 이 병합한다.
  cat <<EOF | base64 | tr -d '\n'
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="BOUNDARY"

--BOUNDARY
Content-Type: application/node.eks.aws

apiVersion: node.eks.aws/v1alpha1
kind: NodeConfig
spec:
  featureGates:
    FastImagePull: $1

--BOUNDARY--
EOF
}

case "${1:-up}" in
up)
  echo "$SPECS" | while read -r NAME FIP IOPS TP; do
    LT=rl-sandbox-$NAME
    if ! aws ec2 describe-launch-templates --region $R --launch-template-names $LT >/dev/null 2>&1; then
      DATA=$(cat <<EOF
{"BlockDeviceMappings":[{"DeviceName":"/dev/xvda","Ebs":{"VolumeSize":100,"VolumeType":"gp3","Iops":$IOPS,"Throughput":$TP,"DeleteOnTermination":true}}],
 "SecurityGroupIds":["$SG"],"MetadataOptions":{"HttpTokens":"required","HttpPutResponseHopLimit":2},
 "UserData":"$(userdata $FIP)"}
EOF
)
      aws ec2 create-launch-template --region $R --launch-template-name $LT --launch-template-data "$DATA" >/dev/null
    fi
    aws eks describe-nodegroup --region $R --cluster-name $C --nodegroup-name $NAME >/dev/null 2>&1 || \
    aws eks create-nodegroup --region $R --cluster-name $C --nodegroup-name $NAME --node-role $ROLE \
      --subnets $SUBNET --instance-types c7i.4xlarge --ami-type AL2023_x86_64_STANDARD \
      --scaling-config minSize=0,maxSize=1,desiredSize=1 --launch-template name=$LT,version=1 \
      --labels role=sandbox,sandbox-class=$NAME --taints key=sandbox,value=true,effect=NO_SCHEDULE >/dev/null
    echo "creating $NAME (FastImagePull=$FIP, $IOPS IOPS / ${TP}MB/s)"
  done
  for N in soci-off-fast soci-pp soci-pp-fast; do aws eks wait nodegroup-active --region $R --cluster-name $C --nodegroup-name $N; done
  kubectl get nodes -l 'sandbox-class in (soci-off-fast,soci-pp,soci-pp-fast)' -L sandbox-class
  ;;
down)
  for N in soci-off-fast soci-pp soci-pp-fast; do aws eks delete-nodegroup --region $R --cluster-name $C --nodegroup-name $N >/dev/null 2>&1 || true; done
  for N in soci-off-fast soci-pp soci-pp-fast; do aws eks wait nodegroup-deleted --region $R --cluster-name $C --nodegroup-name $N 2>/dev/null || true
    aws ec2 delete-launch-template --region $R --launch-template-name rl-sandbox-$N >/dev/null 2>&1 || true; done
  ;;
esac
