#!/bin/bash
# 测试床一键搭建：kind 集群 + Online Boutique(canary 命名空间) + 放宽探活/关闭负载发生器 + prober + Chaos Mesh v2.7.2。
# 论文实验环境：kind v1.34.0、1 控制面 + 5 工作节点（WORKERS 可改）、Online Boutique v0.10.5、Chaos Mesh v2.7.2。
# 用法：bash infra/setup_testbed.sh   （需 docker、kind、kubectl；生产命名空间 default 可按同法再部署一套用于同构对照）
set +e
NAME=${NAME:-gate-ws}
WORKERS=${WORKERS:-5}
CTX=kind-$NAME
K(){ kubectl --context $CTX "$@"; }

echo "=== 1 kind 建集群(1 控制面 + $WORKERS 工作节点) ==="
kind delete cluster --name $NAME >/dev/null 2>&1
cat > /tmp/kind-local.yaml <<YAML
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
name: $NAME
nodes: [{role: control-plane}$(for i in $(seq $WORKERS); do printf ', {role: worker}'; done)]
YAML
kind create cluster --config /tmp/kind-local.yaml --wait 240s 2>&1 | grep -vE "^ •" | tail -8
K wait --for=condition=Ready nodes --all --timeout=240s 2>&1 | tail -1
echo "nodes=$(K get nodes --no-headers 2>/dev/null | wc -l)"
[ "$(K get nodes --no-headers 2>/dev/null | wc -l)" = "0" ] && { echo "KIND_FAILED"; exit 1; }

echo "=== 2 部署 Online Boutique 到 canary 命名空间 ==="
[ -f /tmp/ob.yaml ] || curl -fsSL -m 150 https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/main/release/kubernetes-manifests.yaml -o /tmp/ob.yaml
K create namespace canary --dry-run=client -o yaml | K apply -f - >/dev/null 2>&1
K apply -n canary -f /tmp/ob.yaml >/dev/null 2>&1 && echo "canary applied"

echo "=== 3 放宽探活 + loadgen0 + prober ==="
for svc in productcatalogservice currencyservice cartservice recommendationservice adservice; do
  K patch deploy $svc -n canary -p '{"spec":{"template":{"spec":{"containers":[{"name":"server","readinessProbe":{"timeoutSeconds":5,"periodSeconds":15,"failureThreshold":8,"initialDelaySeconds":10},"livenessProbe":{"timeoutSeconds":5,"periodSeconds":20,"failureThreshold":8,"initialDelaySeconds":15}}]}}}}' >/dev/null 2>&1
done
K scale deploy loadgenerator -n canary --replicas=0 >/dev/null 2>&1
K run prober -n default --image=curlimages/curl:latest --command -- sleep infinity >/dev/null 2>&1

echo "=== 4 Chaos Mesh(多源重试) ==="
CM=""
for u in "https://mirrors.chaos-mesh.org/v2.7.2/install.sh" "https://raw.githubusercontent.com/chaos-mesh/chaos-mesh/v2.7.2/install.sh"; do
  for t in 1 2 3; do curl -fsSL -m 40 "$u" -o /tmp/cm-install.sh 2>/dev/null && [ -s /tmp/cm-install.sh ] && { CM=ok; echo "got $u"; break; }; sleep 4; done
  [ -n "$CM" ] && break
done
[ -n "$CM" ] && bash /tmp/cm-install.sh -r containerd --local kind --name $NAME 2>&1 | tail -4 || echo "CHAOS_DL_FAILED"

echo "=== 5 等就绪 ==="
K wait --for=condition=Available deploy --all -n canary --timeout=900s 2>&1 | tail -1
K wait --for=condition=Ready pod/prober -n default --timeout=300s 2>&1 | tail -1
K wait --for=condition=Ready pods --all -n chaos-mesh --timeout=600s 2>&1 | tail -1

echo "=== 6 验证 ==="
K config use-context $CTX >/dev/null 2>&1
echo "current-context=$(kubectl config current-context 2>/dev/null)"
echo "canary未就绪: $(K get deploy -n canary --no-headers 2>/dev/null | awk '$2!="1/1" && $1!="loadgenerator"{print $1"="$2}' | tr '\n' ' ')(空=全1/1)"
echo "chaosCRD=$(K get crd 2>/dev/null | grep -c chaos-mesh.org)"
echo -n "frontend/成功率: "; K exec -n default prober -- sh -c 'ok=0; for i in $(seq 10); do c=$(curl -s -o /dev/null -w %{http_code} --max-time 8 http://frontend.canary.svc.cluster.local/); [ "$c" = 200 ] && ok=$((ok+1)); done; echo $ok/10' 2>&1
echo LOCAL_BUILD_DONE
