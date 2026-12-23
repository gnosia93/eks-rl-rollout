#!/usr/bin/env bash
# [Step 3] OpenSandbox 설치
#   - base(CRD) + controller 1개 + server 를 런타임 프로파일별로 1개씩 (secure_runtime 은 server 단위 설정이므로)
#   - 서버는 system 노드, 샌드박스 파드는 sandbox 노드에 스케줄 (batchsandbox 템플릿의 nodeSelector)
set -euo pipefail
cd "$(dirname "$0")/infra"
source profiles.env
CHARTS=${CHARTS:-/tmp/opensandbox-$OSB_VERSION}
[ -d $CHARTS ] || git clone -q --depth 1 --branch release-$OSB_VERSION https://github.com/opensandbox-group/OpenSandbox.git $CHARTS
C=$CHARTS/manifests/charts

kubectl create ns opensandbox-system --dry-run=client -o yaml | kubectl apply -f -
kubectl create ns $SANDBOX_NS --dry-run=client -o yaml | kubectl apply -f -
# API 키: 없으면 생성. 서버(opensandbox-system)와 드라이버(rl-bench) 양쪽에 같은 키를 둔다.
if ! kubectl -n opensandbox-system get secret opensandbox-api-key >/dev/null 2>&1; then
  KEY=$(openssl rand -hex 24)
  kubectl -n opensandbox-system create secret generic opensandbox-api-key --from-literal=api-key=$KEY
fi
KEY=$(kubectl -n opensandbox-system get secret opensandbox-api-key -o jsonpath='{.data.api-key}' | base64 -d)
kubectl create ns rl-bench --dry-run=client -o yaml | kubectl apply -f -
kubectl -n rl-bench create secret generic opensandbox-api-key --from-literal=api-key=$KEY --dry-run=client -o yaml | kubectl apply -f -

# 네임스페이스는 위에서 직접 만들었으므로 base 차트의 네임스페이스 생성은 끈다 (fast-sandbox 는 사용 안 함)
helm upgrade --install osb-base $C/base -n opensandbox-system --wait \
  --set fastSandbox.namespaces.createSystem=false --set fastSandbox.namespaces.create=false
helm upgrade --install osb-controller $C/controller -n opensandbox-system --wait \
  --set controller.image.repository=opensandbox/controller \
  --set controller.image.tag=release-$OSB_VERSION \
  --set-json 'controller.nodeSelector={"role":"system"}'

./opensandbox/render.sh >/dev/null
echo "$PROFILES" | while read -r name _; do
  [ -z "$name" ] && continue
  helm upgrade --install osb-$name $C/server -n opensandbox-system -f opensandbox/out/values-$name.yaml --wait
done
kubectl -n opensandbox-system get deploy,svc

# 측정 드라이버 (GPU 노드): 코드 ConfigMap → RBAC → 파드
cd ..
./sync-code.sh
kubectl apply -f k8s/rbac.yaml -f k8s/driver.yaml
kubectl -n rl-bench wait --for=condition=Ready pod/driver --timeout=20m
