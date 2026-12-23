# SOCI 비교용 측정 파드: 노드에 캐시되지 않은 이미지를 처음 받아 실행한다.
#   __START__ : 이미지의 대표 기동 명령 (예: import torch)   → "기동에 필요한 파일만 읽는" 경우
#   전체 읽기  : rootfs 전체를 tar 로 읽음                     → "이미지 대부분을 읽는" 경우 (지연 로딩에 불리)
apiVersion: v1
kind: Pod
metadata:
  name: __NAME__
  namespace: rl-bench
  labels: { app: soci-bench }
spec:
  restartPolicy: Never
  nodeSelector: { sandbox-class: __CLASS__ }
  tolerations: [{ key: sandbox, operator: Exists }]
  containers:
  - name: c
    image: __IMAGE__
    imagePullPolicy: IfNotPresent
    resources: { requests: { cpu: "2", memory: 4Gi } }
    command: ["/bin/sh", "-c"]
    args:
    - |
      ms() { echo $(( $(date +%s%N) / 1000000 )); }
      t0=$(ms); __START__ >/dev/null 2>&1; t1=$(ms)
      bytes=$(tar -cf - --one-file-system --exclude=./proc --exclude=./sys --exclude=./dev -C / . 2>/dev/null | wc -c); t2=$(ms)
      echo "RESULT {\"start_ms\": $((t1-t0)), \"fullread_ms\": $((t2-t1)), \"fullread_bytes\": $bytes}"
