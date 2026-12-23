#!/usr/bin/env bash
# 프로파일별 OpenSandbox server Helm values 및 Pool CR 렌더링 → src/infra/opensandbox/out/
set -euo pipefail
cd "$(dirname "$0")"; source ../profiles.env
# SCRATCH=tmpfs : 샌드박스 /tmp 를 메모리 기반 tmpfs(emptyDir medium=Memory)로 마운트 (튜닝 실험용)
#                 기본(disk)은 노드 루트 EBS(gp3 125MB/s) 를 모든 샌드박스가 나눠 쓴다 → 동시 I/O 병목
SCRATCH=${SCRATCH:-disk}
OUT=${OUT:-out}; [ "$SCRATCH" = tmpfs ] && OUT=${OUT/#out/out-tmpfs}; mkdir -p $OUT
if [ "$SCRATCH" = tmpfs ]; then
  VOL_TMP='        - { name: scratch, emptyDir: { medium: Memory, sizeLimit: 512Mi } }'
  MNT_TMP='            - { name: scratch, mountPath: /tmp }'
  TPL_VOL=$'          volumes:\n            - { name: scratch, emptyDir: { medium: Memory, sizeLimit: 512Mi } }'
else
  VOL_TMP=''; MNT_TMP=''; TPL_VOL=''
fi
echo "$PROFILES" | while read -r name rc stype nodeclass; do
  [ -z "$name" ] && continue
  rcline=""; secure=""
  # *-userns 프로파일: Kubernetes 사용자 네임스페이스 (컨테이너 root → 호스트의 권한 없는 UID 로 매핑)
  US=""; USP=""
  case "$name" in *-userns) US=$'\n          hostUsers: false'; USP=$'\n      hostUsers: false';; esac
  # Nitro Sandbox 는 파드 requests 로 VM 크기를 정하고 requests 이상은 못 쓴다 → requests 를 실제 사용량으로 설정
  if [ "$rc" = isolated-sandbox ]; then REQ='{ cpu: "1", memory: 512Mi }'; else REQ='{ cpu: 100m, memory: 256Mi }'; fi
  # Nitro Sandbox 기본 스로틀(샌드박스당): 네트워크 100Mbps / 1,500pps, overlay 디스크 400Mbps(=50MBps) + IOPS 제한.
  # 튜닝 실험(SCRATCH=tmpfs)에서는 이 스로틀을 끈다 → 기본값이 병목인지 전/후 비교.
  ANN='{ app: rl-sandbox, profile: '$name' }'; ANNO=''
  if [ "$rc" = isolated-sandbox ] && [ "$SCRATCH" = tmpfs ]; then
    ANNO=$'\n      annotations:'
    for k in ingress-bandwidth egress-bandwidth ingress-packets-per-second egress-packets-per-second overlay-disk-bandwidth overlay-disk-iops; do
      ANNO+=$'\n        sandbox.amazonaws.com/'$k': "disabled"'
    done
  fi
  if [ "$rc" != none ]; then
    rcline="runtimeClassName: $rc"
    secure=$'\n'"  [secure_runtime]"$'\n'"  type = \"$stype\""$'\n'"  k8s_runtime_class = \"$rc\""
  fi
  # ---- server values (프로파일당 1개 server 릴리스) ----
  cat > $OUT/values-$name.yaml <<V
fullnameOverride: opensandbox-$name
server:
  image: { repository: opensandbox/server, tag: release-$OSB_VERSION }
  nodeSelector: { role: system }
  env:
    - name: OPENSANDBOX_SERVER_API_KEY
      valueFrom: { secretKeyRef: { name: opensandbox-api-key, key: api-key } }
extraFiles:
  batchsandbox-template.yaml: |
    metadata:
    spec:
      replicas: 1
      template:
        spec:
          restartPolicy: Never$US
          nodeSelector: { role: sandbox, sandbox-class: $nodeclass }
          tolerations:
            - { key: sandbox, operator: Equal, value: "true", effect: NoSchedule }
configToml: |
  [server]
  host = "0.0.0.0"
  port = 80
  [log]
  level = "INFO"
  [runtime]
  type = "kubernetes"
  execd_image = "opensandbox/execd:release-$OSB_VERSION"
  [kubernetes]
  namespace = "$SANDBOX_NS"
  workload_provider = "batchsandbox"
  batchsandbox_template_file = "/etc/opensandbox/batchsandbox-template.yaml"
  [egress]
  image = "opensandbox/egress:release-$OSB_VERSION"
  mode = "dns+nft"$secure
V
  # ---- 웜 풀 (Pool CR) ----
  # nitro: VM이 코어 단위(2 vCPU)로 잡혀 노드(c7i.4xlarge)당 ~15개, NodePool cpu 한도 64(=4노드) → 최대 ~60개.
  #        풀을 60 이하로 잡지 않으면 초과분이 Pending 으로 남아 claim 이 POD_READY_TIMEOUT 난다.
  PS=$POOL_SIZE; PMAX=$((POOL_SIZE*2))
  [ "$nodeclass" = nitro ] && { PS=${NITRO_POOL_SIZE:-52}; PMAX=58; }
  cat > $OUT/pool-$name.yaml <<P
apiVersion: sandbox.opensandbox.io/v1alpha1
kind: Pool
metadata:
  name: pool-$name
  namespace: $SANDBOX_NS
spec:
  capacitySpec: { bufferMin: $PS, bufferMax: $PS, poolMin: $PS, poolMax: $PMAX }
  template:
    metadata:
      labels: { app: rl-sandbox, profile: $name }$ANNO
    spec:
      $rcline$USP
      nodeSelector: { role: sandbox, sandbox-class: $nodeclass }
      tolerations:
        - { key: sandbox, operator: Equal, value: "true", effect: NoSchedule }
      volumes:
        - { name: opensandbox-bin, emptyDir: {} }
$VOL_TMP
      initContainers:
        - name: task-executor-installer
          image: opensandbox/task-executor:release-$OSB_VERSION
          command: ["/bin/sh", "-c", "cp /workspace/server /opt/opensandbox/task-executor && chmod +x /opt/opensandbox/task-executor"]
          volumeMounts: [{ name: opensandbox-bin, mountPath: /opt/opensandbox }]
        - name: execd-installer
          image: opensandbox/execd:release-$OSB_VERSION
          command: ["/bin/sh", "-c", "cp ./execd ./bootstrap.sh /opt/opensandbox/ && chmod +x /opt/opensandbox/execd /opt/opensandbox/bootstrap.sh"]
          volumeMounts: [{ name: opensandbox-bin, mountPath: /opt/opensandbox }]
      containers:
        - name: sandbox
          image: $SANDBOX_IMAGE
          command: ["/opt/opensandbox/task-executor", "-listen-addr=0.0.0.0:5758", "-log-dir=/tmp"]
          env:
            - { name: EXECD, value: /opt/opensandbox/execd }
            - { name: EXECD_ENVS, value: /opt/opensandbox/.env }
          resources:
            requests: $REQ
            limits: { cpu: "1", memory: 1Gi }
          volumeMounts:
            - { name: opensandbox-bin, mountPath: /opt/opensandbox }
$MNT_TMP
P
done
ls $OUT
